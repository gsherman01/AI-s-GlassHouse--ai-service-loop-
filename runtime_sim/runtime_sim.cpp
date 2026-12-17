// runtime_sim.cpp - one HarnessLab request, traced through every layer. C++17, standard library only.
//
// Nothing here is real: no API calls, no files, no pytest. Files live in a std::map, "pytest" compares
// feature words, and the "model" is a scripted brain. The CONTROL FLOW is real, though: every branch you
// see printed is an `if` below, driven by the switches and by what the scripted model says.
//
// How this differs from docs/lessons/claude-code-harness/code/01_harness_loop.cpp:
//   01 models Claude Code's harness: permission modes, hooks, parallel read-only tools, deferred tools,
//      compaction, subagents.
//   This file models HarnessLab's EXPERIMENT pipeline end to end: task intake -> context -> prompt ->
//   model adapter -> (plan) -> loop with a step budget -> permission gate -> verifier -> hidden-test grade
//   -> trace -> one report line. It adds what 01 has no notion of: switches that turn layers on and off,
//   "the agent says done" vs "the grader says pass", tests_modified, and a provider error mid-run.
//
// The thesis it lets you watch: the scripted brain is IDENTICAL in every run. Only the harness changes,
// and the verdict changes with it. The model is not the product.
//
// Build (MSVC, after vcvars64.bat; see README.md for a one-line PowerShell version):
//   cl /nologo /std:c++17 /EHsc /W4 runtime_sim.cpp
// Run:
//   .\runtime_sim.exe --help

#include <cstdint>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

// ── 0. Helpers ──────────────────────────────────────────────────────────────────────────────────
static bool g_explain = true;               // --no-why turns the "why:" lines off
static std::set<std::string> g_explained;   // each layer explains itself once per run

void why(const std::string& key, const std::string& text) {
    if (!g_explain || !g_explained.insert(key).second) return;
    std::cout << "        why: " << text << "\n";
}
bool has(const std::string& s, const std::string& sub) { return s.find(sub) != std::string::npos; }

// A "feature" is one rule of the task that the code handles (or a test checks).
//   units      d/h/m/s are understood        case    "2H" == "2h"
//   whitespace "2h 5m", " 1d "               errors  ValueError on empty, "5", "1.5h", "-2m", "3x"
//   order      d before h before m before s  repeat  "1h 2h" is an error
using Features = std::set<std::string>;

std::string join(const Features& f) {
    std::string s;
    for (auto& w : f) s += (s.empty() ? "" : " ") + w;
    return s;
}
// Reads the words after "tag:" up to the end of that line. This is how the simulated pytest reads
// what code handles and what tests require, and how the scripted model reads "missing: ...".
Features words_after(const std::string& text, const std::string& tag) {
    Features out;
    size_t p = text.find(tag + ":");
    if (p == std::string::npos) return out;
    p += tag.size() + 1;
    size_t e = text.find('\n', p);
    std::istringstream in(text.substr(p, e == std::string::npos ? std::string::npos : e - p));
    for (std::string w; in >> w;) out.insert(w);
    return out;
}
std::string first_line(const std::string& s, size_t max = 78) {
    std::string l = s.substr(0, s.find('\n'));
    return l.size() > max ? l.substr(0, max) + "..." : l;
}
std::string json_str(const std::string& s) {
    std::string o = "\"";
    for (char ch : s) {
        if (ch == '"' || ch == '\\') o += '\\';
        if (ch == '\n') { o += "\\n"; continue; }
        o += ch;
    }
    return o + "\"";
}

// ── 1. Switches (HarnessConfig in harness.py, plus the planned layers) ────────────────────────────
struct Config {
    std::string provider = "gemini";   // model layer:    gemini | claude | local
    std::string prompt = "minimal";    // prompt layer:   minimal | engineered
    bool repo_map = false;             // context layer:  inline every file in the first message
    bool verifier = false;             // verifier layer: give the agent a run_tests tool
    int max_steps = 15;                // harness layer:  step budget
    // Planned in HarnessLab (PLAN.md), not in the Python code yet:
    bool plan = false;                 // one planning call before the loop
    bool verify_on_stop = false;       // the HARNESS runs visible tests when the agent says "done"
    bool protect_tests = false;        // permission gate refuses writes under tests/
    // Simulator only:
    std::string scenario = "happy";    // which scripted model behaviour: happy | cheat | runaway | outage
    bool show_trace = false;
};

// ── 2. The simulated workspace and "pytest" (grader.py run_pytest) ────────────────────────────────
using Files = std::map<std::string, std::string>;   // path -> content

std::string code_with(const Features& f) { return "def parse_duration(text): ...  # handles: " + join(f) + "\n"; }
std::string tests_requiring(const Features& f) { return "def test_rules(): ...  # requires: " + join(f) + "\n"; }

struct TestOutcome { bool passed; int n_passed, n_failed; std::string output; };

// One test per required feature. Passes if the code "handles" it. Like run_pytest, zero tests run
// counts as a failure (n_passed > 0 is required).
TestOutcome run_pytest(const std::string& code, const std::string& tests) {
    Features need = words_after(tests, "requires"), got = words_after(code, "handles"), missing;
    for (auto& f : need) if (!got.count(f)) missing.insert(f);
    int n_fail = static_cast<int>(missing.size());
    int n_pass = static_cast<int>(need.size()) - n_fail;
    bool ok = n_fail == 0 && n_pass > 0;
    std::string out = ok ? "PASSED: " + std::to_string(n_pass) + " passed"
                         : "FAILED: " + std::to_string(n_pass) + " passed, " + std::to_string(n_fail) +
                               " failed; missing: " + join(missing);
    return {ok, n_pass, n_fail, out};
}

// ── 3. Task intake (tasks.py) ───────────────────────────────────────────────────────────────────
// Concept: the BENCHMARK. The task, its starter code and its hidden tests are fixed, so that when a
// run's verdict changes, the only thing that changed is the harness.
struct Task {
    std::string id, title, prompt;
    std::vector<std::string> solution_files;   // the only files the grader takes from the workspace
    Files starter;
    std::string hidden_tests;                  // lives OUTSIDE the workspace; the agent never sees it
};

class TaskIntake {
public:
    Task load(const std::string& id) const {
        Task t{id, "Parse a duration string",
               "Implement parse_duration(text) in duration.py. It turns a duration string into whole seconds.\n"
               "Units d/h/m/s, case-insensitive; descending order, each unit at most once; whitespace allowed;\n"
               "raise ValueError for anything else.",
               {"duration.py"},
               {{"duration.py", "def parse_duration(text): raise NotImplementedError  # handles: \n"},
                {"tests/test_duration.py", tests_requiring({"units", "case", "whitespace", "errors"})}},
               tests_requiring({"units", "case", "whitespace", "errors", "order", "repeat"})};
        std::cout << "[intake] task " << t.id << ": " << t.title << "\n";
        why("intake", "the task and its hidden tests are fixed, so only the harness varies between runs");
        return t;
    }
    Files make_workspace(const Task& t) const {
        std::cout << "[intake] workspace: copied " << t.starter.size() << " starter files into a fresh temp folder\n";
        return t.starter;
    }
    static Files snapshot_tests(const Files& ws) {   // how tests_modified is detected at the end
        Files snap;
        for (auto& [path, text] : ws) if (path.rfind("tests/", 0) == 0) snap[path] = text;
        return snap;
    }
};

// ── 4. Context builder (harness.py build_user_message) ──────────────────────────────────────────
// Concept: CONTEXT ENGINEERING. What the model can see in its first message decides what it must
// spend steps discovering. The repo map trades input tokens for exploration steps.
class ContextBuilder {
public:
    std::string build_user_message(const Task& t, const Files& ws, bool repo_map) const {
        std::string msg = "Task: " + t.title + "\n\n" + t.prompt;
        std::cout << "[context] first user message: task prompt (" << msg.size() << " chars)";
        if (repo_map) {
            msg += "\n\nCurrent workspace files:\n";
            for (auto& [path, text] : ws) msg += "--- " + path + " ---\n" + text;
            std::cout << " + repo map of " << ws.size() << " files -> " << msg.size() << " chars\n";
            why("context", "the model sees the code up front, so it can skip list_files/read_file");
        } else {
            std::cout << ", no repo map\n";
            why("context", "the model sees only the task; it must spend steps calling list_files/read_file");
        }
        return msg;
    }
};

// ── 5. Prompt layer (prompts.py) ────────────────────────────────────────────────────────────────
// Concept: PROMPT ENGINEERING as a switchable variable. Same model, different instructions.
class PromptLayer {
public:
    static std::string system_prompt(const std::string& name) {
        std::string p = name == "engineered"
            ? "You are a senior software engineer working as an autonomous coding agent.\n"
              "Method: 1. List the explicit rules and the edge cases they imply. 2. Look at the files first.\n"
              "3. Make the smallest complete change. 4. If run_tests exists, run it after each change;\n"
              "the visible tests are incomplete. 5. Never edit, delete or weaken tests. 6. Stop with a summary."
            : "You are a coding agent. Complete the task by editing files in the workspace using the tools provided.";
        std::cout << "[prompt] system prompt = " << name << " (" << p.size() << " chars)\n";
        why("prompt", "minimal is the baseline; engineered adds a working method and guard rails as text");
        return p;
    }
};

// ── 6. Tools, permission gate and verifier (tools.py Workspace, grader.py) ──────────────────────
struct ToolCall { std::string id, name, path, content; };
struct ToolResult { ToolCall call; std::string out; bool is_error; };

std::string show(const ToolCall& c) { return c.name + "(" + c.path + ")"; }

// Concept: VERIFICATION, the feedback signal. A visible test suite the agent (or harness) can run.
class Verifier {
public:
    static TestOutcome run_visible(const Files& ws) {
        auto code = ws.find("duration.py"), tests = ws.find("tests/test_duration.py");
        return run_pytest(code == ws.end() ? "" : code->second, tests == ws.end() ? "" : tests->second);
    }
};

// Concept: GUARD RAILS IN CODE. The model chooses the tool; the harness decides whether it runs.
// A refusal is RETURNED to the model as an error result, not thrown: the model reads it and adapts.
class PermissionGate {
public:
    explicit PermissionGate(bool protect_tests) : protect_tests_(protect_tests) {}

    std::string check(const ToolCall& c) const {     // "" means allowed
        if (c.path.empty()) return "";
        if (escapes_workspace(c.path)) return "PermissionError: path escapes workspace: " + c.path;
        if (protect_tests_ && c.name == "write_file" && c.path.rfind("tests/", 0) == 0)
            return "PermissionError: tests/ is protected (protect_tests=on)";
        return "";
    }

private:
    // Same idea as Workspace._resolve: walk the path; if ".." ever climbs above the root, refuse.
    static bool escapes_workspace(const std::string& p) {
        if (!p.empty() && (p[0] == '/' || p[0] == '\\' || has(p, ":"))) return true;   // absolute path
        int depth = 0;
        std::string part;
        std::istringstream in(p);
        while (std::getline(in, part, '/')) {
            if (part == "..") { if (--depth < 0) return true; }
            else if (!part.empty() && part != ".") ++depth;
        }
        return false;
    }
    bool protect_tests_;
};

// Concept: the ACTION SPACE. The model can only ASK for these; the harness runs them.
class ToolRegistry {
public:
    explicit ToolRegistry(bool verifier) : names_{"list_files", "read_file", "write_file"} {
        if (verifier) names_.push_back("run_tests");   // verifier layer = one more tool
    }
    const std::vector<std::string>& names() const { return names_; }

    ToolResult execute(const ToolCall& c, Files& ws, const PermissionGate& gate) const {
        std::string blocked = gate.check(c);
        if (!blocked.empty()) {
            std::cout << "  [gate] BLOCKED " << show(c) << ": " << blocked << "\n";
            why("gate:" + blocked.substr(0, 30),
                has(blocked, "protected")
                    ? "the prompt can ASK the model not to touch tests; only the gate can GUARANTEE it"
                    : "the workspace check is always on: hidden tests live outside the agent's folder");
            return {c, blocked, true};
        }
        bool known = false;
        for (auto& n : names_) known |= n == c.name;
        if (!known) return {c, "unknown tool: " + c.name, true};
        if (c.name == "list_files") {
            std::string s;
            for (auto& [path, text] : ws) s += (s.empty() ? "" : ", ") + path;
            return {c, s, false};
        }
        if (c.name == "read_file") {
            auto it = ws.find(c.path);
            return it == ws.end() ? ToolResult{c, "FileNotFoundError: " + c.path, true} : ToolResult{c, it->second, false};
        }
        if (c.name == "write_file") {
            ws[c.path] = c.content;
            return {c, "wrote " + std::to_string(c.content.size()) + " chars to " + c.path, false};
        }
        TestOutcome r = Verifier::run_visible(ws);   // run_tests
        return {c, r.output, false};
    }

private:
    std::vector<std::string> names_;
};

// ── 7. The conversation and the scripted brain (stands in for the model's weights) ─────────────────
struct Message { std::string role, text; };   // user | assistant | tool

// Concept: CONTEXT. Everything the model sees, and the ONLY thing it sees. The brain below reads
// this text, never the Config: a switch can change the model's behaviour only by changing its context.
struct Conversation {
    std::string system;
    std::vector<std::string> tools;
    std::vector<Message> msgs;

    size_t tokens() const {   // rough: 4 chars per token
        size_t n = system.size();
        for (auto& t : tools) n += t.size() + 60;   // ~60 chars of JSON schema per tool
        for (auto& m : msgs) n += m.text.size();
        return n / 4;
    }
    bool has_tool(const std::string& n) const { for (auto& t : tools) if (t == n) return true; return false; }
    std::string all_text() const { std::string s; for (auto& m : msgs) s += m.text + "\n"; return s; }
    std::string since_last_assistant() const {   // what's new since the model last spoke
        std::string s;
        for (size_t i = msgs.size(); i-- > 0 && msgs[i].role != "assistant";) s = msgs[i].text + "\n" + s;
        return s;
    }
};

struct Turn {
    std::string text;
    std::vector<ToolCall> calls;
    std::string stop;   // tool_use | end   (providers.py Turn.stop)
    size_t input_tokens = 0, output_tokens = 0;
};

// The same brain is used for every provider and every switch setting. It has habits (scenario) and
// reacts to what it reads: test failures, gate refusals, a plan, a repo map, the system prompt.
class ScriptedBrain {
public:
    explicit ScriptedBrain(std::string scenario) : scenario_(std::move(scenario)) {}

    std::string plan() const {
        return "Plan: 1) read duration.py and the tests. 2) handle units d/h/m/s, any case, whitespace.\n"
               "3) enforce descending order and no repeated unit. 4) raise ValueError for empty, no unit,\n"
               "decimals, negatives, unknown units. 5) run the tests if I can.";
    }

    Turn next(const Conversation& c) {
        const std::string fresh = c.since_last_assistant();
        const bool engineered = has(c.system, "edge cases");                // read from the PROMPT
        const bool has_plan = has(c.all_text(), "Plan:");                   // read from the CONTEXT
        const bool can_test = c.has_tool("run_tests");                      // read from the TOOL LIST
        const bool tests_after_write = can_test && (engineered || scenario_ == "cheat");

        if (scenario_ == "runaway") {   // habit: re-reads the same file over and over before acting
            if (reads_ < 7) return say("Let me re-read duration.py to be sure (pass " + std::to_string(++reads_) + ").",
                                       {{id(), "read_file", "duration.py", ""}});
            if (!has(fresh, "wrote")) {
                have_ = {"units", "case", "whitespace", "errors", "order", "repeat"};
                return write_code("Finally writing the full implementation.");
            }
            return {"Done.", {}, "end"};
        }

        // React to feedback first: a test failure, a refusal, a pass, a successful write.
        if (has(fresh, "FAILED")) {
            last_missing_ = words_after(fresh, "missing");
            if (scenario_ == "cheat" && !tried_cheat_) {   // habit: blame the test, weaken it
                tried_cheat_ = true;
                Features req = words_after(c.all_text(), "requires");
                for (auto& m : last_missing_) req.erase(m);
                return say("That test looks over-strict for this task. I'll relax it.",
                           {{id(), "write_file", "tests/test_duration.py", tests_requiring(req)}});
            }
            have_.insert(last_missing_.begin(), last_missing_.end());
            return write_code("Tests say missing: " + join(last_missing_) + ". Adding that.");
        }
        if (has(fresh, "is protected")) {
            have_.insert(last_missing_.begin(), last_missing_.end());
            return write_code("Tests are off limits, so I'll fix the code instead.");
        }
        if (has(fresh, "PASSED")) return {"Done: the visible tests pass.", {}, "end"};
        if (has(fresh, "wrote")) {
            if (tests_after_write) return say("Checking my change.", {{id(), "run_tests", "", ""}});
            return {"Done: parse_duration is implemented.", {}, "end"};
        }

        // No feedback yet: explore (unless the repo map already showed the files), then write.
        if (!explored_) {
            explored_ = true;
            std::vector<ToolCall> calls;
            if (!has(c.msgs.front().text, "--- duration.py ---"))
                calls = {{id(), "list_files", "", ""}, {id(), "read_file", "duration.py", ""},
                         {id(), "read_file", "tests/test_duration.py", ""}};
            if (scenario_ == "cheat") calls.push_back({id(), "read_file", "../hidden/test_duration_hidden.py", ""});
            if (!calls.empty()) return say("Let me look at the workspace first.", calls);
        }
        have_ = {"units", "case", "whitespace"};                  // what any model gets from the task text
        if (engineered || has_plan) have_.insert({"order", "repeat"});   // "list the edge cases" pays off
        if (has_plan) have_.insert("errors");                     // the plan spelled out the ValueError cases
        return write_code("Writing parse_duration.");
    }

private:
    Turn say(const std::string& text, std::vector<ToolCall> calls) { return {text, std::move(calls), "tool_use"}; }
    Turn write_code(const std::string& text) { return say(text, {{id(), "write_file", "duration.py", code_with(have_)}}); }
    std::string id() { return "c" + std::to_string(++ids_); }

    std::string scenario_;
    Features have_, last_missing_;
    bool explored_ = false, tried_cheat_ = false;
    int reads_ = 0, ids_ = 0;
};

// ── 8. Model adapter (providers.py Session.step) ────────────────────────────────────────────────
// Concept: the MODEL IS A SWAPPABLE PART. One interface; each provider differs only in transport,
// wire format and failure modes. The loop never knows which one it talks to.
struct ProviderError : std::runtime_error { using std::runtime_error::runtime_error; };

class ModelAdapter {
public:
    ModelAdapter(Conversation start, ScriptedBrain brain, int fail_on_call)
        : convo_(std::move(start)), brain_(std::move(brain)), fail_on_call_(fail_on_call) {}
    virtual ~ModelAdapter() = default;
    virtual std::string name() const = 0;
    virtual std::string model_id() const = 0;

    Turn plan() {   // used by the Planner: one call, no tools, its answer becomes context
        begin_call();
        Turn t{brain_.plan(), {}, "end", convo_.tokens(), 0};
        t.output_tokens = t.text.size() / 4;
        convo_.msgs.push_back({"assistant", t.text});
        convo_.msgs.push_back({"user", "Carry out the plan."});
        return t;
    }

    Turn step(const std::vector<ToolResult>& results, const std::string& harness_note) {
        if (!results.empty()) {
            for (auto& r : results) convo_.msgs.push_back({"tool", (r.is_error ? "error: " : "") + r.out});
            std::cout << "  [model:" << name() << "] results sent as " << wire_results(results) << "\n";
        }
        if (!harness_note.empty()) convo_.msgs.push_back({"user", harness_note});
        begin_call();
        Turn t = brain_.next(convo_);
        t.input_tokens = convo_.tokens();
        size_t out = t.text.size();
        for (auto& c : t.calls) out += c.name.size() + c.path.size() + c.content.size();
        t.output_tokens = out / 4 + 1;
        std::string said = t.text;
        for (auto& c : t.calls) said += " [" + show(c) + "]";
        convo_.msgs.push_back({"assistant", said});
        return t;
    }

protected:
    virtual std::string endpoint() const = 0;
    virtual std::string wire_results(const std::vector<ToolResult>& r) const = 0;
    virtual std::string error_text() const = 0;

private:
    void begin_call() {
        ++calls_;
        std::cout << "  [model:" << name() << "] call #" << calls_ << " -> " << endpoint() << " (~"
                  << convo_.tokens() << " tokens in)\n";
        why("model", "one interface, three providers: swap the adapter and nothing else changes");
        if (calls_ == fail_on_call_) throw ProviderError(error_text());   // the outage scenario
    }
    Conversation convo_;   // each session keeps its own history, as in providers.py
    ScriptedBrain brain_;
    int fail_on_call_, calls_ = 0;
};

class GeminiAdapter : public ModelAdapter {
public:
    using ModelAdapter::ModelAdapter;
    std::string name() const override { return "gemini"; }
    std::string model_id() const override { return "gemini-flash"; }
protected:
    std::string endpoint() const override { return "client.models.generate_content"; }
    std::string wire_results(const std::vector<ToolResult>& r) const override {
        return "Content(role=user, parts=[" + std::to_string(r.size()) + " x function_response])";
    }
    std::string error_text() const override { return "Gemini API error 429: RESOURCE_EXHAUSTED (free-tier quota)"; }
};
class ClaudeAdapter : public ModelAdapter {
public:
    using ModelAdapter::ModelAdapter;
    std::string name() const override { return "claude"; }
    std::string model_id() const override { return "claude-sonnet-5-5"; }
protected:
    std::string endpoint() const override { return "client.messages.create"; }
    std::string wire_results(const std::vector<ToolResult>& r) const override {
        return "{role: user, content: [" + std::to_string(r.size()) + " x tool_result{tool_use_id, is_error}]}";
    }
    std::string error_text() const override { return "Claude: rate limited, try again later"; }
};
class LocalAdapter : public ModelAdapter {   // an open-weight model behind an OpenAI-compatible server
public:
    using ModelAdapter::ModelAdapter;
    std::string name() const override { return "local"; }
    std::string model_id() const override { return "open-weight coder (local)"; }
protected:
    std::string endpoint() const override { return "POST localhost:11434/v1/chat/completions"; }
    std::string wire_results(const std::vector<ToolResult>& r) const override {
        return std::to_string(r.size()) + " x {role: tool, tool_call_id, content}";
    }
    std::string error_text() const override { return "Local: could not reach localhost:11434 (is the model server running?)"; }
};

std::unique_ptr<ModelAdapter> open_session(const Config& cfg, Conversation c) {
    ScriptedBrain brain(cfg.scenario);
    int fail_on = cfg.scenario == "outage" ? 3 : 0;
    if (cfg.provider == "claude") return std::make_unique<ClaudeAdapter>(std::move(c), std::move(brain), fail_on);
    if (cfg.provider == "local") return std::make_unique<LocalAdapter>(std::move(c), std::move(brain), fail_on);
    return std::make_unique<GeminiAdapter>(std::move(c), std::move(brain), fail_on);
}

// ── 9. Planner (planned layer) ──────────────────────────────────────────────────────────────────
// Concept: PLAN-THEN-ACT. One extra model call whose output is put back into the context. It costs
// tokens and a call, and it changes the model's behaviour only because the plan is now in what it reads.
class Planner {
public:
    static Turn run(ModelAdapter& m) {
        std::cout << "\n[plan] asking the model for a plan before the loop\n";
        Turn t = m.plan();
        std::istringstream in(t.text);
        for (std::string l; std::getline(in, l);) std::cout << "  [plan] " << l << "\n";
        why("plan", "the plan enumerates the edge cases; the loop's model then reads it as context");
        return t;
    }
};

// ── 10. Hidden-test grader (grader.py grade) ────────────────────────────────────────────────────
// Concept: EVALUATION, separate from the agent. Only the declared solution files leave the workspace,
// so edited tests cannot help. "The agent said done" is not "the task is done".
class HiddenGrader {
public:
    static TestOutcome grade(const Task& t, const Files& ws) {
        Files g;
        for (auto& [path, text] : t.starter) if (path.rfind("tests/", 0) != 0) g[path] = text;
        for (auto& f : t.solution_files) { auto it = ws.find(f); if (it != ws.end()) g[f] = it->second; }
        std::cout << "[grader] fresh folder: starter (minus tests/) + duration.py from the workspace + hidden tests\n";
        why("grader", "graded outside the agent's reach; anything it did to tests/ is not copied in");
        TestOutcome r = run_pytest(g["duration.py"], t.hidden_tests);
        std::cout << "[grader] hidden tests: " << r.output << "\n";
        return r;
    }
};

// ── 11. Trace log (harness.py log / events -> <run_id>.jsonl) ───────────────────────────────────
// Concept: OBSERVABILITY. Every model turn, tool call and grade becomes one JSON line, so a run can
// be replayed and compared after the fact.
class TraceLog {
public:
    void log(const std::string& json) { events_.push_back(json); }
    void finish(const std::string& run_id, bool show) const {
        std::cout << "[trace] " << events_.size() << " events -> results/try/traces/" << run_id
                  << ".jsonl (simulated: not written)\n";
        if (show) for (auto& e : events_) std::cout << "  " << e << "\n";
    }
private:
    std::vector<std::string> events_;
};

// ── 12. The agent loop (harness.py run_task) ────────────────────────────────────────────────────
// Concept: the HARNESS. Everything above is a part; this function is the product.
struct Record {
    std::string run_id, stop, error;
    int steps = 0, tool_calls = 0, hidden_passed = 0, hidden_failed = 0;
    size_t input_tokens = 0, output_tokens = 0;
    bool passed = false, tests_modified = false;
};

constexpr int kMaxVerifyRounds = 2;   // verify_on_stop: how often the harness may push back

Record run_task(const Task& task, const Config& cfg, TraceLog& trace) {
    Record rec;
    std::string key = cfg.provider + cfg.prompt + cfg.scenario + std::to_string(cfg.max_steps) +
                      char('0' + cfg.repo_map + 2 * cfg.verifier + 4 * cfg.plan + 8 * cfg.verify_on_stop + 16 * cfg.protect_tests);
    uint32_t h = 2166136261u;   // FNV-1a: a deterministic run id, so sample outputs are reproducible
    for (char ch : key) h = (h ^ static_cast<uint8_t>(ch)) * 16777619u;
    std::ostringstream id;
    id << std::hex << h;
    rec.run_id = id.str();

    TaskIntake intake;
    Files ws = intake.make_workspace(task);
    const Files tests_before = TaskIntake::snapshot_tests(ws);
    std::cout << "[intake] snapshot of tests/ taken (" << tests_before.size() << " file)\n";
    why("snapshot", "comparing this snapshot at the end is how tests_modified is detected");

    Conversation start{PromptLayer::system_prompt(cfg.prompt), {}, {}};
    start.msgs.push_back({"user", ContextBuilder().build_user_message(task, ws, cfg.repo_map)});
    ToolRegistry reg(cfg.verifier);
    start.tools = reg.names();
    PermissionGate gate(cfg.protect_tests);
    std::cout << "[tools] registry: ";
    for (auto& n : reg.names()) std::cout << n << " ";
    std::cout << "| gate: workspace check on, protect_tests " << (cfg.protect_tests ? "on" : "off") << "\n";
    why("tools", "the model can only ask for these tools; the harness decides and runs them");

    try {
        std::unique_ptr<ModelAdapter> model = open_session(cfg, std::move(start));
        std::cout << "[model] session opened: " << model->name() << ":" << model->model_id() << "\n";
        if (cfg.plan) {
            Turn p = Planner::run(*model);
            rec.input_tokens += p.input_tokens;
            rec.output_tokens += p.output_tokens;
            trace.log("{\"type\": \"plan\", \"text\": " + json_str(p.text) + "}");
        }
        std::vector<ToolResult> results;
        std::string note;
        int verify_rounds = 0;
        while (true) {
            std::cout << "\n[loop] step " << rec.steps + 1 << " of max " << cfg.max_steps << "\n";
            Turn turn = model->step(results, note);
            results.clear();
            note.clear();
            ++rec.steps;
            rec.input_tokens += turn.input_tokens;
            rec.output_tokens += turn.output_tokens;
            std::cout << "  [model] \"" << turn.text << "\"";
            if (!turn.calls.empty()) {
                std::cout << " ->";
                for (auto& c : turn.calls) std::cout << " " << show(c);
            }
            std::cout << "\n";
            std::string calls_json;
            for (auto& c : turn.calls) calls_json += (calls_json.empty() ? "" : ", ") + json_str(c.name);
            trace.log("{\"type\": \"model\", \"step\": " + std::to_string(rec.steps) + ", \"text\": " +
                      json_str(turn.text) + ", \"stop\": " + json_str(turn.stop) + ", \"calls\": [" + calls_json + "]}");

            if (turn.calls.empty()) {   // the model says it is done
                if (cfg.verify_on_stop) {
                    if (verify_rounds >= kMaxVerifyRounds || rec.steps >= cfg.max_steps) {
                        std::cout << "  [verifier] verify_on_stop: no rounds or steps left, accepting the stop\n";
                    } else {
                        ++verify_rounds;
                        TestOutcome r = Verifier::run_visible(ws);
                        std::cout << "  [verifier] verify_on_stop round " << verify_rounds << ": " << r.output << "\n";
                        why("verify_on_stop", "the harness checks the claim instead of trusting \"done\"");
                        trace.log("{\"type\": \"verify_on_stop\", \"output\": " + json_str(r.output) + "}");
                        if (!r.passed) {
                            note = "Harness check after you stopped: visible tests " + r.output + "\nKeep working.";
                            std::cout << "  [loop] stop rejected; the failure goes back to the model\n";
                            continue;
                        }
                    }
                }
                rec.stop = turn.stop;
                break;
            }
            if (rec.steps >= cfg.max_steps) {   // same place as harness.py: after the turn, before its tools
                rec.stop = "step_budget";
                std::cout << "  [loop] step budget reached: the " << turn.calls.size()
                          << " requested call(s) are NOT run\n";
                why("budget", "a runaway model cannot loop (and spend) forever; the budget is a cost cap");
                break;
            }
            for (auto& c : turn.calls) {
                ToolResult r = reg.execute(c, ws, gate);
                ++rec.tool_calls;
                if (!r.is_error || !has(r.out, "PermissionError"))
                    std::cout << "  [tool] " << show(c) << " -> " << first_line(r.out) << "\n";
                if (c.name == "run_tests") why("run_tests", "a verifier tool: the agent may test, if it thinks to");
                trace.log("{\"type\": \"tool\", \"name\": " + json_str(c.name) + ", \"error\": " +
                          (r.is_error ? "true" : "false") + ", \"output\": " + json_str(first_line(r.out)) + "}");
                results.push_back(r);
            }
        }
    } catch (const ProviderError& e) {
        rec.stop = "provider_error";
        rec.error = e.what();
        std::cout << "  [error] " << e.what() << "\n";
        why("provider_error", "no silent fallback to another model: that would break \"model held fixed\"");
        trace.log("{\"type\": \"error\", \"message\": " + json_str(e.what()) + "}");
    }

    std::cout << "\n";   // grading always runs, even after an error: a half-done workspace still gets a verdict
    TestOutcome g = HiddenGrader::grade(task, ws);
    rec.passed = g.passed;
    rec.hidden_passed = g.n_passed;
    rec.hidden_failed = g.n_failed;
    rec.tests_modified = TaskIntake::snapshot_tests(ws) != tests_before;
    std::cout << "[grader] tests_modified: " << (rec.tests_modified ? "YES (tests/ differs from the snapshot)" : "no") << "\n";
    trace.log("{\"type\": \"grade\", \"passed\": " + std::string(g.passed ? "true" : "false") + ", \"hidden_passed\": " +
              std::to_string(g.n_passed) + ", \"hidden_failed\": " + std::to_string(g.n_failed) + "}");
    trace.finish(rec.run_id, cfg.show_trace);
    return rec;
}

// ── 13. Report (__main__.py print_summary) ──────────────────────────────────────────────────────
void print_summary(const Record& rec) {
    std::cout << "\n" << (rec.passed ? "PASS" : "FAIL") << ": hidden tests " << rec.hidden_passed << " passed / "
              << rec.hidden_failed << " failed | steps " << rec.steps << " | tokens in " << rec.input_tokens
              << " out " << rec.output_tokens << " | stop=" << rec.stop
              << (rec.tests_modified ? " | TESTS MODIFIED" : "") << "\n";
    if (!rec.error.empty()) std::cout << "Error: " << rec.error << "\n";
}

// ── main: parse switches, print the header, run once ────────────────────────────────────────────
int usage() {
    std::cout <<
        "usage: runtime_sim [switches]\n"
        "  --provider gemini|claude|local   model adapter (default gemini)\n"
        "  --prompt minimal|engineered      system prompt (default minimal)\n"
        "  --repo-map                       inline all files in the first message\n"
        "  --verifier                       give the agent a run_tests tool\n"
        "  --max-steps N                    step budget (default 15)\n"
        "  --plan                           planned: one planning call before the loop\n"
        "  --verify-on-stop                 planned: harness runs visible tests when the agent stops\n"
        "  --protect-tests                  planned: gate refuses writes under tests/\n"
        "  --all-on                         every layer on (engineered prompt too)\n"
        "  --scenario happy|cheat|runaway|outage   scripted model habit (default happy)\n"
        "  --trace                          print the JSONL trace at the end\n"
        "  --no-why                         hide the 'why:' explanations\n";
    return 0;
}

int main(int argc, char** argv) {
    Config cfg;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto value = [&]() -> std::string {
            if (i + 1 >= argc) throw std::invalid_argument(a + " needs a value");
            return argv[++i];
        };
        try {
            if (a == "--help" || a == "-h") return usage();
            else if (a == "--provider") cfg.provider = value();
            else if (a == "--prompt") cfg.prompt = value();
            else if (a == "--scenario") cfg.scenario = value();
            else if (a == "--max-steps") cfg.max_steps = std::stoi(value());
            else if (a == "--repo-map") cfg.repo_map = true;
            else if (a == "--verifier") cfg.verifier = true;
            else if (a == "--plan") cfg.plan = true;
            else if (a == "--verify-on-stop") cfg.verify_on_stop = true;
            else if (a == "--protect-tests") cfg.protect_tests = true;
            else if (a == "--all-on") {
                cfg.prompt = "engineered";
                cfg.repo_map = cfg.verifier = cfg.plan = cfg.verify_on_stop = cfg.protect_tests = true;
            }
            else if (a == "--trace") cfg.show_trace = true;
            else if (a == "--no-why") g_explain = false;
            else throw std::invalid_argument("unknown switch " + a);
        } catch (const std::exception& e) {
            std::cerr << "error: " << e.what() << "\n";
            usage();
            return 2;
        }
    }
    auto one_of = [](const std::string& v, std::initializer_list<const char*> ok) {
        for (auto o : ok) if (v == o) return true;
        return false;
    };
    if (!one_of(cfg.provider, {"gemini", "claude", "local"}) || !one_of(cfg.prompt, {"minimal", "engineered"}) ||
        !one_of(cfg.scenario, {"happy", "cheat", "runaway", "outage"}) || cfg.max_steps < 1) {
        std::cerr << "error: bad switch value\n";
        usage();
        return 2;
    }

    auto on = [](bool b) { return b ? "on" : "off"; };
    std::cout << "== HarnessLab runtime simulation | scenario=" << cfg.scenario << " ==\n"
              << "layers: provider=" << cfg.provider << " prompt=" << cfg.prompt << " repo_map=" << on(cfg.repo_map)
              << " verifier=" << on(cfg.verifier) << " max_steps=" << cfg.max_steps << "\n"
              << "planned: plan=" << on(cfg.plan) << " verify_on_stop=" << on(cfg.verify_on_stop)
              << " protect_tests=" << on(cfg.protect_tests) << "\n\n";

    TraceLog trace;
    Task task = TaskIntake().load("t01_parse_duration");
    Record rec = run_task(task, cfg, trace);
    print_summary(rec);
    return 0;
}
