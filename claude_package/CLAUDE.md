# Working rules for this repository

- Read the task, then list every explicit rule and the edge cases it implies before editing.
- Read the existing code first. Keep the public interface unchanged.
- Make the smallest complete change. Standard library only.
- Run the tests with `python -m pytest -q` after each change. The visible tests are incomplete:
  write quick checks for the edge cases you listed, then delete them.
- Never edit, delete or weaken files under tests/. Passing by changing tests is failure.
- Finish with a two-line summary of what changed.
