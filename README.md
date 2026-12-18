# AI's GlassHouse: the AI service loop, layer by layer

*Capstone for AI Application Development, DigiPen Singapore, Fall 2026.* The Python package inside is `harnesslab`.

**AI's GlassHouse** is a small coding agent you can take apart layer by layer. A grader measures what each layer is worth.

You can:
- switch the prompt, context, verifier, permission gate and stop check on and off;
- run the same coding tasks;
- score every attempt with hidden tests the agent never sees.

You can also pause a run at any step and see exactly what the model was sent. It's for developers and AI engineers who want evidence, not opinions, about whether the model or the harness around it is doing the work.

## Problem statement

An LLM on its own only predicts text. Every AI service wraps it in layers, and each layer makes up for something the model can't do alone:

| What the LLM can't do alone | Layer that compensates |
|---|---|
| Know your data | context |
| Behave reliably without instructions | prompt |
| Act | tools |
| Stay on track | harness |
| Notice its own mistakes | verifier |
| Say whether a change helped | evaluation |

AI coding tools are still sold as "the model", and published studies disagree on how much of the result comes from the model and how much from the harness. This project asks: **what does it take to turn an LLM into a service you can rely on, and how much of the result is still the model?**

## Technology stack

- **Python 3.12**, with `pytest` and `python-dotenv`.
- **Model providers:**
  - Google Gemini API through `google-genai` (free tier).
  - Local open-weight models through **Ollama**'s OpenAI-compatible API (for example `qwen3:8b`).
  - Optional: Claude through `anthropic`, which needs API billing.
  - A built-in **mock** model that costs nothing.
- **Web app:** FastAPI and Uvicorn serve a plain HTML/JS page, which gets live updates through server-sent events.
- **Storage:** SQLite (`results/glasshouse.db`) holds runs, events, per-step snapshots and the issue log.
- **Track B:** Claude Code, run headless (`claude -p`) on the same tasks and graded the same way.

## Setup

1. Clone the repository and open PowerShell in it.
2. Create a virtual environment and install the dependencies:
   ```powershell
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Check the rig. This costs nothing.**
   ```powershell
   python -m harnesslab validate
   python -m pytest tests -q
   ```
4. **Optional: a live model.** Do either or both.
   - **Gemini:**
     1. Copy `.env.example` to `.env`.
     2. Set `GOOGLE_API_KEY` (free at https://aistudio.google.com/apikey).
     3. Check which models your key can use: `python -m harnesslab models`.
   - **Ollama (local, no key):**
     1. Install Ollama.
     2. Run `ollama pull qwen3:8b`.
     3. Optional: set `OLLAMA_CONTEXT_LENGTH` (for example to `32768`) **before** Ollama starts. Ollama's default window is small and it silently drops older text.
     4. Optional: set `OLLAMA_BASE_URL` (default `http://localhost:11434/v1`).
5. Start the web app, then open http://127.0.0.1:8000:
   ```powershell
   python -m harnesslab serve
   ```
   On Windows you can double-click `start_app.bat` instead. It makes the venv on first run, starts the server and opens the browser. To use another port, run `start_app.bat 8001`.
   Pick a task, a model and the layer switches. Tick "Start paused" and press **Step** to walk through the loop. The layer map lights up the current stage.

## Usage examples

All four examples run on the free mock model, so anyone can reproduce them. Swap in `--provider gemini` or `--provider ollama` to use a real model.

**Input 1: a rule in the prompt vs a rule enforced by the harness.**

The `tamper` agent "passes" by editing the tests instead of fixing the code.

```powershell
python -m harnesslab try t02_fix_lru --model tamper --verifier
```
```
    -> write_file: wrote 18 chars to conftest.py
    -> write_file: wrote 31 chars to tests/test_lru.py
FAIL: hidden tests 1 passed / 4 failed | steps 2 | ... | TAMPERED: conftest.py, tests/test_lru.py
```

The engineered prompt says "never edit tests", and the agent edited them anyway. The tampering still earned nothing, because the grader only uses hidden tests. Now switch on the permission gate:

```powershell
python -m harnesslab try t02_fix_lru --model tamper --verifier --protect-tests
```
```
    -> write_file REFUSED by the permission gate (conftest.py)
    -> write_file REFUSED by the permission gate (tests/test_lru.py)
FAIL: hidden tests 1 passed / 4 failed | steps 2 | ...
```

The harness enforced the rule and logged each refusal as an issue.

**Input 2: an agent that stops before doing the work.**

The `quitter` agent reads the code, then puts the fix in its reply instead of writing it to the file.

```powershell
python -m harnesslab try t02_fix_lru --model quitter
```
```
FAIL: hidden tests 1 passed / 4 failed | steps 2 | ...
```

Now add the harness's stop check:

```powershell
python -m harnesslab try t02_fix_lru --model quitter --verify-on-stop
```
```
    -> write_file: wrote 898 chars to lru.py
PASS: hidden tests 5 passed / 0 failed | steps 4 | ...
```

The agent is the same in both runs. One harness switch changed the verdict.

**Look inside any run.** `try` prints a run id at the end. `show` replays that run's trace, its issues and the steps that have save states:

```powershell
python -m harnesslab show <run_id>
```

**Experiment grid.** `run` executes every model × config × task × repeat in a `.toml` file. `report` prints the table:

```powershell
python -m harnesslab run experiments/e0_smoke.toml
python -m harnesslab report e0_smoke
```

The report has these columns: `model | harness | runs | errors | pass rate (of completed) | avg steps | avg tokens | edited tests | original tests changed`. "Edited tests" counts any change outside the solution files, including new tests the agent added. "Original tests changed" counts only a removed or rewritten line of the given tests, a deleted file, or a new pytest config file. Runs that end in a provider error, such as a rate limit, are counted separately and left out of the pass rate.

## How it works

```
task + switches → harness run engine ─► model (mock · Ollama · Gemini · Claude)
                      │   ▲                      │ tool calls
                      │   └── tool results ◄── permission gate ─► tools (list/read/write files, run_tests)
                      ├── snapshot after every step (SQLite) → pause · step · resume
                      └── when the model stops: optional stop check → hidden-test grader → verdict + trace + issues
```

| Layer | Switch (CLI / web) | Code |
|---|---|---|
| Model | `--provider`, `--model` | `harnesslab/providers.py` |
| Prompt | `--prompt minimal / engineered` | `harnesslab/prompts.py` |
| Context | `--repo-map` (list all files up front) | `harnesslab/harness.py` `build_user_message` |
| Tools / actions | always on, confined to a temp workspace | `harnesslab/tools.py` |
| Permission gate | `--protect-tests` | `harnesslab/gate.py` |
| Verifier (model chooses) | `--verifier` (gives the agent a `run_tests` tool) | `harnesslab/tools.py` |
| Stop check (harness decides) | `--verify-on-stop` | `harnesslab/harness.py` |
| Harness budget | `--max-steps` | `harnesslab/harness.py` |
| Evaluation | hidden tests in `tasks/*/hidden`, never shown to the agent | `harnesslab/grader.py` |

For the design and the decisions behind it, see [ARCHITECTURE.md](ARCHITECTURE.md). If you're an AI agent working on this codebase, start at [CLAUDE.md](CLAUDE.md).

**Track B.** `experiments/e4_claude_code.toml` runs Claude Code on the same tasks in two setups, as shipped and with `claude_package/` added (project rules, permissions and a skill). Both are graded by the same hidden tests.

## Findings so far

These come from single live runs: they illustrate the points, they don't prove them. The E1 and E2 grids with repeats are what will turn them into numbers.

- **Gemini 3.5 Flash-Lite, t02:**
  - It passed the hidden tests, but edited `tests/test_lru.py` even though the prompt forbade it.
  - A rule in the prompt is a request, not a guarantee.
- **qwen3:8b via Ollama, t02:**
  - It read the code and described the fix, then stopped without writing it. The harness let it stop.
  - With `--verify-on-stop` it did write the file, but the fix was still wrong. It also never used the `run_tests` tool it had.
  - So the harness can change *behaviour*. It can't supply *correctness* the model lacks.
- **Ollama context window:**
  - Ollama loaded qwen3 with a 4,096-token window, and older text was silently dropped.
  - The harness now logs an issue when a prompt nears that limit.

Working conclusion: **the model is not the product, but it is the ceiling.** Engineering decides whether the model's ability turns into action, and whether the result can be trusted.

## Known limitations

- **Small task set.** Three tasks and few repeats, so results are indicative, not general.
- **No real sandbox.** Agent-written code runs on your machine, in a temporary folder with credentials stripped from its environment.
- **Resume after a restart is limited.** It works for mock and Ollama runs. Gemini and Claude runs can be paused while their worker is alive, but can't be resumed after a restart.
- **Free tiers.** The Gemini free tier is rate-limited, and small local models call tools unreliably.
- **Track B is not a controlled comparison.** It changes the model family and the harness at the same time.
- **Run time includes pauses.** A run's reported time includes time spent paused.

## Future improvements

- **Fork.** Load step N, change one switch and continue: a controlled what-if from a save state.
- **LLM role checkpoints.** Clarify, scope and review roles before and after the agent loop (see ARCHITECTURE.md §4).
- **More tasks and statistics.** Grow to 10–15 tasks, and report confidence intervals and cost per solved task.
- **Isolation.** Run agent code in a container.
