"""Actions layer: the tools the agent may call, confined to its workspace folder."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .grader import run_pytest

MAX_READ_CHARS = 20_000
SKIP_DIRS = {"__pycache__", ".pytest_cache"}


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

    def repo_map(self) -> str:
        """Return every file's path and content, used by the context layer when switched on."""
        parts = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and not SKIP_DIRS & set(p.parts):
                rel = str(p.relative_to(self.root)).replace("\\", "/")
                parts.append(f"--- {rel} ---\n{p.read_text(encoding='utf-8', errors='replace')}")
        return "\n".join(parts)
