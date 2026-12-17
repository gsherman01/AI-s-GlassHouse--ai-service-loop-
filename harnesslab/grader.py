"""The ruler: runs pytest for the agent's verifier tool and for final hidden-test grading."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .tasks import Task

TEST_TIMEOUT_S = 60
SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def _test_env() -> dict:
    """The environment for agent-written code: ours minus anything that looks like a credential (D11)."""
    return {k: v for k, v in os.environ.items() if not any(m in k.upper() for m in SECRET_MARKERS)}


@dataclass
class TestOutcome:
    passed: bool
    n_passed: int
    n_failed: int
    output: str


def run_pytest(workdir: Path, target: str = "tests") -> TestOutcome:
    """Run pytest on target inside workdir and summarise the result."""
    cmd = [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider", "--no-header"]
    try:
        proc = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=TEST_TIMEOUT_S,
                              env=_test_env())
    except subprocess.TimeoutExpired:
        return TestOutcome(False, 0, 0, f"pytest timed out after {TEST_TIMEOUT_S}s")
    out = (proc.stdout + proc.stderr).strip()
    n_pass = _count(out, "passed")
    n_fail = _count(out, "failed") + _count(out, "error")
    return TestOutcome(proc.returncode == 0 and n_pass > 0, n_pass, n_fail, out)


def _count(text: str, word: str) -> int:
    """Pull 'N word' counts out of the pytest summary line."""
    m = re.findall(rf"(\d+) {word}", text)
    return int(m[-1]) if m else 0


def grade(task: Task, solution_dir: Path) -> TestOutcome:
    """Grade with hidden tests, copying in only the task's declared solution files."""
    with tempfile.TemporaryDirectory(prefix=f"grade_{task.id}_") as tmp:
        g = Path(tmp)
        shutil.copytree(task.starter, g, dirs_exist_ok=True, ignore=shutil.ignore_patterns("tests"))
        for rel in task.solution_files:
            src = solution_dir / rel
            if src.exists():
                shutil.copy2(src, g / rel)
        shutil.copytree(task.hidden, g / "hidden_tests")
        return run_pytest(g, "hidden_tests")


def validate_task(task: Task) -> list[str]:
    """Check the task itself: reference must pass hidden tests, starter must fail them."""
    problems = []
    if not grade(task, task.reference).passed:
        problems.append("reference solution fails hidden tests")
    if grade(task, task.starter).passed:
        problems.append("starter already passes hidden tests (task is trivial)")
    return problems
