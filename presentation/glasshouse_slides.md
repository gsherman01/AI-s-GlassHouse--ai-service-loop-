# AI's GlassHouse

## The model is not the product

**Question:** what turns an LLM into an AI service, and how much of the result is still the model?

A small coding agent you can take apart layer by layer. Every layer has a switch. Every attempt is graded by hidden tests the agent never sees.

*Capstone, AI Application Development 2026 Fall, DigiPen Singapore. Package: `harnesslab`.*

---

# 1. The layers of an AI service

| What the LLM can't do alone | Layer that makes up for it | In this project |
|---|---|---|
| Know your data | Context | **Focus** |
| Behave reliably without instructions | Prompt | **Focus** |
| Stay on track | Harness | **Focus** |
| Act | Tools | Basic |
| Notice its own mistakes | Verifier | Basic |
| Say whether a change helped | Evaluation | Basic |
| *(it is the thing being wrapped)* | Model | Held fixed and swapped |

**Why these three:** you can change them without changing the model. If the result moves, that's engineering.

---

# 2. How it's built

```
 step(): MODEL ──► tool calls? ──no──► stop check (nudge once?) ──► hidden grader
           ▲            │ yes
           │            ▼
           │     PERMISSION GATE ──refused──► error to model + issue logged
           │            │ allowed
           │            ▼
           └──── TOOLS ──► results into the message list ──► snapshot
```

| Layer | What it does | Switch |
|---|---|---|
| **Prompt** | Minimal (1 line) vs engineered (6-step method, "never edit tests"). Hashed per run | `--prompt` |
| **Harness** | Gate refuses test edits · stop check nudges once · step budget · snapshot every step · one worker process per run | `--protect-tests` `--verify-on-stop` `--max-steps` |
| **Context** | The model knows only the message list. Repo map up front · warns at 90% of the window | `--repo-map` |

---

# 3. Results (live demo: `presentation\demo.bat`)

| Agent | Switch | Verdict |
|---|---|---|
| tamper (mock) | rule only in the prompt | FAIL, **tests edited** |
| tamper (mock) | `--protect-tests` | FAIL, **edits refused and logged** |
| quitter (mock) | none | FAIL, fix left in its reply |
| quitter (mock) | `--verify-on-stop` | **PASS 5/5** |
| Gemini 3.5 Flash-Lite | engineered prompt | PASS, but **edited the tests anyway** |
| qwen3:8b (Ollama) | no stop check | FAIL, described the fix, never wrote it |
| qwen3:8b (Ollama) | `--verify-on-stop` | FAIL, **wrote it, still wrong**, never ran tests |
| Ollama | default settings | **4,096-token window**, older text silently dropped |

*Mocks are scripted: they prove mechanisms. Live results are single runs: they illustrate, they don't prove.*

---

# 4. Conclusion

**The model is not the product, but it is the ceiling.**

- A rule in the prompt is a request. A rule in the harness is enforced.
- The harness can change *behaviour*. It can't supply *correctness* the model lacks.
- Context failures look like model failures. Measure them.

**Prompts ask, harnesses enforce, verifiers check, and evaluation keeps everyone honest.**

**Next:** E1 (models) and E2 (layers) grids with repeats, more tasks, fork from a save state, a container sandbox.
