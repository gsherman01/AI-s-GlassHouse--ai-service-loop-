"""Run worker: one OS process per run (D4), steered through the database.

Why a separate process: a run that crashes, hangs in pytest or eats memory can't take the API server down,
and several runs can go at once. Why the database as the channel: the server writes a control word
('run', 'pause' or 'step') into the run's row, and the worker reads it before every step. No sockets or
queues to build, and because every step is also a snapshot, a run whose worker died can be picked up again.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .harness import HarnessConfig, RunEngine
from .store import Store
from .tasks import load_task

POLL_S = 0.25
HEARTBEAT_STALE_S = 5.0  # a live worker updates its heartbeat at least this often


def spawn(db_path: Path, spec: dict, resume: bool = False) -> subprocess.Popen:
    """Start a worker process for one run and return immediately."""
    args = [sys.executable, "-m", "harnesslab", "worker", str(db_path), json.dumps(spec)]
    if resume:
        args.append("--resume")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    root = Path(__file__).resolve().parent.parent
    return subprocess.Popen(args, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags)


def is_alive(run: dict) -> bool:
    """A worker counts as alive if it touched its heartbeat recently."""
    return bool(run.get("heartbeat")) and time.time() - run["heartbeat"] < HEARTBEAT_STALE_S


def _heartbeat(db_path: str, run_id: str, stop: threading.Event):
    """Touch the heartbeat every second from a side thread, so a long model call doesn't look like a crash."""
    store = Store(db_path)
    while True:
        if store.get_run(run_id):
            store.update_run(run_id, heartbeat=time.time())
        if stop.wait(0.5):
            return


def main(db_path: str, spec_json: str, resume: bool = False) -> int:
    """Run (or resume) one run, obeying the control word in its row between steps."""
    spec = json.loads(spec_json)
    store = Store(db_path)
    run_id = spec["run_id"]
    stop = threading.Event()
    threading.Thread(target=_heartbeat, args=(db_path, run_id, stop), daemon=True).start()
    try:
        return _drive(store, spec, run_id, resume)
    finally:
        stop.set()
        store.update_run(run_id, heartbeat=None)


def _drive(store: Store, spec: dict, run_id: str, resume: bool) -> int:
    if resume:
        eng = RunEngine.resume(store, run_id)
    else:
        cfg = HarnessConfig(**spec["config"])
        run_dir = Path(spec["runs_dir"]) / run_id
        eng = RunEngine(load_task(spec["task"]), spec["provider"], spec["model"], cfg, store, run_dir,
                        experiment=spec.get("experiment", "web"), run_id=run_id)
        try:
            eng.start()
        except ValueError:
            return 2
        store.update_run(run_id, heartbeat=time.time())  # alive from the first moment the row exists
        if spec.get("start_paused"):
            store.update_run(run_id, control="pause")
    while not eng.done:
        run = store.get_run(run_id)
        control = run["control"] or "run"
        if control == "pause":
            store.update_run(run_id, status="paused")
            time.sleep(POLL_S)
            continue
        if control == "step":  # one step, then back to paused
            store.update_run(run_id, control="pause")
        store.update_run(run_id, status="running")
        eng.step()
        store.update_run(run_id, steps=eng.counters["steps"])
    eng.finish(keep_workspace=True)
    return 0
