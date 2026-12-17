---
name: tdd-fix
description: Use when implementing or fixing a small module against a written spec and a partial test suite.
---

1. Turn each rule in the spec into a one-line check (input -> expected output or error).
2. Run the visible tests to see the starting state.
3. Implement or fix, then run the visible tests and your checks together.
4. Repeat until both pass. Remove your scratch checks before finishing.
