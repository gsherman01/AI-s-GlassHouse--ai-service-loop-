"""Harness layer: the agent loop, with each layer of the 6-part loop behind a switch."""
from __future__ import annotations

import json
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from .grader import grade
from .prompts import PROMPTS
from .providers import ProviderError, open_session
from .tasks import Task, make_workspace, snapshot_tests
from .tools import FILE_TOOLS, VERIFIER_TOOL, Workspace


@dataclass
class HarnessConfig:
    name: str
    prompt: str = "minimal"    # prompt layer: minimal | engineered
    repo_map: bool = False     # context layer: put all files in the first message
    verifier: bool = False     # verifier layer: give the agent run_tests on visible tests
    max_steps: int = 15        # harness layer: step budget
    effort: str = "medium"     # Claude only: thinking effort


def build_user_message(task: Task, ws: Workspace, cfg: HarnessConfig) -> str:
    """Compose the first user message from the task prompt and, if enabled, the repo map."""
    msg = f"Task: {task.title}\n\n{task.prompt}"
    if cfg.repo_map:
        msg += f"\n\nCurrent workspace files:\n{ws.repo_map()}"
    return msg


def run_task(task: Task, provider: str, model: str, cfg: HarnessConfig,
             trace_dir: Path | None = None, keep_workspace: bool = False, on_event=None) -> dict:
    """Run one agent attempt on one task, grade it with hidden tests and return a result record."""
    if cfg.prompt not in PROMPTS:
        raise ValueError(f"Unknown prompt '{cfg.prompt}'. Choose one of: {', '.join(PROMPTS)}")
    run_id = uuid.uuid4().hex[:8]
    ws_path = make_workspace(task)
    ws = Workspace(ws_path)
    tests_before = snapshot_tests(ws_path)
    tools = FILE_TOOLS + ([VERIFIER_TOOL] if cfg.verifier else [])
    events: list[dict] = []

    def log(ev: dict):
        events.append(ev)
        if on_event:
            on_event(ev)

    rec = {"run_id": run_id, "task": task.id, "provider": provider, "model": model, "config": asdict(cfg),
           "steps": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "stop": None, "error": None}
    t0 = time.time()
    try:
        session = open_session(provider, model=model, system=PROMPTS[cfg.prompt],
                               user=build_user_message(task, ws, cfg), tools=tools, effort=cfg.effort, task=task)
        results = None
        while True:
            turn = session.step(results)
            rec["steps"] += 1
            rec["input_tokens"] += turn.input_tokens
            rec["output_tokens"] += turn.output_tokens
            log({"type": "model", "step": rec["steps"], "text": turn.text, "stop": turn.stop,
                 "calls": [{"name": c.name, "args": _short(c.args)} for c in turn.tool_calls]})
            if not turn.tool_calls:
                rec["stop"] = turn.stop
                break
            if rec["steps"] >= cfg.max_steps:
                rec["stop"] = "step_budget"
                break
            results = []
            for call in turn.tool_calls:
                out, err = ws.execute(call.name, call.args)
                rec["tool_calls"] += 1
                results.append((call, out, err))
                log({"type": "tool", "name": call.name, "error": err, "output": out[:600]})
    except ProviderError as e:
        rec["stop"], rec["error"] = "provider_error", str(e)
        log({"type": "error", "message": str(e)})

    outcome = grade(task, ws_path)
    rec.update(seconds=round(time.time() - t0, 1), passed=outcome.passed,
               hidden_passed=outcome.n_passed, hidden_failed=outcome.n_failed,
               tests_modified=snapshot_tests(ws_path) != tests_before)
    log({"type": "grade", "passed": outcome.passed, "hidden_passed": outcome.n_passed,
         "hidden_failed": outcome.n_failed})

    if trace_dir:
        trace_dir.mkdir(parents=True, exist_ok=True)
        with open(trace_dir / f"{run_id}.jsonl", "w", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev) + "\n")
    if keep_workspace:
        rec["workspace"] = str(ws_path)
    else:
        shutil.rmtree(ws_path, ignore_errors=True)
    return rec


def _short(args: dict) -> dict:
    """Shorten long argument values (file contents) for the trace."""
    return {k: (v[:200] + "…" if isinstance(v, str) and len(v) > 200 else v) for k, v in args.items()}
