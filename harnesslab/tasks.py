"""Task loading and workspace setup, shared by Track A (harnesslab) and Track B (Claude Code)."""
from __future__ import annotations

import shutil
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

TASKS_DIR = Path(__file__).resolve().parent.parent / "tasks"


@dataclass
class Task:
    id: str
    title: str
    prompt: str
    solution_files: list[str]
    root: Path

    @property
    def starter(self) -> Path:
        return self.root / "starter"

    @property
    def hidden(self) -> Path:
        return self.root / "hidden"

    @property
    def reference(self) -> Path:
        return self.root / "reference"


def load_task(task_id: str) -> Task:
    """Load one task folder by id, raising a clear error if it is missing."""
    root = TASKS_DIR / task_id
    meta_file = root / "task.toml"
    if not meta_file.exists():
        known = ", ".join(t.id for t in load_all_tasks()) or "none"
        raise ValueError(f"Unknown task '{task_id}'. Known tasks: {known}")
    meta = tomllib.loads(meta_file.read_text(encoding="utf-8"))
    return Task(task_id, meta["title"], meta["prompt"].strip(), list(meta["solution_files"]), root)


def load_all_tasks() -> list[Task]:
    """Load every task folder under tasks/, sorted by id."""
    return [load_task(p.name) for p in sorted(TASKS_DIR.iterdir()) if (p / "task.toml").exists()]


def select_tasks(patterns: list[str]) -> list[Task]:
    """Return tasks whose id matches any pattern ('*' means all)."""
    from fnmatch import fnmatch
    return [t for t in load_all_tasks() if any(fnmatch(t.id, p) for p in patterns)]


def make_workspace(task: Task) -> Path:
    """Copy the task's starter files into a fresh temp folder and return its path."""
    ws = Path(tempfile.mkdtemp(prefix=f"hl_{task.id}_"))
    shutil.copytree(task.starter, ws, dirs_exist_ok=True)
    return ws


def snapshot_tests(ws: Path) -> dict[str, str]:
    """Read every file under the workspace tests/ folder, to detect tampering later."""
    tests = ws / "tests"
    if not tests.exists():
        return {}
    return {str(p.relative_to(ws)): p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(tests.rglob("*.py"))}
