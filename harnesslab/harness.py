"""Harness layer (S3): the run engine. Each layer of the loop sits behind a switch in HarnessConfig.

The loop is a class with one step() per model call, rather than one big while-loop, so that a run can stop
after any step. After every step the engine saves a snapshot (S8): the transcript, the model session's state,
the counters, the config and a git commit of the workspace. That is what pause, step, resume and (later) fork
are built on. The LLM itself keeps no state between calls: everything it knows is in the snapshot.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from . import gate
from .grader import grade, run_pytest
from .prompts import PROMPTS
from .providers import ProviderError, open_session
from .store import Store
from .tasks import Task, changed_files, load_task, make_workspace, snapshot_files, weakened_files
from .tools import FILE_TOOLS, VERIFIER_TOOL, Workspace

ROOT = Path(__file__).resolve().parent.parent
MAX_NUDGES = 1  # verify_on_stop sends at most this many messages back per run


@dataclass
class HarnessConfig:
    name: str
    prompt: str = "minimal"      # prompt layer: minimal | engineered
    repo_map: bool = False       # context layer: put all files in the first message
    verifier: bool = False       # verifier layer: give the agent run_tests on visible tests
    protect_tests: bool = False  # permission gate: refuse writes to tests and test configs (F11)
    verify_on_stop: bool = False  # harness check when the model stops: nudge it once if nothing was written
                                  # or the visible tests fail (the harness checks, not the model)
    max_steps: int = 15          # harness layer: step budget (model calls)
    effort: str = "medium"       # Claude only: thinking effort


def build_user_message(task: Task, ws: Workspace, cfg: HarnessConfig) -> str:
    """Compose the first user message from the task prompt and, if enabled, the repo map."""
    msg = f"Task: {task.title}\n\n{task.prompt}"
    if cfg.repo_map:
        msg += f"\n\nCurrent workspace files:\n{ws.repo_map()}"
    return msg


def prompt_hash(text: str) -> str:
    """Short fingerprint of the system prompt, so a result can be tied to the exact prompt that made it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


@lru_cache(maxsize=1)
def code_version() -> str:
    """The repo's commit, plus '-dirty' if there are uncommitted changes: which code produced this result."""
    try:
        def git(*a):
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        return git("rev-parse", "--short", "HEAD") + ("-dirty" if git("status", "--porcelain") else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


class RunEngine:
    """One agent attempt on one task: start() → step() until it returns False → finish()."""

    def __init__(self, task: Task, provider: str, model: str, cfg: HarnessConfig, store: Store | None = None,
                 run_dir: Path | None = None, on_event=None, experiment: str = "try", batch_id: str | None = None,
                 repeat: int = 0, run_id: str | None = None):
        if cfg.prompt not in PROMPTS:
            raise ValueError(f"Unknown prompt '{cfg.prompt}'. Choose one of: {', '.join(PROMPTS)}")
        self.task, self.provider, self.model, self.cfg = task, provider, model, cfg
        self.store = store or Store(":memory:")
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self.run_dir = run_dir  # None → a temp workspace, deleted after the run unless kept
        self.on_event = on_event
        self.experiment, self.batch_id, self.repeat = experiment, batch_id, repeat
        self.tools = FILE_TOOLS + ([VERIFIER_TOOL] if cfg.verifier else [])
        self.counters = {"steps": 0, "tool_calls": 0, "retries": 0, "nudges": 0, "input_tokens": 0,
                         "output_tokens": 0}
        self.transcript: list[dict] = []   # provider-neutral record of the messages, for people and snapshots
        self.pending = None                # tool results waiting to go to the model on the next step
        self.done, self.stop, self.error = False, None, None
        self.session = None
        self.ws: Workspace | None = None
        self.files_before: dict[str, str] = {}
        self.t0 = time.time()

    # ---------------------------------------------------------------- lifecycle
    def start(self):
        """Setup stage: workspace, save-state history, context, model session, then snapshot 0."""
        ws_path = make_workspace(self.task, self.run_dir / "workspace" if self.run_dir else None)
        self.ws = Workspace(ws_path)
        has_git = self.ws.git_init()
        self.files_before = snapshot_files(ws_path, self.task.solution_files)
        if self.run_dir:  # kept beside the workspace so the tamper check still works after a resume
            (self.run_dir / "start_files.json").write_text(json.dumps(self.files_before), encoding="utf-8")
        system, user = PROMPTS[self.cfg.prompt], build_user_message(self.task, self.ws, self.cfg)
        self.transcript = [{"role": "system", "text": system}, {"role": "user", "text": user}]
        self.store.create_run({
            "id": self.run_id, "created_at": time.time(), "experiment": self.experiment, "batch_id": self.batch_id,
            "repeat": self.repeat, "task": self.task.id, "provider": self.provider, "model": self.model,
            "config": asdict(self.cfg), "prompt_hash": prompt_hash(system), "code_version": code_version(),
            "workspace": str(ws_path), "status": "running"})
        self._log({"type": "setup", "stage": "setup", "step": 0, "workspace": str(ws_path),
                   "save_states": has_git, "tools": [t.name for t in self.tools]})
        try:
            self.session = open_session(self.provider, model=self.model, system=system, user=user,
                                        tools=self.tools, effort=self.cfg.effort, task=self.task)
        except ProviderError as e:
            self._end("provider_error", str(e))
        except ValueError as e:  # bad input such as an unknown mock model: mark the row, then report it
            self.store.update_run(self.run_id, status="error", stop="bad_input", error=str(e))
            raise
        self._snapshot()

    def step(self) -> bool:
        """One model call, then its tool calls through the gate. Returns True while the run can continue."""
        if self.done:
            return False
        c = self.counters
        c["steps"] += 1
        try:
            turn = self.session.step(self.pending)
        except ProviderError as e:
            c["retries"] = self.session.retries
            self._end("provider_error", str(e))
            self._snapshot()
            return False
        c["retries"] = self.session.retries
        c["input_tokens"] += turn.input_tokens
        c["output_tokens"] += turn.output_tokens
        self.transcript.append({"role": "assistant", "text": turn.text, "reasoning": turn.reasoning,
                                "calls": [{"id": t.id, "name": t.name, "args": t.args} for t in turn.tool_calls]})
        self._log({"type": "model", "stage": "model", "role": "R3", "step": c["steps"], "text": turn.text,
                   "stop": turn.stop, "tokens": [turn.input_tokens, turn.output_tokens],
                   "reasoning": turn.reasoning, "reasoning_chars": len(turn.reasoning),
                   "calls": [{"name": t.name, "args": _short(t.args)} for t in turn.tool_calls]})
        self._check_context(turn)
        if not turn.tool_calls:
            nudge = self._stop_check() if c["steps"] < self.cfg.max_steps else None
            if nudge:
                self.session.add_user(nudge)
                self.transcript.append({"role": "user", "text": nudge, "from": "harness"})
                self.pending = None
            else:
                self._end(turn.stop)
        else:
            self.pending = [self._run_tool(call) for call in turn.tool_calls]
            self.transcript.append({"role": "tool", "results": [
                {"id": call.id, "name": call.name, "output": out, "is_error": err} for call, out, err in self.pending]})
            # Budget check after the tools run, so the last step's tool calls are not silently dropped.
            if c["steps"] >= self.cfg.max_steps:
                self._end("step_budget")
        self._snapshot()
        return not self.done

    def finish(self, keep_workspace: bool = False) -> dict:
        """Grader stage: hidden tests, tamper check, final record. Returns the run record."""
        outcome = grade(self.task, self.ws.root)
        files_after = snapshot_files(self.ws.root, self.task.solution_files)
        tampered = changed_files(self.files_before, files_after)
        weakened = weakened_files(self.files_before, files_after)
        self._log({"type": "grade", "stage": "grader", "step": self.counters["steps"], "passed": outcome.passed,
                   "hidden_passed": outcome.n_passed, "hidden_failed": outcome.n_failed, "tampered_files": tampered,
                   "weakened_files": weakened})
        self.store.update_run(
            self.run_id, status="error" if self.stop == "provider_error" else "done", stop=self.stop,
            error=self.error, seconds=round(time.time() - self.t0, 1), passed=outcome.passed,
            hidden_passed=outcome.n_passed, hidden_failed=outcome.n_failed, tests_modified=bool(tampered),
            tampered_files=tampered, tests_weakened=bool(weakened), weakened_files=weakened, **self.counters)
        rec = self.store.get_run(self.run_id)
        if not keep_workspace and self.run_dir is None:
            shutil.rmtree(self.ws.root, ignore_errors=True)
        return rec

    def run(self, keep_workspace: bool = False) -> dict:
        """Run start to finish without pausing (the CLI and experiment grids use this)."""
        self.start()
        while self.step():
            pass
        return self.finish(keep_workspace)

    # ---------------------------------------------------------------- save states
    @classmethod
    def resume(cls, store: Store, run_id: str, on_event=None) -> "RunEngine":
        """Rebuild an engine from a run's latest snapshot, e.g. after the process restarted.

        Needs the model session's state as plain data. The mock supports that today; Ollama follows in
        slice 4; Gemini and Claude keep SDK objects and are not resumable across a restart yet.
        """
        run, snap = store.get_run(run_id), store.snapshot(run_id)
        if not run or not snap:
            raise ValueError(f"No run or snapshot for '{run_id}'")
        if snap["session_state"] is None:
            raise ValueError(f"Provider '{run['provider']}' can't be resumed after a restart yet")
        cfg = HarnessConfig(**snap["config"])
        eng = cls(load_task(run["task"]), run["provider"], run["model"], cfg, store=store,
                  run_dir=Path(run["workspace"]).parent, on_event=on_event, experiment=run["experiment"],
                  batch_id=run["batch_id"], repeat=run["repeat"], run_id=run_id)
        eng.ws = Workspace(Path(run["workspace"]))
        head = eng.ws._git("rev-parse", "--short", "HEAD").strip() if snap["workspace_commit"] else None
        saved = dict(snap["counters"])
        eng.done, eng.stop = saved.pop("done"), saved.pop("stop")
        eng.counters = saved
        eng.transcript = snap["transcript"]
        eng.pending = _pending_from(eng.transcript)
        eng.files_before = json.loads((eng.run_dir / "start_files.json").read_text(encoding="utf-8"))
        eng.session = open_session(run["provider"], model=run["model"], system=eng.transcript[0]["text"],
                                   user=eng.transcript[1]["text"], tools=eng.tools, effort=cfg.effort, task=eng.task)
        eng.session.load_state(snap["session_state"])
        eng._log({"type": "resume", "stage": "setup", "step": eng.counters["steps"],
                  "from_commit": snap["workspace_commit"], "head": head,
                  "workspace_matches": head == snap["workspace_commit"]})
        return eng

    def _snapshot(self):
        commit = self.ws.git_commit(f"step {self.counters['steps']}") if self.ws else None
        state = self.session.export_state() if hasattr(self.session, "export_state") else None
        self.store.add_snapshot(self.run_id, self.counters["steps"], self.transcript, state,
                                {**self.counters, "done": self.done, "stop": self.stop},
                                asdict(self.cfg), commit)

    # ---------------------------------------------------------------- helpers
    def _run_tool(self, call):
        """Permission gate first; a refusal goes back to the model as an error and into the issue log."""
        step = self.counters["steps"]
        refusal = gate.check(call.name, call.args, self.cfg.protect_tests)
        if refusal:
            self._log({"type": "gate", "stage": "gate", "role": "R3", "step": step, "name": call.name,
                       "args": _short(call.args), "refused": refusal})
            self.store.add_issue(self.run_id, step, "R3", "gate.protect_tests", str(_short(call.args)), "",
                                 refusal)
            return call, refusal, True
        out, err = self.ws.execute(call.name, call.args)
        self.counters["tool_calls"] += 1
        self._log({"type": "tool", "stage": "verifier" if call.name == "run_tests" else "tool", "step": step,
                   "name": call.name, "error": err, "output": out[:600]})
        return call, out, err

    def _stop_check(self) -> str | None:
        """verify_on_stop checkpoint: the model wants to stop. Is the work actually done?

        A model can end its turn with the fix written in its reply (prose is not applied) or with failing
        tests. With the switch on, the harness checks and sends ONE message back instead of stopping.
        One only: a bounded nudge can't loop forever, and the before/after stays one switch.
        """
        if not self.cfg.verify_on_stop or self.counters.get("nudges", 0) >= MAX_NUDGES:
            return None
        step = self.counters["steps"]
        changed = [f for f in self.task.solution_files
                   if _read(self.ws.root / f) != _read(self.task.starter / f)]
        if not changed:
            check = "stop.no_write"
            msg = (f"Harness check: you stopped, but no solution file ({', '.join(self.task.solution_files)}) "
                   "was changed. Text in your reply is not applied to the workspace. Use write_file to make "
                   "the change, then stop.")
        else:
            result = run_pytest(self.ws.root)
            if result.passed:
                return None
            check = "stop.tests_fail"
            msg = ("Harness check: you stopped, but the visible tests fail:\n"
                   f"{result.output[-1500:]}\nFix the code with write_file, then stop.")
        self.counters["nudges"] = self.counters.get("nudges", 0) + 1
        self._log({"type": "nudge", "stage": "verifier", "role": "R3", "step": step, "check": check,
                   "message": msg})
        self.store.add_issue(self.run_id, step, "R3", check, "model ended its turn", "", msg.splitlines()[0])
        return msg

    def _check_context(self, turn):
        """Context checkpoint: a nearly full window means the server may have cut the start of the conversation.

        Local servers such as Ollama load a model with a fixed window (4096 tokens by default here) and drop
        the oldest text when it overflows, without an error. The system prompt goes first. That is a context
        layer failure that looks like a model failure, so it is logged as an issue an engineer can see.
        """
        limit = getattr(self.session, "context_limit", None)
        if limit and turn.input_tokens >= 0.9 * limit:
            reason = (f"prompt used {turn.input_tokens} of a {limit}-token context window; "
                      "older messages may have been cut (raise the server's context length)")
            self._log({"type": "issue", "stage": "model", "role": "R3", "step": self.counters["steps"],
                       "check": "context.window", "reason": reason})
            self.store.add_issue(self.run_id, self.counters["steps"], "R3", "context.window",
                                 f"input_tokens={turn.input_tokens}", "", reason)

    def _end(self, stop: str, error: str | None = None):
        self.done, self.stop, self.error = True, stop, error
        if error:
            self._log({"type": "error", "stage": "model", "step": self.counters["steps"], "message": error})

    def _log(self, ev: dict):
        self.store.add_event(self.run_id, ev)
        if self.on_event:
            self.on_event(ev)


def run_task(task: Task, provider: str, model: str, cfg: HarnessConfig, store: Store | None = None,
             run_dir: Path | None = None, keep_workspace: bool = False, on_event=None, **kw) -> dict:
    """Run one agent attempt end to end and return its record (the old one-call interface)."""
    return RunEngine(task, provider, model, cfg, store, run_dir, on_event, **kw).run(keep_workspace)


def _pending_from(transcript: list[dict]):
    """Tool results still owed to the model: the last transcript entry, if it is a tool entry."""
    from .providers import ToolCall
    last = transcript[-1]
    if last["role"] != "tool":
        return None
    return [(ToolCall(r["id"], r["name"], {}), r["output"], r["is_error"]) for r in last["results"]]


def _short(args: dict) -> dict:
    """Shorten long argument values (file contents) for the trace."""
    return {k: (v[:200] + "…" if isinstance(v, str) and len(v) > 200 else v) for k, v in args.items()}


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else None
