# AI's GlassHouse: architecture and decisions

**Status:** v1, 2026-12-18. The baseline that the build works from. Features and decisions change only with my yes.

**Legend:** ✅ built · 🟡 partial · 🔨 planned. The status columns were last checked against the code on 2026-12-18. Where this file and the code disagree, the code wins: fix this file.

## 1. What I'm building, and why

An LLM on its own only predicts text. An AI service wraps it in layers: prompt, context, tools, harness, verifier and evaluation. My question is **where in that loop the service relies on the LLM, how good its output is at each of those points, and what lets it do that job.**

The LLM plays several roles. It talks with the user about intent, scopes the task, writes code through tools and explains what it changed. Wherever it has to decide a lot, it becomes a linchpin: a bad answer there spreads into everything after it. So I want to:

- mark every point where the LLM takes on a responsibility;
- check its output at that point, and retry or log an issue when the check fails, so an engineer can inspect the fault spot;
- be able to **pause the loop at any step, step through it slowly, and see where in the layers it is**, like save states in a game.

The lens is coding, because tests give a cheap and honest pass or fail. The user asks for a small feature in a small app; the service builds it; premade tests judge it.

## 2. The shape

```
 ┌──────────── Web UI (browser) ─────────────────────────┐
 │ Controls: task · model · layer switches               │
 │ Layer map: "you are here" in the loop (live)          │
 │ Step controls: pause · step · resume · fork           │
 │ Run view: steps, roles, checks, issues, (reasoning)   │
 └───────────────┬───────────────────────────────────────┘
                 │ HTTP (commands) + SSE (live events)
 ┌───────────────▼───────────────────────────────────────┐
 │ API server (FastAPI)                                  │
 │ /tasks /models /runs /runs/{id}/events                │
 │ /runs/{id}/pause|step|resume|fork  /issues /report    │
 └───────────────┬───────────────────────────────────────┘
                 │ one process per run
 ┌───────────────▼──────── HARNESS (run engine, harnesslab) ─────────────┐
 │ setup: copy workspace, build context, apply switches                  │
 │                                                                       │
 │ R1 Clarify ─► R2 Scope ─► ┌─ AGENT LOOP (R3 Act) ──────────────────┐  │
 │     │            │        │ messages ─► MODEL ─► reply             │  │
 │     ▼            ▼        │   tool calls? no ─► stop               │  │
 │  checkpoint   checkpoint  │   yes ─► permission gate ─► tools      │  │
 │                           │   results ─► messages; budget check    │  │
 │                           └────────────────────────────────────────┘  │
 │                                        ─► R4 Review ─► checkpoint     │
 │ after every step: save state (snapshot) · emit event                  │
 │ after the run: hidden grader · trace · issues                         │
 └──────┬──────────────────┬───────────────────┬─────────────────────────┘
        │                  │                   │
  Workspace (per run)  Model gateway       Verifier + grader
  folder + git per     Ollama · Gemini ·   premade tests only
  step, test time      Claude · Mock       (visible in loop,
  limit, no keys                            hidden after)
        │
 ┌──────▼───────────── Local storage ──────────────────────┐
 │ SQLite: runs, events, snapshots, issues · files: diffs  │
 └─────────────────────────────────────────────────────────┘
 Side track: Claude Code runner (one scenario, same task, same grader)
```

## 3. Systems

| # | System | Type | Job | Today |
|---|---|---|---|---|
| S1 | Web UI | Frontend | Controls, layer map, run view. No logic | ✅ `harnesslab/web/` |
| S2 | API server | Backend | Start and steer runs, stream events, serve results | ✅ `api.py`, `worker.py` |
| S3 | Harness / run engine | Core | Roles, agent loop, switches, budgets, stop rules | ✅ loop, `verify_on_stop` (`harness.py` `RunEngine`) · 🔨 roles R1, R2, R4 |
| S4 | Model gateway | Adapter | One interface for every provider | ✅ Gemini, Claude, Ollama (OpenAI-compatible), Mock (`providers.py`) |
| S5 | Tools + permission gate | Actions | Read, write, run tests, inside the workspace only | ✅ `tools.py`, `gate.py` |
| S6 | Context manager | Memory | Repo map, working notes, context budget and compaction | 🟡 repo map, context-window warning · 🔨 notes, compaction |
| S7 | Checkpoints + issue log | Reliability | Check each role's output; retry or file an issue | 🟡 issue log for gate, stop check and context window · 🔨 role checkpoints |
| S8 | Save states | Control flow | Snapshot every step; pause, step, resume, fork | ✅ snapshots, pause/step/resume · 🔨 fork |
| S9 | Verifier + grader | Evaluation | Run premade tests: visible during, hidden after | ✅ |
| S10 | Storage + traces | Persistence | Runs, events, snapshots, issues, diffs | ✅ SQLite (`store.py`), workspace git commit per step (when git is installed) · 🔨 diffs view |
| S11 | Report + compare | Evaluation | Tables, runs side by side, failure diagnosis | 🟡 `report` table, `show` · 🔨 side-by-side compare |
| S12 | Claude Code runner | Comparison | One scenario through Claude Code | ✅ code (`claude_code.py`) · not yet run |

## 4. The LLM's roles

| Role | The LLM acts as… | Output | Checkpoint (code, not LLM) | On failure |
|---|---|---|---|---|
| R1 Clarify | a colleague discussing intent | task spec: goal, done criteria | required fields present; user confirms | ask again, or issue |
| R2 Scope | a lead outlining the work | what gets built, which files, what counts as done | parseable; within limits | retry once, then run without scope |
| R3 Act | a coder with tools | tool calls, code changes | valid call; allowed by the gate; within budget | refuse, tell the model |
| R4 Review | a documenter | what changed and why | mentions the files actually changed | issue |
| R5 Test-writer | a tester | new tests | fail on the starter | **off**: tests are premade |

Today only **R3 Act** is built: the agent loop. R1, R2 and R4 are the design for the next step.

Every role can be switched off and can use its own model.

## 5. Save states and the layer map

The LLM keeps no state between calls: everything it "knows" is the message list the harness sends. So after every step the harness saves a snapshot of four things:

1. the messages (system prompt, request, replies, tool results);
2. the workspace (a git commit inside the run's folder);
3. the counters (step, budget used, retries);
4. the config (model, switches).

From a snapshot:

- **Pause / step / resume.** Walk through the loop one step at a time, even after a restart.
- **Fork.** Load step N, change one switch, continue. One run becomes a controlled what-if.

The point is not an exact replay: the model may answer differently each time. The point is to **walk slowly through the service loop and see what each layer did.**

**Layer map.** A small diagram of the loop in the UI that lights up the current stage: setup, clarify, scope, model call, gate, tool, verifier, review, grader. Paused, it shows where the run is stopped; on a snapshot, it shows that step's context.

**Reasoning, on the sideline.** If the model produces thinking text, it is recorded and shown beside its step, with its length. It is something to observe, not a layer to switch.

## 6. Features (the baseline)

| ID | Feature | Check marker | Status |
|---|---|---|---|
| F01 | Start a run from the web page | Pick task, model, switches → run ID | ✅ |
| F02 | Live run view | Events appear as they happen, labelled by role | ✅ |
| F03 | Layer map | The current stage is highlighted, live and when paused | ✅ |
| F04 | Save state every step | Every step has a snapshot you can open | ✅ |
| F05 | Pause / step / resume | Stop, advance one step, continue, also after a server restart | ✅ mock + Ollama after a restart |
| F06 | Fork | From step N with one switch changed → a new run linked to the old | 🔨 |
| F07 | Local model via Ollama | The same run works with no internet | ✅ |
| F08 | Layer switches | Prompt, context, scope, verifier, gate each toggle; all off = bare loop | 🟡 prompt, context, verifier, gate, stop check · scope 🔨 |
| F09 | Role checkpoints | A bad role output becomes a retry or an issue, never a crash | 🔨 |
| F10 | Issue log | Each failed check saved with role, input, output, reason | ✅ |
| F11 | Protected tests | The model tries to edit a test → refused and logged | ✅ |
| F12 | Hidden grading | Pass or fail comes from tests the model never saw | ✅ |
| F13 | Compare runs | Two runs side by side: switches, steps, result, issues | 🔨 |
| F14 | Clear errors | Model down, bad key, empty reply → a message, no traceback | ✅ |
| F15 | Claude Code comparison | One scenario, same grader, shown in compare | 🟡 runner built, not in compare |
| F16 | Mock model | The whole pipeline runs free, for tests and rehearsal | ✅ |
| F17 | Reasoning panel (sideline) | Thinking text shown per step when the model gives it | 🟡 recorded (Ollama), shown in trace |

## 7. Decisions

| # | Decision | Chosen | Why |
|---|---|---|---|
| D1 | Backend | FastAPI | Used it before; streams natively |
| D2 | Frontend | Plain HTML + JS, served by the API | Neat, not striking; no build step |
| D3 | Live updates | Server-sent events | One direction is enough |
| D4 | Runs | One process per run | A crashing run can't take down the server |
| D5 | Storage | SQLite + files | Built in, queryable, local |
| D6 | Local runtime | Ollama, OpenAI-compatible API | Instructor's ask; one adapter covers more providers |
| D7 | Local model | An 8B model with tool calling that fits 8 GB of GPU memory; qwen3:8b first | Thinking text supports the reasoning panel. Tool support to be checked before pulling |
| D8 | Demo task | A tiny app (API + local storage) with one feature to add | "The user builds something", small enough for an 8B model |
| D9 | Tests | Premade; the test-writer role is off | The instrument must not be the fault |
| D10 | Names | Product: AI's GlassHouse. Engine package: `harnesslab` | No rename churn |
| D11 | Sandbox | Separate folder + test time limit + no keys + separate venv. Docker is a stretch goal | Honest isolation without new setup |
| D12 | Save states | Snapshot every step + pause/step/resume in the skeleton; fork next | Walking through the loop is the point |

## 8. Out of scope, for now

- A real sandbox (Docker): a stated limitation unless time allows.
- Model-written tests (R5).
- Exact replay of a step: not promised, and not the goal.
