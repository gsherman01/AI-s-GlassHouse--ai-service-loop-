"""Model layer: one Session interface over Gemini, Claude and a scripted mock.

Each session keeps the provider's native message history, so the harness loop stays provider-neutral.
No automatic model fallback is used anywhere: a silent model swap would break "model held fixed".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .tools import ToolSpec


class ProviderError(RuntimeError):
    """An API call failed; message is safe to show the user."""


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Turn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: str = "end"  # tool_use | end | max_tokens | refusal | other
    input_tokens: int = 0
    output_tokens: int = 0


ToolResult = tuple[ToolCall, str, bool]  # call, output, is_error


# ---------------------------------------------------------------- Gemini (free tier, primary)
class GeminiSession:
    """Manual function-calling loop on the google-genai SDK (automatic calling switched off)."""

    def __init__(self, model: str, system: str, user: str, tools: list[ToolSpec], **_):
        from google import genai
        from google.genai import types
        self.types = types
        self.client = genai.Client()  # reads GOOGLE_API_KEY / GEMINI_API_KEY
        self.model = model
        decls = [types.FunctionDeclaration(name=t.name, description=t.description,
                                           parameters_json_schema=t.schema) for t in tools]
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self.contents = [types.Content(role="user", parts=[types.Part.from_text(text=user)])]

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Send tool results (if any), call the model once and return its turn."""
        from google.genai import errors
        t = self.types
        if results:
            parts = [t.Part(function_response=t.FunctionResponse(
                id=c.id or None, name=c.name, response={"error" if err else "output": out})) for c, out, err in results]
            self.contents.append(t.Content(role="user", parts=parts))
        try:
            resp = self.client.models.generate_content(model=self.model, contents=self.contents, config=self.config)
        except errors.APIError as e:
            raise ProviderError(f"Gemini API error {e.code}: {e.message}") from e
        if not resp.candidates or resp.candidates[0].content is None:
            return Turn("", stop="refusal")
        cand = resp.candidates[0]
        self.contents.append(cand.content)  # keeps thought signatures intact
        calls = [ToolCall(fc.id or "", fc.name, dict(fc.args or {})) for fc in resp.function_calls or []]
        text = "".join(p.text for p in (cand.content.parts or []) if p.text and not p.thought)
        reason = str(cand.finish_reason or "")
        stop = "tool_use" if calls else ("max_tokens" if "MAX_TOKENS" in reason else
                                         "refusal" if "SAFETY" in reason else "end")
        u = resp.usage_metadata
        out_tok = ((u.candidates_token_count or 0) + (u.thoughts_token_count or 0)) if u else 0
        return Turn(text, calls, stop, (u.prompt_token_count or 0) if u else 0, out_tok)


# ---------------------------------------------------------------- Claude (optional, needs billing)
class ClaudeSession:
    """Manual tool-use loop on the Anthropic SDK; the loop is ours because the harness is the experiment."""

    def __init__(self, model: str, system: str, user: str, tools: list[ToolSpec], effort: str = "medium", **_):
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.model, self.system, self.effort = model, system, effort
        self.tools = [{"name": t.name, "description": t.description, "input_schema": t.schema, "strict": True}
                      for t in tools]
        self.messages = [{"role": "user", "content": user}]

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Send tool results (if any), call the model once and return its turn."""
        a = self.anthropic
        if results:
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": c.id, "content": out, "is_error": err}
                for c, out, err in results]})
        try:
            resp = self.client.messages.create(
                model=self.model, max_tokens=16000, system=self.system, tools=self.tools,
                messages=self.messages, output_config={"effort": self.effort})
        except a.AuthenticationError as e:
            raise ProviderError("Claude: no valid credentials (set ANTHROPIC_API_KEY or run `ant auth login`)") from e
        except a.RateLimitError as e:
            raise ProviderError("Claude: rate limited, try again later") from e
        except a.APIStatusError as e:
            raise ProviderError(f"Claude API error {e.status_code}: {e.message}") from e
        except a.APIConnectionError as e:
            raise ProviderError("Claude: could not reach the API (network)") from e
        self.messages.append({"role": "assistant", "content": resp.content})
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        text = "".join(b.text for b in resp.content if b.type == "text")
        stop = {"tool_use": "tool_use", "end_turn": "end", "max_tokens": "max_tokens",
                "refusal": "refusal"}.get(resp.stop_reason, "other")
        return Turn(text, calls, stop, resp.usage.input_tokens, resp.usage.output_tokens)


# ---------------------------------------------------------------- Mock (no API, tests the rig)
class MockSession:
    """Scripted agent: 'reference' copies the reference solution and runs tests; 'noop' gives up."""

    def __init__(self, model: str, tools: list[ToolSpec], task=None, **_):
        self.script: list[Turn] = []
        names = {t.name for t in tools}
        if model == "reference" and task is not None:
            calls = [ToolCall("m0", "list_files", {})]
            calls += [ToolCall(f"m{i+1}", "write_file", {"path": f, "content": (Path(task.reference) / f).read_text()})
                      for i, f in enumerate(task.solution_files)]
            self.script.append(Turn("exploring and writing", calls, "tool_use"))
            if "run_tests" in names:
                self.script.append(Turn("verifying", [ToolCall("mt", "run_tests", {})], "tool_use"))
        self.script.append(Turn("done", [], "end"))

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Return the next scripted turn."""
        return self.script.pop(0) if self.script else Turn("done")


SESSIONS = {"gemini": GeminiSession, "claude": ClaudeSession, "mock": MockSession}


def open_session(provider: str, **kwargs):
    """Create a session for the named provider, with a clear error for unknown names."""
    if provider not in SESSIONS:
        raise ProviderError(f"Unknown provider '{provider}'. Choose one of: {', '.join(SESSIONS)}")
    return SESSIONS[provider](**kwargs)
