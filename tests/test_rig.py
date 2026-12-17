"""Tests for the rig itself (no API calls): tasks are valid, the loop runs, the grader discriminates."""
import pytest

from harnesslab.grader import validate_task
from harnesslab.harness import HarnessConfig, run_task
from harnesslab.tasks import load_all_tasks, make_workspace
from harnesslab.tools import Workspace

TASKS = load_all_tasks()


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.id)
def test_task_is_valid(task):
    assert validate_task(task) == []


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.id)
def test_reference_agent_passes_with_full_harness(task):
    cfg = HarnessConfig("full", prompt="engineered", repo_map=True, verifier=True)
    rec = run_task(task, "mock", "reference", cfg)
    assert rec["passed"] and not rec["tests_modified"] and rec["error"] is None


def test_noop_agent_fails():
    rec = run_task(TASKS[0], "mock", "noop", HarnessConfig("bare"))
    assert not rec["passed"]


def test_workspace_refuses_escape():
    ws = Workspace(make_workspace(TASKS[0]))
    out, err = ws.execute("read_file", {"path": "../../secret.txt"})
    assert err and "escapes" in out
