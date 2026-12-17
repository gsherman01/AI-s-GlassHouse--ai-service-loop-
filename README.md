# AI's GlassHouse: the AI service loop

*Capstone, AI Application Development, DigiPen Singapore, Fall 2026.* The code package inside is `harnesslab`.

A small coding agent you can take apart layer by layer, plus a grader that measures what each layer is
worth. For developers and AI engineers who want evidence, not opinions, about whether the model or the
harness around it is doing the work.

## Problem statement

AI coding tools are sold as "the model", but their results depend heavily on the harness around it:
the system prompt, what context it sees, which tools it gets and whether it can check its own work.
Published results disagree on how much each part matters. HarnessLab lets you switch each layer on and off,
run the same coding tasks, and score every attempt with hidden tests the agent never sees.

## Technology stack

- Python 3.12, `google-genai` (Google Gemini API, free tier), `python-dotenv`, `pytest`
- Optional: `anthropic` (Claude API, needs billing) and Claude Code (Track B comparison)

## Setup

1. Clone the repository and open a terminal in it.
2. Create a virtual environment and install dependencies:
   ```powershell
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` and put your Gemini key in it (free at https://aistudio.google.com/apikey).
4. Check the setup without spending anything:
   ```powershell
   python -m harnesslab validate
   python -m harnesslab models
   ```
5. Run the agent on a task:
   ```powershell
   python -m harnesslab try t02_fix_lru --verifier                     # free mock agent (default)
   python -m harnesslab try t02_fix_lru --provider gemini --verifier   # live model, uses your key
   ```

6. Or use the web app: start the server, then open http://127.0.0.1:8000
   ```powershell
   python -m harnesslab serve
   ```
   Pick a task, model and layer switches, tick "Start paused", and press Step to walk through the loop.

## Usage examples

**Input 1: bare harness.** Same model and task, every layer off.
```
python -m harnesslab try t01_parse_duration --provider gemini --prompt minimal
```
The agent writes a parser from the task text, gets no feedback, and is graded on hidden edge cases
(wrong unit order, decimals, repeated units). Output ends with a verdict line of the form
`PASS|FAIL: hidden tests N passed / M failed | steps ... | tokens ...`.
*(TODO: paste real output from your first live run here.)*

**Input 2: full harness.** Engineered prompt, repo map and verifier switched on.
```
python -m harnesslab try t01_parse_duration --provider gemini --repo-map --verifier
```
The trace shows the agent running the visible tests, fixing failures and checking edge cases before it stops.

**Experiment grid:** run many attempts and get a table.
```
python -m harnesslab run experiments/e2_layers.toml
```

| model | harness | runs | pass rate | avg steps | ... |
|---|---|---|---|---|---|
| (filled in from your own runs) | | | | | |

`experiments/e0_smoke.toml` runs a scripted mock model with no API calls, to check the rig itself.

## How it works

`user input → harness (prompt + context + tools + verifier + step budget) → Gemini API → tool calls on a
temporary copy of the task → hidden-test grader → verdict and trace`

| Layer | Switch |
|---|---|
| Prompt | `--prompt minimal / engineered` (system prompts in `harnesslab/prompts.py`) |
| Context | `--repo-map` (show all files up front) |
| Verifier | `--verifier` (agent may run the visible tests) |
| Harness | `--max-steps` |
| Evaluation | hidden tests in `tasks/*/hidden`, never shown to the agent |

Track B (`experiments/e4_claude_code.toml`) runs Claude Code on the same tasks, with and without the
package in `claude_package/`, graded by the same hidden tests.

## Known limitations

- Only three tasks so far, so results are indicative, not general.
- The Gemini free tier is rate-limited; large grids may need to run in pieces.
- Agent-written code runs on your machine inside a temporary folder, not a container.

## Future improvements

- Grow the task set to 10–15 tasks, including multi-file bug fixes.
- Statistical summary (confidence intervals, variance split between model and harness).
- Run agents inside a container for isolation.
