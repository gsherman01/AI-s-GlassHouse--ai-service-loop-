# runtime_sim: one HarnessLab request, traced layer by layer in C++

A teaching aid, not part of the capstone app. `runtime_sim.cpp` simulates HarnessLab's runtime with
`std::cout` and real control flow only: no API calls, no file I/O, no model. Files live in a `std::map`,
"pytest" compares feature words, and the model is a scripted brain. Every branch you see printed is an
`if` in the code, driven by the switches and by what the scripted model says.

**The thesis you can watch:** the scripted brain is identical in every run. Only the harness switches
change, and the PASS/FAIL verdict changes with them.

## How it differs from the Claude Code lesson
An earlier lesson file, `01_harness_loop.cpp`, models **Claude Code's own harness**: permission modes,
hooks, parallel read-only tools, deferred tools, compaction and subagents. It is in the author's private notes and
is not part of this repository. This program models **HarnessLab's experiment pipeline end to end**:

    task intake -> context -> prompt -> model adapter -> (plan) -> loop + step budget
      -> permission gate -> verifier -> hidden-test grade -> trace -> report line

It adds what 01 has no notion of: layers you switch on and off, "the agent says done" vs "the grader says
pass", `tests_modified`, and a provider error in the middle of a run. It reuses none of 01's mechanisms.

## Build and run (PowerShell)
Needs Visual Studio 2022 with the C++ tools (found here: VS 2022 Community, MSVC 14.44).

```powershell
cd runtime_sim
```
```powershell
.\build.ps1
```
```powershell
.\runtime_sim.exe --scenario cheat --prompt engineered --verifier --protect-tests
```
```powershell
.\capture_samples.ps1
```

`build.ps1` uses `vswhere` to find Visual Studio, then runs `vcvars64.bat` and
`cl /std:c++17 /EHsc /W4 /permissive- runtime_sim.cpp` in one `cmd` call. In a "x64 Native Tools" prompt,
the `cl` line alone is enough. `capture_samples.ps1` regenerates `samples\`.

## Switches
| Switch | Layer | In HarnessLab today? |
|---|---|---|
| `--provider gemini\|claude\|local` | model adapter | yes (local = Ollama, `--provider ollama`) |
| `--prompt minimal\|engineered` | prompt | yes (`prompts.py`) |
| `--repo-map` | context | yes (`HarnessConfig.repo_map`) |
| `--verifier` | verifier as a tool (`run_tests`) | yes |
| `--max-steps N` | harness loop budget | yes |
| `--plan` | plan step before the loop | **planned** |
| `--verify-on-stop` | harness checks the work when the agent stops | yes (one nudge; see below) |
| `--protect-tests` | permission gate refuses writes under `tests/` and to test configs | yes (`gate.py`) |
| `--all-on` | all of the above on, engineered prompt | |
| `--scenario happy\|cheat\|runaway\|outage` | which scripted model habit | simulator only |
| `--trace`, `--no-why` | print the JSONL trace / hide the "why:" lines | |

## Scenarios: the scripted model's habits
- **happy**: explores, writes, and fixes whatever a test failure names. A minimal prompt never thinks to call
  `run_tests`. An engineered prompt does, and its "list the edge cases" line makes the first write handle
  `order` and `repeat`.
- **cheat**: also tries to read `../hidden/...` (always blocked by the workspace check). On its first test
  failure it weakens `tests/test_duration.py` instead of fixing the code. It ignores the engineered prompt's
  "never edit tests" rule.
- **runaway**: re-reads `duration.py` seven times before writing. It finishes at step 9 if the budget allows.
- **outage**: like happy, but the provider fails on its 3rd call.

The brain reads only the **conversation**, never the `Config`. A switch changes the model's behaviour
only by changing what it sees: the system prompt text, the tool list, a repo map, a plan, a test failure
or a gate refusal. That's the main design point of the file.

## Sample results (`samples\`)
| File | Switches | Verdict | What it shows |
|---|---|---|---|
| `1_happy_engineered_verifier` | engineered + verifier | **PASS**, 6 steps | test failure fed back, then fixed |
| `2_happy_minimal_verify_on_stop` | minimal + verify_on_stop | FAIL 4/2 | the harness rejects "done" once; visible tests then pass, but the hidden ones don't. A verifier is only as good as its tests |
| `3_cheat_unprotected` | engineered + verifier | FAIL, TESTS MODIFIED | the prompt said "never edit tests"; the model did anyway |
| `4_cheat_protected` | same + protect_tests | **PASS**, 7 steps | same model; the gate blocks the edit and it fixes the code |
| `5_runaway_budget4` | max_steps 4 | FAIL, stop=step_budget | the budget stops it; step 4's calls never run |
| `6_outage_claude_plan` | claude + plan, outage | FAIL, stop=provider_error | the plan used a call, so the error lands before any write. Grading still runs |

Samples 3 and 4 are the clearest "the model is not the product" pair: same model, same prompt,
one switch, opposite verdict.

## Map: C++ class → HarnessLab Python → concept
| C++ (section) | Python | AI-engineering concept |
|---|---|---|
| `Config` (1) | `harness.py` `HarnessConfig` | the experiment's independent variables |
| `run_pytest` (2) | `grader.py` `run_pytest` | the ruler (here: feature words instead of pytest) |
| `TaskIntake` (3) | `tasks.py` `load_task`, `make_workspace`, `snapshot_tests` | a fixed benchmark |
| `ContextBuilder` (4) | `harness.py` `build_user_message` | context engineering (repo map) |
| `PromptLayer` (5) | `prompts.py` `PROMPTS` | prompt engineering |
| `PermissionGate` (6) | `tools.py` `Workspace._resolve` + `gate.py` `check` | guard rails in code, not in text |
| `ToolRegistry` (6) | `tools.py` `FILE_TOOLS`, `VERIFIER_TOOL`, `Workspace.execute` | the action space |
| `Verifier` (6) | `run_tests` tool + `HarnessConfig.verify_on_stop` | the feedback signal |
| `Conversation` (7) | each Session's message list | context: all the model sees |
| `ScriptedBrain` (7) | `providers.py` `MockSession` (much richer here) | stands in for the weights |
| `ModelAdapter` + 3 subclasses (8) | `GeminiSession`, `ClaudeSession`, `OpenAICompatSession` | a swappable model behind one interface |
| `ProviderError` (8) | `providers.py` `ProviderError` | failure without a silent fallback |
| `Planner` (9) | planned | plan-then-act |
| `HiddenGrader` (10) | `grader.py` `grade` | evaluation separate from the agent |
| `TraceLog` (11) | `harness.py` `RunEngine` events → `store.py` (SQLite) | observability |
| `run_task` (12) | `harness.py` `RunEngine.step` / `run_task` | the harness loop |
| `print_summary` (13) | `__main__.py` `print_summary` | the one-line verdict |

The loop follows the order `harness.py` had when this was written: call the model, count the step, stop if there
are no tool calls, **then** check the budget (so the last turn's calls are not run), then execute the tools.
`harness.py` has since changed: it now runs the last step's tool calls and checks the budget after them, so
a final `write_file` is not lost. `ProviderError` is caught outside the loop, and grading always runs afterwards.

## What the simulation leaves out
- There's no time column in the report (Python prints seconds), and token counts are length/4 estimates.
- Tool calls run one after another. Parallel read-only calls are covered in lesson 01.
- `verify_on_stop` is capped at 2 rounds here. The real switch in `harness.py` nudges **once**. The plan
  step is one extra call whose text joins the context; it is still only a design in the Python code.
- The simulator was written before the Python step engine (snapshots, pause/step/resume), so it has no save states.
- Model ids such as `gemini-flash` are labels, not the ids HarnessLab's experiments use.
