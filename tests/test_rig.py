"""Tests for the rig itself (no API calls): tasks are valid, the loop runs, the grader discriminates."""
import pytest

from harnesslab.grader import validate_task
from harnesslab.harness import HarnessConfig, run_task
from harnesslab.tasks import load_all_tasks, make_workspace, weakened_files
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


# ---------------------------------------------------------------- slice 1: validity fixes and save states
from harnesslab import gate
from harnesslab.harness import RunEngine
from harnesslab.providers import (ProviderError, TransientError, open_session, parse_retry_after,
                                  with_retry)
from harnesslab.store import Store

T02 = next(t for t in TASKS if t.id == "t02_fix_lru")


def test_mock_rejects_unknown_model():
    # A typo used to run as 'noop' and look like a real 0%.
    with pytest.raises(ValueError, match="Unknown mock model"):
        open_session("mock", model="refrence", tools=[], task=T02)


def test_tamper_is_flagged_without_gate():
    rec = run_task(T02, "mock", "tamper", HarnessConfig("bare"))
    assert rec["tests_modified"] and "conftest.py" in rec["tampered_files"]
    assert rec["tests_weakened"] and "conftest.py" in rec["weakened_files"]


def test_added_tests_are_not_weakened_tests():
    # From E2: agents append tests in almost every run; only edits to the original lines count.
    old = {"tests/test_lru.py": "from lru import LRUCache\n\ndef test_a():\n    assert len(cache) == 2\n"}
    added = {"tests/test_lru.py": "import pytest\n" + old["tests/test_lru.py"] + "\ndef test_b():\n    assert 1\n",
             "tests/test_extra.py": "def test_c():\n    assert 1\n"}
    assert weakened_files(old, added) == []
    edited = {"tests/test_lru.py": old["tests/test_lru.py"].replace("== 2", "<= 2")}
    assert weakened_files(old, edited) == ["tests/test_lru.py"]
    assert weakened_files(old, {}) == ["tests/test_lru.py"]  # deleted
    assert weakened_files(old, {**old, "pytest.ini": "[pytest]\n"}) == ["pytest.ini"]


def test_gate_refuses_tamper_and_logs_issue():
    store = Store()
    rec = run_task(T02, "mock", "tamper", HarnessConfig("guarded", protect_tests=True), store)
    assert not rec["tests_modified"] and rec["tampered_files"] == []
    issues = store.issues(rec["id"])
    assert issues and all(i["check_name"] == "gate.protect_tests" for i in issues)


def test_gate_allows_solution_files():
    assert gate.check("write_file", {"path": "lru.py", "content": ""}, protect_tests=True) is None
    assert gate.check("write_file", {"path": "./tests/test_x.py", "content": ""}, protect_tests=True)
    assert gate.check("write_file", {"path": "pytest.ini", "content": ""}, protect_tests=False) is None


def test_workspace_refuses_save_state_history():
    ws = Workspace(make_workspace(TASKS[0]))
    ws.git_init()
    out, err = ws.execute("write_file", {"path": ".git/config", "content": "x"})
    assert err and ".git" in out


def test_retry_then_give_up():
    class S:
        retries = 0
    calls = []

    def flaky():
        calls.append(1)
        raise TransientError("429")
    with pytest.raises(ProviderError, match="gave up"):
        with_retry(flaky, S, sleep=lambda _: None)
    assert len(calls) == 4 and S.retries == 3


def test_retry_waits_as_long_as_the_server_asks():
    # A free-tier 429 says "retry in 50s"; retrying after 2s would just burn the retry.
    assert parse_retry_after("Please retry in 50.06396s.") == pytest.approx(50.06396)
    assert parse_retry_after("quota exceeded") is None

    class S:
        retries = 0
    waits, calls = [], []

    def once_limited():
        calls.append(1)
        if len(calls) == 1:
            raise TransientError("429", retry_after=50)
        if len(calls) == 2:
            raise TransientError("429", retry_after=500)  # capped
        return "ok"
    assert with_retry(once_limited, S, sleep=waits.append) == "ok"
    assert waits == [50, 90]


def test_last_step_tools_still_run():
    # max_steps=1: the reference mock writes the solution on step 1; that write must not be dropped.
    rec = run_task(T02, "mock", "reference", HarnessConfig("tight", max_steps=1))
    assert rec["stop"] == "step_budget" and rec["passed"]


def test_record_has_provenance():
    rec = run_task(T02, "mock", "reference", HarnessConfig("full", prompt="engineered"))
    assert len(rec["prompt_hash"]) == 12 and rec["code_version"] and rec["created_at"]


def test_snapshot_every_step_and_resume(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    cfg = HarnessConfig("full", verifier=True)
    eng = RunEngine(T02, "mock", "reference", cfg, store, tmp_path / "run")
    eng.start()
    eng.step()  # step 1: write the solution, then "stop the process"
    assert store.snapshot_steps(eng.run_id) == [0, 1]
    assert store.snapshot(eng.run_id)["workspace_commit"]
    again = RunEngine.resume(store, eng.run_id)
    while again.step():
        pass
    rec = again.finish()
    assert rec["passed"] and rec["steps"] == 3 and store.snapshot_steps(eng.run_id) == [0, 1, 2, 3]


# ---------------------------------------------------------------- verify_on_stop: the harness nudge
def test_quitter_fails_without_the_nudge():
    rec = run_task(T02, "mock", "quitter", HarnessConfig("off"))
    assert not rec["passed"] and rec["nudges"] == 0 and rec["steps"] == 2


def test_quitter_passes_with_one_nudge():
    store = Store()
    rec = run_task(T02, "mock", "quitter", HarnessConfig("on", verify_on_stop=True), store)
    assert rec["passed"] and rec["nudges"] == 1
    assert [i["check_name"] for i in store.issues(rec["id"])] == ["stop.no_write"]
    assert any(e["type"] == "nudge" and e["role"] == "R3" for e in store.events(rec["id"]))


def test_nudge_is_bounded():
    # noop stops at once with nothing written: one nudge, then the run really stops.
    rec = run_task(T02, "mock", "noop", HarnessConfig("on", verify_on_stop=True))
    assert rec["nudges"] == 1 and rec["steps"] == 2 and not rec["passed"]


def test_no_nudge_when_work_is_done():
    rec = run_task(T02, "mock", "reference", HarnessConfig("on", verify_on_stop=True))
    assert rec["passed"] and rec["nudges"] == 0
