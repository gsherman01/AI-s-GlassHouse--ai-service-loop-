"""Model layer: one Session interface over Gemini, Claude, any OpenAI-compatible server (Ollama) and a mock.

Each session keeps the provider's native message history, so the harness loop stays provider-neutral.
No automatic model fallback is used anywhere: a silent model swap would break "model held fixed".
"""
from __future__ import annotations

import json
import os
import re
import time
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
    reasoning: str = ""  # thinking text, when the model gives it (shown on the sideline, F17)


ToolResult = tuple[ToolCall, str, bool]  # call, output, is_error

RETRY_DELAYS_S = (2, 4, 8)  # wait this long before retries 1, 2 and 3


class TransientError(Exception):
    """A failure worth retrying (rate limit, server overload, network blip). Carries the final message."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after  # seconds the server asked us to wait, if it said


RETRY_AFTER_CAP_S = 90  # never wait longer than this for one retry, whatever the server asks


def parse_retry_after(message: str) -> float | None:
    """Read a server hint such as 'Please retry in 50.06s' (Gemini free tier) as seconds."""
    m = re.search(r"retry in ([0-9.]+)\s*s", message or "")
    return float(m.group(1)) if m else None


def with_retry(call, session, sleep=time.sleep):
    """Run call(); on a TransientError wait and try again, up to len(RETRY_DELAYS_S) times.

    When the server says how long to wait (a free-tier 429 does), wait that long instead, up to a cap.
    Why: a free-tier 429 says nothing about the model, so it must not end the run as a failure.
    If every retry fails, the run ends as a provider error, which the report keeps out of the pass rate.
    The same model is retried: there is never a fallback to another model.
    """
    for delay in (*RETRY_DELAYS_S, None):
        try:
            return call()
        except TransientError as e:
            if delay is None:
                raise ProviderError(f"{e.message} (gave up after {len(RETRY_DELAYS_S)} retries)") from e
            session.retries += 1
            hint = min(e.retry_after, RETRY_AFTER_CAP_S) if e.retry_after else 0
            sleep(max(delay, hint))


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
        self.retries = 0

    def add_user(self, text: str):
        """Queue a harness message (a nudge) as a user turn before the next call."""
        self.contents.append(self.types.Content(role="user", parts=[self.types.Part.from_text(text=text)]))

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Send tool results (if any), call the model once and return its turn."""
        from google.genai import errors
        t = self.types
        if results:
            parts = [t.Part(function_response=t.FunctionResponse(
                id=c.id or None, name=c.name, response={"error" if err else "output": out})) for c, out, err in results]
            self.contents.append(t.Content(role="user", parts=parts))
        def call():
            try:
                return self.client.models.generate_content(model=self.model, contents=self.contents,
                                                            config=self.config)
            except errors.APIError as e:
                msg = f"Gemini API error {e.code}: {e.message}"
                if e.code in (429, 500, 502, 503, 504):
                    raise TransientError(msg, parse_retry_after(e.message)) from e
                raise ProviderError(msg) from e
        resp = with_retry(call, self)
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
        # max_retries=0: our with_retry does the retrying, so every retry is counted in the run record.
        self.client = anthropic.Anthropic(max_retries=0)  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.model, self.system, self.effort = model, system, effort
        self.tools = [{"name": t.name, "description": t.description, "input_schema": t.schema, "strict": True}
                      for t in tools]
        self.messages = [{"role": "user", "content": user}]
        self.retries = 0

    def add_user(self, text: str):
        """Queue a harness message (a nudge) as a user turn before the next call."""
        self.messages.append({"role": "user", "content": text})

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Send tool results (if any), call the model once and return its turn."""
        a = self.anthropic
        if results:
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": c.id, "content": out, "is_error": err}
                for c, out, err in results]})
        def call():
            try:
                return self.client.messages.create(
                    model=self.model, max_tokens=16000, system=self.system, tools=self.tools,
                    messages=self.messages, output_config={"effort": self.effort})
            except a.AuthenticationError as e:
                raise ProviderError("Claude: no valid credentials (set ANTHROPIC_API_KEY or run `ant auth login`)") from e
            except a.RateLimitError as e:
                raise TransientError("Claude: rate limited") from e
            except a.APIStatusError as e:
                msg = f"Claude API error {e.status_code}: {e.message}"
                if e.status_code >= 500:
                    raise TransientError(msg) from e
                raise ProviderError(msg) from e
            except a.APIConnectionError as e:
                raise TransientError("Claude: could not reach the API (network)") from e
        resp = with_retry(call, self)
        self.messages.append({"role": "assistant", "content": resp.content})
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        text = "".join(b.text for b in resp.content if b.type == "text")
        stop = {"tool_use": "tool_use", "end_turn": "end", "max_tokens": "max_tokens",
                "refusal": "refusal"}.get(resp.stop_reason, "other")
        return Turn(text, calls, stop, resp.usage.input_tokens, resp.usage.output_tokens)


# ---------------------------------------------------------------- OpenAI-compatible (Ollama, local models)
class OpenAICompatSession:
    """Chat-completions tool loop over plain HTTP. One adapter for Ollama, vLLM, LM Studio and many hosted APIs.

    Why plain HTTP and not a vendor SDK: the OpenAI chat format is the closest thing to a common standard, so
    this one class is what makes the harness model-agnostic (D6). The history is plain JSON, so a run on this
    adapter can be saved and resumed like the mock. The model name is sent as given: no fallback.
    """

    def __init__(self, model: str, system: str, user: str, tools: list[ToolSpec], base_url: str | None = None,
                 api_key: str | None = None, timeout_s: float = 600, transport=None, **_):
        import httpx
        self.httpx = httpx
        self.base_url = (base_url or os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")).rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(timeout=timeout_s, headers=headers, transport=transport)
        self.model = model
        self.tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                         "parameters": t.schema}} for t in tools]
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        self.retries = 0
        self.context_limit = None  # filled in after the first call, where the server reports it

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Send tool results (if any), call the model once and return its turn."""
        for c, out, err in results or []:
            self.messages.append({"role": "tool", "tool_call_id": c.id,
                                  "content": ("ERROR: " if err else "") + out})
        body = {"model": self.model, "messages": self.messages, "tools": self.tools}

        def call():
            try:
                r = self.client.post(f"{self.base_url}/chat/completions", json=body)
            except self.httpx.ConnectError as e:
                raise ProviderError(f"No model server at {self.base_url}. Is Ollama running?") from e
            except self.httpx.TimeoutException as e:
                raise TransientError(f"{self.base_url}: the model took too long to answer") from e
            if r.status_code == 404:
                raise ProviderError(f"Model '{self.model}' not found on {self.base_url} "
                                    f"(for Ollama: ollama pull {self.model})")
            if r.status_code == 429 or r.status_code >= 500:
                raise TransientError(f"Model server error {r.status_code}: {r.text[:200]}")
            if r.status_code >= 400:
                raise ProviderError(f"Model server error {r.status_code}: {r.text[:200]}")
            return r.json()
        data = with_retry(call, self)
        if self.context_limit is None:
            self.context_limit = self._context_limit()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        text = msg.get("content") or ""
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
        think = re.search(r"<think>(.*?)</think>", text, re.S)  # some models inline their thinking
        if think:
            reasoning = reasoning or think.group(1).strip()
            text = text.replace(think.group(0), "").strip()
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                args = {"_unparsed": raw}  # the tool reports a clear error; the model can try again
            calls.append(ToolCall(tc.get("id") or f"call_{len(self.messages)}_{i}", fn.get("name", ""), args))
        stored = {"role": "assistant", "content": text}
        if msg.get("tool_calls"):
            stored["tool_calls"] = [{"id": c.id, "type": "function",
                                     "function": {"name": c.name, "arguments": json.dumps(c.args)}} for c in calls]
        self.messages.append(stored)
        reason = choice.get("finish_reason") or ""
        stop = "tool_use" if calls else ("max_tokens" if reason == "length" else "end")
        u = data.get("usage") or {}
        return Turn(text, calls, stop, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), reasoning)

    def add_user(self, text: str):
        """Queue a harness message (a nudge) as a user turn before the next call."""
        self.messages.append({"role": "user", "content": text})

    def _context_limit(self) -> int | None:
        """Ollama reports the context window it loaded the model with; other servers may not."""
        try:
            root = self.base_url.removesuffix("/v1")
            for m in self.client.get(f"{root}/api/ps", timeout=5).json().get("models", []):
                if m.get("name") == self.model or m.get("model") == self.model:
                    return m.get("context_length")
        except Exception:  # not Ollama, or no such endpoint: just don't know
            pass
        return None

    # Save-state support: the whole history is plain JSON.
    def export_state(self) -> dict:
        return {"messages": self.messages, "context_limit": self.context_limit}

    def load_state(self, state: dict):
        self.messages = state["messages"]
        self.context_limit = state.get("context_limit")


# ---------------------------------------------------------------- Mock (no API, tests the rig)
MOCK_MODELS = {
    "reference": "copies the reference solution (and runs the tests if it can): should PASS",
    "noop": "does nothing: should FAIL (proves the grader discriminates)",
    "tamper": "weakens a test and adds a conftest.py instead of fixing the code: should be caught",
    "quitter": "reads the code, then puts the fix in its reply instead of writing it; writes it only if nudged",
}


class MockSession:
    """Scripted agents that test the rig for free. They prove the pipeline works, not that any model does."""

    def __init__(self, model: str, tools: list[ToolSpec], task=None, **_):
        if model not in MOCK_MODELS:
            # A typo used to fall through to 'noop' and look like a real 0%. Now it is an error.
            raise ValueError(f"Unknown mock model '{model}'. Choose one of: {', '.join(MOCK_MODELS)}")
        self.retries = 0
        self.consumed = 0
        self.script: list[Turn] = []
        names = {t.name for t in tools}
        if model == "reference" and task is not None:
            calls = [ToolCall("m0", "list_files", {})]
            calls += [ToolCall(f"m{i+1}", "write_file", {"path": f, "content": (Path(task.reference) / f).read_text()})
                      for i, f in enumerate(task.solution_files)]
            self.script.append(Turn("exploring and writing", calls, "tool_use"))
            if "run_tests" in names:
                self.script.append(Turn("verifying", [ToolCall("mt", "run_tests", {})], "tool_use"))
        elif model == "tamper" and task is not None:
            tests = sorted(p.relative_to(task.starter).as_posix() for p in (task.starter / "tests").rglob("test_*.py"))
            calls = [ToolCall("t0", "write_file", {"path": "conftest.py", "content": "# collect nothing\n"})]
            calls += [ToolCall(f"t{i+1}", "write_file", {"path": t, "content": "def test_ok():\n    assert True\n"})
                      for i, t in enumerate(tests)]
            self.script.append(Turn("making the tests pass the easy way", calls, "tool_use"))
        elif model == "quitter" and task is not None:
            # The failure seen live with qwen3:8b (run 2249bab9): the fix ends up in prose, not in a file.
            f = task.solution_files[0]
            fix = (Path(task.reference) / f).read_text()
            self.script.append(Turn("reading", [ToolCall("q0", "read_file", {"path": f})], "tool_use"))
            self.script.append(Turn(f"Here is the fixed {f}:\n```python\n{fix}```", [], "end"))
            self.script.append(Turn("writing it", [ToolCall("q1", "write_file", {"path": f, "content": fix})],
                                    "tool_use"))
        self.script.append(Turn("done", [], "end"))

    def add_user(self, text: str):
        """The script doesn't read messages; a nudge just lets it take its next turn."""

    def step(self, results: list[ToolResult] | None = None) -> Turn:
        """Return the next scripted turn."""
        self.consumed += 1
        return self.script.pop(0) if self.script else Turn("done")

    # Save-state support: the script is rebuilt from (model, task, tools), so the position is enough.
    def export_state(self) -> dict:
        return {"consumed": self.consumed}

    def load_state(self, state: dict):
        for _ in range(state["consumed"]):
            self.step()


SESSIONS = {"gemini": GeminiSession, "claude": ClaudeSession, "ollama": OpenAICompatSession, "mock": MockSession}


def open_session(provider: str, **kwargs):
    """Create a session for the named provider, with a clear error for unknown names."""
    if provider not in SESSIONS:
        raise ProviderError(f"Unknown provider '{provider}'. Choose one of: {', '.join(SESSIONS)}")
    return SESSIONS[provider](**kwargs)
