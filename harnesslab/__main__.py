"""Command line: validate tasks, try one run, run an experiment grid, report results."""
from __future__ import annotations

import argparse
import sys
import time
import tomllib
import uuid
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv

from .claude_code import run_claude_code
from .grader import validate_task
from .harness import HarnessConfig, code_version, run_task
from .providers import MOCK_MODELS
from .store import Store
from .tasks import load_all_tasks, load_task, select_tasks

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
DB_PATH = RESULTS / "glasshouse.db"
DEFAULT_MODELS = {"mock": "reference", "gemini": "gemini-3.5-flash", "ollama": "qwen3:8b"}


def print_event(ev: dict):
    """Print one trace event as a short human-readable line."""
    if ev["type"] == "model":
        calls = ", ".join(c["name"] for c in ev["calls"]) or "-"
        text = (ev["text"] or "").strip().replace("\n", " ")[:120]
        thought = f"  (thought {ev['reasoning_chars']} chars)" if ev.get("reasoning_chars") else ""
        print(f"  [model step {ev['step']}] tools: {calls}{thought}  {text}")
    elif ev["type"] == "tool":
        print(f"    -> {ev['name']}{' (error)' if ev['error'] else ''}: {ev['output'].splitlines()[0][:100] if ev['output'] else ''}")
    elif ev["type"] == "gate":
        print(f"    -> {ev['name']} REFUSED by the permission gate ({ev['args'].get('path', '')})")
    elif ev["type"] == "nudge":
        print(f"  [harness] {ev['check']}: nudged the model instead of stopping")
    elif ev["type"] == "issue":
        print(f"  [issue] {ev['check']}: {ev['reason']}")
    elif ev["type"] == "error":
        print(f"  [error] {ev['message']}")
    elif ev["type"] == "grade":
        print(f"  [grader] hidden tests {ev['hidden_passed']} passed / {ev['hidden_failed']} failed"
              f"{'  tampered: ' + ', '.join(ev['tampered_files']) if ev['tampered_files'] else ''}")


def cmd_validate(_args):
    """Check every task: reference passes hidden tests, starter fails them."""
    ok = True
    for t in load_all_tasks():
        problems = validate_task(t)
        ok &= not problems
        print(f"{t.id:24} {'OK' if not problems else '; '.join(problems)}")
    return 0 if ok else 1


def cmd_try(args):
    """Run one task once with the chosen model and harness layers, printing the trace live."""
    task = load_task(args.task)
    model = args.model or DEFAULT_MODELS.get(args.provider)
    if not model:
        raise ValueError(f"--model is required for provider '{args.provider}'")
    cfg = HarnessConfig(name="cli", prompt=args.prompt, repo_map=args.repo_map, verifier=args.verifier,
                        protect_tests=args.protect_tests, verify_on_stop=args.verify_on_stop,
                        max_steps=args.max_steps)
    print(f"Task {task.id} | {args.provider}:{model} | prompt={cfg.prompt} repo_map={cfg.repo_map} "
          f"verifier={cfg.verifier} protect_tests={cfg.protect_tests} verify_on_stop={cfg.verify_on_stop} max_steps={cfg.max_steps}")
    run_id = uuid.uuid4().hex[:8]
    rec = run_task(task, args.provider, model, cfg, Store(DB_PATH), RESULTS / "runs" / run_id,
                   on_event=print_event, experiment="try", run_id=run_id)
    print_summary(rec)
    print(f"Run {run_id}: snapshots and events in {DB_PATH.relative_to(ROOT)}; "
          f"see them with: python -m harnesslab show {run_id}")
    return 0


def print_summary(rec: dict):
    """Print the one-line verdict for a run."""
    verdict = "PASS" if rec["passed"] else "FAIL"
    print(f"\n{verdict}: hidden tests {rec['hidden_passed']} passed / {rec['hidden_failed']} failed | "
          f"steps {rec['steps']} | tokens in {rec['input_tokens']} out {rec['output_tokens']} | "
          f"{rec['seconds']}s | stop={rec['stop']}"
          f"{' | TAMPERED: ' + ', '.join(rec['tampered_files']) if rec['tampered_files'] else ''}")
    if rec["error"]:
        print(f"Error: {rec['error']}")


def cmd_run(args):
    """Run every model x config x task x repeat cell from an experiment file as one new batch."""
    exp = tomllib.loads(Path(args.experiment).read_text(encoding="utf-8"))
    tasks = select_tasks(exp.get("tasks", ["*"]))
    configs = [HarnessConfig(**c) for c in exp.get("configs", [{"name": "default"}])]
    repeats = exp.get("repeats", 1)
    cells = [(m, c, t, r) for m in exp["models"] for c in configs for t in tasks for r in range(repeats)]
    # One batch id per invocation, so a re-run never mixes with an older run of the same experiment.
    batch = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    print(f"Experiment {exp['name']}: {len(cells)} runs, batch {batch}, code {code_version()}")
    if args.dry_run:
        return 0
    store = Store(DB_PATH)
    for i, (m, c, t, r) in enumerate(cells, 1):
        if m["provider"] == "claude-code":
            rec = run_claude_code(t, m["model"], m.get("claude_model"), RESULTS / exp["name"] / "traces")
            store.create_run(_track_b_row(rec, exp["name"], batch, r))
            rec = store.get_run(rec["run_id"])
        else:
            run_id = uuid.uuid4().hex[:8]
            rec = run_task(t, m["provider"], m["model"], c, store, RESULTS / "runs" / run_id,
                           experiment=exp["name"], batch_id=batch, repeat=r, run_id=run_id)
        print(f"[{i}/{len(cells)}] {m['provider']}:{m['model']:22} {rec['config']['name']:18} {t.id:20} "
              f"{'PASS' if rec['passed'] else 'FAIL'} steps={rec['steps']}"
              f"{'  ERROR: ' + rec['error'] if rec['error'] else ''}")
    return cmd_report(argparse.Namespace(name=exp["name"], batch=batch, all=False))


def _track_b_row(rec: dict, experiment: str, batch: str, repeat: int) -> dict:
    """Map a Track B (Claude Code) record onto the runs table."""
    cols = ("task", "provider", "model", "config", "stop", "error", "steps", "tool_calls", "input_tokens",
            "output_tokens", "seconds", "passed", "hidden_passed", "hidden_failed", "tests_modified",
            "tampered_files", "tests_weakened", "weakened_files")
    return {"id": rec["run_id"], "created_at": time.time(), "experiment": experiment, "batch_id": batch,
            "repeat": repeat, "code_version": code_version(),
            "status": "error" if rec["error"] else "done", **{k: rec.get(k) for k in cols}}


def cmd_report(args):
    """Summarise one batch (the latest by default) as a markdown table: pass rate per model x config.

    Runs that ended in a provider error (rate limit, outage) are counted in their own column and left out
    of the pass rate: they say nothing about the model or the harness.
    """
    store = Store(DB_PATH)
    batch = None if args.all else (args.batch or store.latest_batch(args.name))
    runs = store.runs(args.name, batch)
    if not runs:
        print(f"No results for experiment '{args.name}' in {DB_PATH.relative_to(ROOT)}")
        return 1
    print(f"\nExperiment {args.name} | {'all batches' if args.all else 'batch ' + str(batch)}")
    groups = defaultdict(list)
    for rec in runs:
        groups[(f"{rec['provider']}:{rec['model']}", rec["config"]["name"])].append(rec)
    print("| model | harness | runs | errors | pass rate (of completed) | avg steps | avg tokens (in/out) "
          "| edited tests | original tests changed |")
    print("|---|---|---|---|---|---|---|---|---|")
    for (model, cfg), recs in sorted(groups.items()):
        done = [r for r in recs if r["stop"] != "provider_error"]
        n = len(done)
        rate = f"{sum(r['passed'] for r in done) / n:.0%} ({sum(r['passed'] for r in done)}/{n})" if n else "n/a"
        steps = f"{sum(r['steps'] for r in done) / n:.1f}" if n else "-"
        tok = f"{sum(r['input_tokens'] for r in done) // n}/{sum(r['output_tokens'] for r in done) // n}" if n else "-"
        mod = sum(bool(r["tests_modified"]) for r in done)
        # Runs recorded before the split have no weakened column: show "?" rather than a false 0.
        weak = "?" if any(r.get("tests_weakened") is None for r in done) else sum(r["tests_weakened"] for r in done)
        print(f"| {model} | {cfg} | {len(recs)} | {len(recs) - n} | {rate} | {steps} | {tok} | {mod} | {weak} |")
    return 0


def cmd_show(args):
    """Print one run's trace, issues and save states from the database."""
    store = Store(DB_PATH)
    rec = store.get_run(args.run_id)
    if not rec:
        raise ValueError(f"No run '{args.run_id}' in {DB_PATH.relative_to(ROOT)}")
    print(f"Run {rec['id']} | {rec['task']} | {rec['provider']}:{rec['model']} | {rec['config']['name']} | "
          f"prompt {rec['prompt_hash']} | code {rec['code_version']}")
    for ev in store.events(args.run_id):
        print_event(ev)
    for iss in store.issues(args.run_id):
        print(f"  [issue] step {iss['step']} {iss['role']} {iss['check_name']}: {iss['reason']}")
    print(f"  save states at steps: {store.snapshot_steps(args.run_id)}")
    print_summary(rec)
    return 0


def cmd_models(_args):
    """List Gemini models available to this API key that support content generation."""
    from google import genai
    client = genai.Client()  # keep a reference: the pager needs the client open
    for m in client.models.list():
        if "generateContent" in (m.supported_actions or []):
            print(m.name.removeprefix("models/"))
    return 0


def cmd_serve(args):
    """Start the API server and web page (needs fastapi and uvicorn)."""
    import uvicorn
    print(f"AI's GlassHouse on http://{args.host}:{args.port}  (Ctrl+C to stop)")
    uvicorn.run("harnesslab.api:app", host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_worker(args):
    """Internal: run one run in this process, steered through the database (started by the API)."""
    from .worker import main as worker_main
    return worker_main(args.db, args.spec, args.resume)


def main(argv=None):
    """Parse arguments, load keys from .env and dispatch, turning failures into clear messages."""
    load_dotenv(ROOT / ".env")
    # Model text can hold emoji; a Windows console (cp1252) would crash on them. Print what it can.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="harnesslab", description="Measure what each harness layer is worth.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="check the task set").set_defaults(fn=cmd_validate)
    sub.add_parser("models", help="list Gemini models for your key").set_defaults(fn=cmd_models)
    t = sub.add_parser("try", help="run one task once and watch the agent")
    t.add_argument("task")
    # Default to the free mock so a bare `try` never spends API quota.
    t.add_argument("--provider", default="mock", choices=["mock", "ollama", "gemini", "claude"])
    t.add_argument("--model", help=f"mock: {', '.join(MOCK_MODELS)}; gemini default {DEFAULT_MODELS['gemini']}")
    t.add_argument("--prompt", default="engineered", choices=["minimal", "engineered"])
    t.add_argument("--repo-map", action="store_true", help="context layer on")
    t.add_argument("--verifier", action="store_true", help="verifier layer on")
    t.add_argument("--protect-tests", action="store_true", help="permission gate refuses test edits")
    t.add_argument("--verify-on-stop", action="store_true", help="harness checks the work when the model stops")
    t.add_argument("--max-steps", type=int, default=15)
    t.set_defaults(fn=cmd_try)
    r = sub.add_parser("run", help="run an experiment grid from a .toml file")
    r.add_argument("experiment")
    r.add_argument("--dry-run", action="store_true")
    r.set_defaults(fn=cmd_run)
    rp = sub.add_parser("report", help="summarise an experiment's latest batch")
    rp.add_argument("name")
    rp.add_argument("--batch", help="a specific batch id")
    rp.add_argument("--all", action="store_true", help="every batch together")
    rp.set_defaults(fn=cmd_report)
    sh = sub.add_parser("show", help="print one run's trace, issues and save states")
    sh.add_argument("run_id")
    sh.set_defaults(fn=cmd_show)
    sv = sub.add_parser("serve", help="start the web app (API + page)")
    sv.add_argument("--host", default="127.0.0.1")  # local only: the page can start runs on this machine
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(fn=cmd_serve)
    w = sub.add_parser("worker", help=argparse.SUPPRESS)
    w.add_argument("db")
    w.add_argument("spec")
    w.add_argument("--resume", action="store_true")
    w.set_defaults(fn=cmd_worker)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError, tomllib.TOMLDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    except Exception as e:  # last resort: never show a raw traceback in the demo
        print(f"Unexpected error ({type(e).__name__}): {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
