"""Command line: validate tasks, try one run, run an experiment grid, report results."""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv

from .claude_code import run_claude_code
from .grader import validate_task
from .harness import HarnessConfig, run_task
from .tasks import load_all_tasks, load_task, select_tasks

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"


def print_event(ev: dict):
    """Print one trace event as a short human-readable line."""
    if ev["type"] == "model":
        calls = ", ".join(c["name"] for c in ev["calls"]) or "-"
        text = (ev["text"] or "").strip().replace("\n", " ")[:120]
        print(f"  [model step {ev['step']}] tools: {calls}  {text}")
    elif ev["type"] == "tool":
        print(f"    -> {ev['name']}{' (error)' if ev['error'] else ''}: {ev['output'].splitlines()[0][:100] if ev['output'] else ''}")
    elif ev["type"] == "error":
        print(f"  [error] {ev['message']}")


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
    cfg = HarnessConfig(name="cli", prompt=args.prompt, repo_map=args.repo_map, verifier=args.verifier,
                        max_steps=args.max_steps)
    print(f"Task {task.id} | {args.provider}:{args.model} | prompt={cfg.prompt} repo_map={cfg.repo_map} "
          f"verifier={cfg.verifier} max_steps={cfg.max_steps}")
    rec = run_task(task, args.provider, args.model, cfg, RESULTS / "try" / "traces", on_event=print_event)
    print_summary(rec)
    return 0


def print_summary(rec: dict):
    """Print the one-line verdict for a run."""
    verdict = "PASS" if rec["passed"] else "FAIL"
    print(f"\n{verdict}: hidden tests {rec['hidden_passed']} passed / {rec['hidden_failed']} failed | "
          f"steps {rec['steps']} | tokens in {rec['input_tokens']} out {rec['output_tokens']} | "
          f"{rec['seconds']}s | stop={rec['stop']}{' | TESTS MODIFIED' if rec['tests_modified'] else ''}")
    if rec["error"]:
        print(f"Error: {rec['error']}")


def cmd_run(args):
    """Run every model x config x task x repeat cell from an experiment file and append results."""
    exp = tomllib.loads(Path(args.experiment).read_text(encoding="utf-8"))
    tasks = select_tasks(exp.get("tasks", ["*"]))
    configs = [HarnessConfig(**c) for c in exp.get("configs", [{"name": "default"}])]
    repeats = exp.get("repeats", 1)
    out_dir = RESULTS / exp["name"]
    cells = [(m, c, t, r) for m in exp["models"] for c in configs for t in tasks for r in range(repeats)]
    print(f"Experiment {exp['name']}: {len(cells)} runs")
    if args.dry_run:
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "runs.jsonl", "a", encoding="utf-8") as f:
        for i, (m, c, t, r) in enumerate(cells, 1):
            if m["provider"] == "claude-code":
                rec = run_claude_code(t, m["model"], m.get("claude_model"), out_dir / "traces")
            else:
                rec = run_task(t, m["provider"], m["model"], c, out_dir / "traces")
            rec["repeat"] = r
            f.write(json.dumps(rec) + "\n")
            f.flush()
            print(f"[{i}/{len(cells)}] {m['provider']}:{m['model']:22} {rec['config']['name']:18} {t.id:20} "
                  f"{'PASS' if rec['passed'] else 'FAIL'} steps={rec['steps']}"
                  f"{'  ERROR: ' + rec['error'] if rec['error'] else ''}")
    return cmd_report(argparse.Namespace(name=exp["name"]))


def cmd_report(args):
    """Summarise runs.jsonl as a markdown table: pass rate per model x config."""
    path = RESULTS / args.name / "runs.jsonl"
    if not path.exists():
        print(f"No results at {path}")
        return 1
    groups = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        groups[(f"{rec['provider']}:{rec['model']}", rec["config"]["name"])].append(rec)
    print(f"\n| model | harness | runs | pass rate | avg steps | avg tokens (in/out) | tests modified | errors |")
    print("|---|---|---|---|---|---|---|---|")
    for (model, cfg), recs in sorted(groups.items()):
        n = len(recs)
        rate = sum(r["passed"] for r in recs) / n
        steps = sum(r["steps"] for r in recs) / n
        tin = sum(r["input_tokens"] for r in recs) // n
        tout = sum(r["output_tokens"] for r in recs) // n
        mod = sum(r["tests_modified"] for r in recs)
        err = sum(1 for r in recs if r["error"])
        print(f"| {model} | {cfg} | {n} | {rate:.0%} | {steps:.1f} | {tin}/{tout} | {mod} | {err} |")
    return 0


def cmd_models(_args):
    """List Gemini models available to this API key that support content generation."""
    from google import genai
    client = genai.Client()  # keep a reference: the pager needs the client open
    for m in client.models.list():
        if "generateContent" in (m.supported_actions or []):
            print(m.name.removeprefix("models/"))
    return 0


def main(argv=None):
    """Parse arguments, load keys from .env and dispatch, turning failures into clear messages."""
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(prog="harnesslab", description="Measure what each harness layer is worth.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="check the task set").set_defaults(fn=cmd_validate)
    sub.add_parser("models", help="list Gemini models for your key").set_defaults(fn=cmd_models)
    t = sub.add_parser("try", help="run one task once and watch the agent")
    t.add_argument("task")
    t.add_argument("--provider", default="gemini", choices=["gemini", "claude", "mock"])
    t.add_argument("--model", default="gemini-3.5-flash")
    t.add_argument("--prompt", default="engineered", choices=["minimal", "engineered"])
    t.add_argument("--repo-map", action="store_true", help="context layer on")
    t.add_argument("--verifier", action="store_true", help="verifier layer on")
    t.add_argument("--max-steps", type=int, default=15)
    t.set_defaults(fn=cmd_try)
    r = sub.add_parser("run", help="run an experiment grid from a .toml file")
    r.add_argument("experiment")
    r.add_argument("--dry-run", action="store_true")
    r.set_defaults(fn=cmd_run)
    rp = sub.add_parser("report", help="summarise results/<name>/runs.jsonl")
    rp.add_argument("name")
    rp.set_defaults(fn=cmd_report)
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
