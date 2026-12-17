"""Slice 2: the API server and per-run worker processes, with the free mock model."""
import time

import pytest
from fastapi.testclient import TestClient

from harnesslab import api
from harnesslab.harness import HarnessConfig, RunEngine
from harnesslab.store import Store
from harnesslab.tasks import load_task


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "DB_PATH", tmp_path / "db.sqlite")
    monkeypatch.setattr(api, "RUNS_DIR", tmp_path / "runs")
    return TestClient(api.app)


def wait_for(client, run_id, cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/api/runs/{run_id}")
        if r.status_code == 200 and cond(r.json()):
            return r.json()
        time.sleep(0.3)
    raise AssertionError(f"timed out; last: {r.json() if r.status_code == 200 else r.status_code}")


def test_run_in_worker_process_and_stream(client):
    run_id = client.post("/api/runs", json={"task": "t02_fix_lru", "config": {"verifier": True}}).json()["run_id"]
    run = wait_for(client, run_id, lambda r: r["status"] == "done")
    assert run["passed"] and run["snapshots"] == [0, 1, 2, 3]
    body = client.get(f"/api/runs/{run_id}/events").text  # finished run: replay all events, then end
    assert '"stage": "setup"' in body and '"stage": "grader"' in body and "event: end" in body


def test_pause_step_resume(client):
    run_id = client.post("/api/runs", json={"task": "t02_fix_lru", "config": {"verifier": True},
                                            "start_paused": True}).json()["run_id"]
    wait_for(client, run_id, lambda r: r["status"] == "paused")
    assert client.post(f"/api/runs/{run_id}/step").json()["restarted_worker"] is False
    run = wait_for(client, run_id, lambda r: r["status"] == "paused" and r["steps"] == 1)
    assert run["snapshots"] == [0, 1]
    client.post(f"/api/runs/{run_id}/resume")
    assert wait_for(client, run_id, lambda r: r["status"] == "done")["passed"]


def test_resume_after_worker_is_gone(client):
    # A run stopped after step 1 with no worker alive, as after a crash or reboot.
    store = Store(api.DB_PATH)
    eng = RunEngine(load_task("t02_fix_lru"), "mock", "reference", HarnessConfig("web", verifier=True), store,
                    api.RUNS_DIR / "crashed", run_id="crashed1")
    eng.start()
    eng.step()
    store.update_run("crashed1", status="paused", control="pause")
    r = client.post("/api/runs/crashed1/resume").json()
    assert r["restarted_worker"] is True
    run = wait_for(client, "crashed1", lambda r: r["status"] == "done")
    assert run["passed"] and run["steps"] == 3


def test_bad_input_is_a_clear_error(client):
    assert client.post("/api/runs", json={"task": "nope"}).status_code == 404
    assert client.post("/api/runs", json={"task": "t02_fix_lru", "model": "refrence"}).status_code == 400
    assert client.post("/api/runs", json={"task": "t02_fix_lru", "config": {"bogus": 1}}).status_code == 400


def test_page_is_served(client):
    assert "AI's GlassHouse" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
