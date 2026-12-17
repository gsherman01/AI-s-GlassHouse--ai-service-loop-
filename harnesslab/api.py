"""API server (S2): starts and steers runs, streams their events, serves results and the web page.

The server holds no run state of its own: everything lives in SQLite, written by the worker processes.
So the server can restart at any time without losing a run (F05).
Start it with:  python -m harnesslab serve   then open http://127.0.0.1:8000
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from dataclasses import asdict, fields
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import worker
from .harness import HarnessConfig
from .prompts import PROMPTS
from .providers import MOCK_MODELS
from .store import Store
from .tasks import load_all_tasks

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
DB_PATH = Path(os.environ.get("HARNESSLAB_DB", ROOT / "results" / "glasshouse.db"))
RUNS_DIR = DB_PATH.parent / "runs"
FINISHED = {"done", "error"}
RESUMABLE = {"mock", "ollama"}  # providers whose session state is plain data

app = FastAPI(title="AI's GlassHouse", description="Walk through an AI service loop, one step at a time.")


def store() -> Store:
    return Store(DB_PATH)


class RunRequest(BaseModel):
    task: str
    provider: str = "mock"
    model: str = "reference"
    config: dict = Field(default_factory=dict)  # HarnessConfig fields: prompt, repo_map, verifier, ...
    start_paused: bool = False


@app.get("/api/tasks")
def tasks():
    return [{"id": t.id, "title": t.title, "prompt": t.prompt, "solution_files": t.solution_files}
            for t in load_all_tasks()]


@app.get("/api/models")
def models():
    """Providers and suggested models. Gemini and Claude need keys in .env; the mock is always free."""
    return {"mock": list(MOCK_MODELS), "ollama": ollama_models(),
            "gemini": ["gemini-3.5-flash", "gemini-3.5-flash-lite"], "claude": ["claude-haiku-5-5", "claude-sonnet-5-5"]}


def ollama_models() -> list[str]:
    """Models pulled into the local Ollama, or [] if it isn't running."""
    import httpx
    root = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1").removesuffix("/v1")
    try:
        names = [m["name"] for m in httpx.get(f"{root}/api/tags", timeout=2).json().get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError):
        return []
    return sorted(names, key=lambda n: (n != "qwen3:8b", n))  # the demo model first


@app.get("/api/switches")
def switches():
    """The layer switches the page can show, with their defaults."""
    return {"prompts": list(PROMPTS),
            "defaults": {f.name: f.default for f in fields(HarnessConfig) if f.name != "name"}}


@app.post("/api/runs")
def start_run(req: RunRequest):
    if req.task not in {t.id for t in load_all_tasks()}:
        raise HTTPException(404, f"Unknown task '{req.task}'")
    if req.provider == "mock" and req.model not in MOCK_MODELS:
        raise HTTPException(400, f"Unknown mock model '{req.model}'. Choose one of: {', '.join(MOCK_MODELS)}")
    try:
        cfg = HarnessConfig(name=req.config.get("name", "web"), **{k: v for k, v in req.config.items() if k != "name"})
    except TypeError as e:
        raise HTTPException(400, f"Bad switch: {e}")
    if cfg.prompt not in PROMPTS:
        raise HTTPException(400, f"Unknown prompt '{cfg.prompt}'")
    run_id = uuid.uuid4().hex[:8]
    spec = {"run_id": run_id, "task": req.task, "provider": req.provider, "model": req.model,
            "config": asdict(cfg), "runs_dir": str(RUNS_DIR), "start_paused": req.start_paused, "experiment": "web"}
    worker.spawn(DB_PATH, spec)
    return {"run_id": run_id}


@app.get("/api/runs")
def list_runs(limit: int = 30):
    return [_public(r) for r in store().recent_runs(limit)]


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    s = store()
    run = _need(s, run_id)
    return {**_public(run), "snapshots": s.snapshot_steps(run_id), "issues": s.issues(run_id)}


@app.post("/api/runs/{run_id}/{action}")
def control(run_id: str, action: str):
    """pause: stop before the next step · step: do one step, then pause · resume: carry on.

    If the run's worker is gone (the machine or process restarted), resume and step start a new worker
    from the latest snapshot.
    """
    if action not in ("pause", "step", "resume"):
        raise HTTPException(404, f"Unknown action '{action}'")
    s = store()
    run = _need(s, run_id)
    if run["status"] in FINISHED:
        raise HTTPException(409, f"Run {run_id} has finished")
    s.update_run(run_id, control={"pause": "pause", "step": "step", "resume": "run"}[action])
    restarted = False
    if action != "pause" and not worker.is_alive(run):
        if run["provider"] not in RESUMABLE:
            raise HTTPException(409, f"The worker for run {run_id} has stopped, and provider "
                                     f"'{run['provider']}' can't be resumed after a restart yet")
        worker.spawn(DB_PATH, {"run_id": run_id}, resume=True)
        restarted = True
    return {"run_id": run_id, "control": action, "restarted_worker": restarted}


@app.get("/api/runs/{run_id}/snapshots/{step}")
def snapshot(run_id: str, step: int):
    snap = store().snapshot(run_id, step)
    if not snap:
        raise HTTPException(404, f"No snapshot at step {step}")
    return snap


@app.get("/api/runs/{run_id}/events")
async def events(run_id: str, after: int = 0):
    """Server-sent events: every stored event, then new ones as the worker writes them, then 'end'."""
    async def stream():
        s, last, idle = store(), after, 0
        while True:
            for ev in s.events(run_id, last):
                last = ev["id"]
                yield f"id: {last}\ndata: {json.dumps(ev)}\n\n"
            run = s.get_run(run_id)
            if run:
                yield f"event: status\ndata: {json.dumps(_public(run))}\n\n"
            if run and run["status"] in FINISHED and not s.events(run_id, last):
                yield "event: end\ndata: {}\n\n"
                return
            idle = idle + 1 if not run else 0
            if idle > 120:  # the run never appeared (the worker failed to start)
                yield "event: end\ndata: {\"error\": \"run did not start\"}\n\n"
                return
            await asyncio.sleep(0.3)
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/issues")
def issues():
    return store().issues()


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


if WEB.exists():
    app.mount("/static", StaticFiles(directory=WEB), name="static")


def _need(s: Store, run_id: str) -> dict:
    run = s.get_run(run_id)
    if not run:
        raise HTTPException(404, f"No run '{run_id}'")
    return run


def _public(run: dict) -> dict:
    return {**run, "alive": worker.is_alive(run)}
