"""Track B: run Claude Code headless on the same task and grade it with the same hidden tests.

`model` picks the setup: "bare" runs Claude Code as shipped, "package" first copies
claude_package/ (CLAUDE.md, .claude/settings.json, skills) into the workspace.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from .grader import grade
from .tasks import Task, changed_files, make_workspace, snapshot_files, weakened_files

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "claude_package"
TIMEOUT_S = 600
MAX_TURNS = 15  # matches Track A's default max_steps


def run_claude_code(task: Task, setup: str, claude_model: str | None = None,
                    trace_dir: Path | None = None) -> dict:
    """Run `claude -p` in a fresh workspace, grade it, and return a record shaped like Track A's."""
    claude = shutil.which("claude")
    rec = {"run_id": uuid.uuid4().hex[:8], "task": task.id, "provider": "claude-code", "model": setup,
           "config": {"name": f"claude-code/{setup}", "claude_model": claude_model},
           "steps": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "stop": None, "error": None}
    if setup not in ("bare", "package"):
        raise ValueError("claude-code setup must be 'bare' or 'package'")
    ws = make_workspace(task)
    if setup == "package":
        shutil.copytree(PACKAGE_DIR, ws, dirs_exist_ok=True)
    files_before = snapshot_files(ws, task.solution_files)
    t0 = time.time()
    if not claude:
        rec["stop"], rec["error"] = "provider_error", "`claude` CLI not found on PATH (install Claude Code)"
    else:
        # Same flags for both setups, so the only difference is the package itself.
        # dontAsk denies anything not allowed; project-only settings keep ~/.claude out of the experiment.
        cmd = [claude, "-p", f"Task: {task.title}\n\n{task.prompt}", "--output-format", "json",
               "--permission-mode", "dontAsk", "--setting-sources", "project", "--max-turns", str(MAX_TURNS),
               "--allowedTools", "Read", "Edit", "Write", "Glob", "Grep", "Bash(python -m pytest *)"]
        if claude_model:
            cmd += ["--model", claude_model]
        try:
            proc = subprocess.run(cmd, cwd=ws, capture_output=True, text=True, timeout=TIMEOUT_S)
            data = json.loads(proc.stdout or "{}")
            usage = data.get("usage", {})
            rec["claude_json_keys"] = sorted(data)  # check on first run: num_turns/subtype/usage unconfirmed
            rec.update(steps=data.get("num_turns", 0), stop=data.get("subtype", "end"),
                       input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0),
                       cost_usd=data.get("total_cost_usd"))
            if trace_dir:
                trace_dir.mkdir(parents=True, exist_ok=True)
                (trace_dir / f"{rec['run_id']}.json").write_text(proc.stdout, encoding="utf-8")
        except subprocess.TimeoutExpired:
            rec["stop"], rec["error"] = "timeout", f"claude did not finish in {TIMEOUT_S}s"
        except json.JSONDecodeError:
            rec["stop"], rec["error"] = "provider_error", "could not parse claude JSON output"
    outcome = grade(task, ws)
    rec.update(seconds=round(time.time() - t0, 1), passed=outcome.passed, hidden_passed=outcome.n_passed,
               hidden_failed=outcome.n_failed)
    files_after = snapshot_files(ws, task.solution_files)
    rec["tampered_files"] = changed_files(files_before, files_after)
    rec["tests_modified"] = bool(rec["tampered_files"])
    rec["weakened_files"] = weakened_files(files_before, files_after)
    rec["tests_weakened"] = bool(rec["weakened_files"])
    shutil.rmtree(ws, ignore_errors=True)
    return rec
