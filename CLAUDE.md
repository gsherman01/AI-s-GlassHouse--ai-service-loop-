# CLAUDE.md: start here if you are an AI agent working on this repository

**What this is.** AI's GlassHouse (Python package `harnesslab`) is a research instrument, not a product. It runs a small coding agent on fixed tasks. Every layer around the model can be switched on and off, and each attempt is graded with hidden tests.

**The research question:** what does it take to turn an LLM into a service you can rely on, and how much of the result is still the model?

Read in this order:
1. [README.md](README.md): what it does, how to run it, and the findings so far.
2. [ARCHITECTURE.md](ARCHITECTURE.md): the systems S1–S12, features F01–F17, decisions D1–D12, and their build status.
3. This file: where things are, and the rules that keep the measurements valid.

> `claude_package/CLAUDE.md` is **not** for you. It's the test material for Track B: the rules Claude Code gets when it works *on a task*. Leave it alone unless you are changing the experiment itself.

## Code map

| Path | Layer / system | What it does |
|---|---|---|
| `harnesslab/__main__.py` | CLI | `validate`, `models`, `try`, `run`, `report`, `show`, `serve` (plus hidden `worker`). Turns errors into one clean line |
| `harnesslab/harness.py` | Harness, S3 / S8 | `HarnessConfig` (the switches). `RunEngine`: one `step()` per model call, gate → tools → budget, `verify_on_stop` nudge, context-window check, snapshot after every step, `resume()`. `run_task()` wraps it |
| `harnesslab/providers.py` | Model, S4 | One `Session` interface: `GeminiSession`, `ClaudeSession`, `OpenAICompatSession` (Ollama), `MockSession` (`reference`, `noop`, `tamper`, `quitter`). `with_retry` handles transient errors |
| `harnesslab/prompts.py` | Prompt | `MINIMAL_SYSTEM_PROMPT`, `ENGINEERED_SYSTEM_PROMPT`, and the `PROMPTS` dict |
| `harnesslab/tools.py` | Actions, S5 | `Workspace` (confined to a temp folder, refuses `../` and `.git`), `FILE_TOOLS`, `VERIFIER_TOOL` (`run_tests`), `repo_map()` |
| `harnesslab/gate.py` | Permission gate, S5 | `check()`: with `protect_tests` on, refuses writes to `tests/` and to test config files (`conftest.py`, `pytest.ini`, ...) |
| `harnesslab/grader.py` | Evaluation, S9 | `run_pytest()` runs with credentials stripped from the environment. `grade()` builds a clean starter, copies in **only** `solution_files`, and runs the hidden tests. `validate_task()` |
| `harnesslab/tasks.py` | Benchmark | Loads `tasks/*/task.toml`, makes the temp workspace, snapshots files for the tamper check |
| `harnesslab/store.py` | Storage, S10 | SQLite at `results/glasshouse.db`: runs, events, snapshots, issues, batches |
| `harnesslab/worker.py` | S2 | One OS process per run, steered through a control word in the DB (`run` / `pause` / `step`), with a heartbeat |
| `harnesslab/api.py` | API, S2 | FastAPI routes under `/api/...` and SSE events. It holds no run state of its own; everything is in SQLite |
| `harnesslab/web/` | UI, S1 | Plain HTML/JS/CSS with no logic: the layer map (`STAGES` in `app.js`), trace, issues and save-state viewer |
| `harnesslab/claude_code.py` | Track B, S12 | Runs `claude -p` headless in a task workspace, `bare` or with `claude_package/` copied in, graded by `grade()` |
| `tasks/tNN_*/` | Benchmark | `task.toml` (title, prompt, `solution_files`), `starter/` (with visible `tests/`), `hidden/`, `reference/` |
| `experiments/*.toml` | Experiments | Grids of models × configs × tasks × repeats: E0 smoke (mock), E1 models, E2 layers, E4 Claude Code |
| `tests/` | Rig tests | `test_rig.py` (engine, gate, nudge, resume), `test_api.py` (server and worker), `test_ollama.py` (adapter against a fake server) |
| `runtime_sim/` | Teaching aid | A C++17 simulation of the same pipeline. Not used by the Python code |

## Commands (PowerShell, from the repo root)

```powershell
venv\Scripts\python -m pytest tests -q                                  # rig tests; slow on Windows (minutes), no network
venv\Scripts\python -m harnesslab validate                               # every reference passes, every starter fails
venv\Scripts\python -m harnesslab try t02_fix_lru --model tamper --protect-tests   # free mock run
venv\Scripts\python -m harnesslab show <run_id>                          # trace, issues, save states
venv\Scripts\python -m harnesslab serve                                  # web app on http://127.0.0.1:8000
```

`try` defaults to `--provider mock`, so it costs nothing. **Ask the user before any `--provider gemini` / `claude` run or any `run experiments/e1_*.toml` / `e2_*.toml` grid:** they spend API quota and take minutes to hours. Ollama runs are free, but they are slow and need Ollama running.

## Rules that keep the measurements valid

Breaking one of these silently invalidates results. Don't, unless the user explicitly changes the experiment.

1. **The agent never sees hidden tests.** Nothing in `tasks/*/hidden` may reach the workspace, a prompt or a tool result.
2. **The grader copies in only `solution_files`.** That's why tampering can't earn a pass. Keep it that way.
3. **No model fallback, anywhere.** No server-side `fallbacks` and no silent retry on another model. "Model held fixed" is the point of E2.
4. **One switch = one `HarnessConfig` field.** Configs and experiment TOMLs build `HarnessConfig(**c)` directly. Run records store the config, a `prompt_hash` and a `code_version`, so results stay traceable.
5. **Don't edit a prompt quietly.** Prompts are named constants in `prompts.py`. Changing one changes `prompt_hash`, so say so in the commit message.
6. **Mock models are part of the test suite.** `reference` must pass, `noop` must fail, `tamper` must be flagged, and `quitter` must pass only when nudged. Add a test if you change one.
7. **Resumable providers need plain-data session state** (`export_state` / `load_state`). `api.py` `RESUMABLE` lists them; today that's mock and Ollama.

## How to add things

- **A switch** (a new layer to measure):
  1. Add a field to `HarnessConfig`.
  2. Implement it in `RunEngine`.
  3. Add the CLI flag in `__main__.py` (`try`).
  4. If it's a visible stage, add it to `STAGES` in `web/app.js`. The web form gets switches from `/api/switches` automatically.
  5. Add a row to the layer table in README.md, and a mock-based test in `tests/test_rig.py`.
- **A task:**
  1. Create `tasks/tNN_name/` with `task.toml`, `starter/` (code plus visible `tests/`), `hidden/` and `reference/`.
  2. Run `validate`: the reference must pass and the starter must fail.
- **A provider:**
  1. Write a Session class in `providers.py` with `step(results) -> Turn` and `add_user()`. Add `export_state` / `load_state` if it should be resumable.
  2. Register it in `SESSIONS` (used by `open_session`).
  3. Map its errors to `ProviderError` (fatal) or `TransientError` (retried).

## Capstone requirements the code must keep meeting

- System prompts stay named constants at the top of `prompts.py`.
- Every function has a one-sentence docstring.
- Errors print a clear message, never a traceback, in the CLI and the API.
- `requirements.txt` and `.env.example` stay current. The README keeps its 7 sections: description, problem, stack, setup, ≥2 usage examples, limitations, future improvements.

## Housekeeping

- **Never read, print or commit `.env`.**
- **Ignored on purpose** (`.gitignore`): `docs/` (the author's private plans and notes), `_course/` (course material, not for publishing) and `results/` (run output).
- **Windows paths.** The project lives under a path with an apostrophe and spaces, so always quote paths.
- **Git workflow.** One feature branch per change (`feature/...`), merged into `main` when the tests pass. Don't push or merge without the user's yes.
- **Writing style.** Docs and comments explain the *why* for a learner, in plain, short sentences.
