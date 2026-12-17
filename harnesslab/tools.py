"""Actions layer: the tools the agent may call, confined to its workspace folder."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .grader import run_pytest

MAX_READ_CHARS = 20_000
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git"}


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict


def _obj(props: dict, required: list[str]) -> dict:
    """Build a strict JSON Schema object for tool inputs."""
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


FILE_TOOLS = [
    ToolSpec("list_files", "List all files in the workspace.", _obj({}, [])),
    ToolSpec("read_file", "Read a text file from the workspace.",
             _obj({"path": {"type": "string", "description": "Path relative to the workspace."}}, ["path"])),
    ToolSpec("write_file", "Create or overwrite a text file in the workspace with the full new content.",
             _obj({"path": {"type": "string", "description": "Path relative to the workspace."},
                   "content": {"type": "string", "description": "Complete file content."}}, ["path", "content"])),
]
VERIFIER_TOOL = ToolSpec("run_tests", "Run the workspace's visible test suite with pytest and return the output.",
                         _obj({}, []))


class Workspace:
    """Executes tool calls against one workspace folder and refuses paths outside it."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def _resolve(self, rel: str) -> Path:
        """Turn a relative path into an absolute one, refusing anything outside the workspace."""
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise PermissionError(f"path escapes workspace: {rel}")
        if ".git" in p.relative_to(self.root).parts:
            raise PermissionError(f"the save-state history (.git) is off limits: {rel}")
        return p

    def execute(self, name: str, args: dict) -> tuple[str, bool]:
        """Run one tool call and return (output, is_error)."""
        try:
            if name == "list_files":
                files = [str(p.relative_to(self.root)).replace("\\", "/") for p in sorted(self.root.rglob("*"))
                         if p.is_file() and not SKIP_DIRS & set(p.parts)]
                return "\n".join(files) or "(empty)", False
            if name == "read_file":
                text = self._resolve(args["path"]).read_text(encoding="utf-8")
                return text[:MAX_READ_CHARS], False
            if name == "write_file":
                p = self._resolve(args["path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(args["content"], encoding="utf-8")
                return f"wrote {len(args['content'])} chars to {args['path']}", False
            if name == "run_tests":
                r = run_pytest(self.root)
                return f"{'PASSED' if r.passed else 'FAILED'}\n{r.output[-4000:]}", False
            return f"unknown tool: {name}", True
        except (KeyError, OSError, PermissionError, UnicodeDecodeError) as e:
            return f"{type(e).__name__}: {e}", True

    # ---------------------------------------------------------------- save states (S8)
    # The workspace is its own small git repo: one commit per step gives a snapshot of the files that can
    # be diffed or restored. The agent can't see or touch .git (list_files skips it, _resolve refuses it).
    def git_init(self) -> bool:
        """Start the save-state history. Returns False if git is not available."""
        try:
            self._git("init", "-q")
            self._git("config", "core.autocrlf", "false")  # store files byte for byte
            (self.root / ".git" / "info" / "exclude").write_text("__pycache__/\n.pytest_cache/\n")
            return True
        except (OSError, subprocess.CalledProcessError):
            return False

    def git_commit(self, message: str) -> str | None:
        """Commit the current files and return the short commit id (None if git is unavailable)."""
        try:
            self._git("add", "-A")
            self._git("-c", "user.name=harnesslab", "-c", "user.email=harnesslab@localhost",
                      "commit", "-q", "--allow-empty", "--no-verify", "-m", message)
            return self._git("rev-parse", "--short", "HEAD").strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout

    def repo_map(self) -> str:
        """Return every file's path and content, used by the context layer when switched on."""
        parts = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and not SKIP_DIRS & set(p.parts):
                rel = str(p.relative_to(self.root)).replace("\\", "/")
                parts.append(f"--- {rel} ---\n{p.read_text(encoding='utf-8', errors='replace')}")
        return "\n".join(parts)
