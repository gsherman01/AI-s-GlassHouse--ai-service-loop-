"""Slice 4: the OpenAI-compatible (Ollama) session, tested against a fake server: no model or network needed."""
import json

import httpx
import pytest

from harnesslab.providers import OpenAICompatSession, ProviderError, ToolCall
from harnesslab.tools import FILE_TOOLS


def fake_server(replies, seen):
    """A stand-in for Ollama: returns the given chat replies in order and records the requests."""
    def handle(request: httpx.Request):
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b", "context_length": 4096}]})
        seen.append(json.loads(request.content))
        status, body = replies.pop(0)
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handle)


def reply(content="", tool_calls=None, reasoning="", prompt_tokens=100):
    msg = {"role": "assistant", "content": content, "reasoning": reasoning}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return 200, {"choices": [{"message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                 "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 20}}


def session(replies, seen):
    return OpenAICompatSession("qwen3:8b", "sys", "task", FILE_TOOLS, transport=fake_server(replies, seen))


def test_tool_call_round_trip_and_reasoning():
    seen = []
    s = session([reply(tool_calls=[{"id": "c1", "type": "function", "function": {
                    "name": "read_file", "arguments": "{\"path\": \"lru.py\"}"}}], reasoning="I should look first"),
                 reply("done")], seen)
    t1 = s.step()
    assert t1.stop == "tool_use" and t1.tool_calls[0].args == {"path": "lru.py"}
    assert t1.reasoning == "I should look first" and s.context_limit == 4096
    t2 = s.step([(t1.tool_calls[0], "file text", False)])
    assert t2.stop == "end" and t2.text == "done"
    sent = seen[1]["messages"]
    assert sent[-1] == {"role": "tool", "tool_call_id": "c1", "content": "file text"}
    assert seen[0]["model"] == "qwen3:8b"  # the name is sent as given: no fallback


def test_inline_think_tags_are_split_off():
    s = session([reply("<think>plan it</think>Answer")], [])
    t = s.step()
    assert t.text == "Answer" and t.reasoning == "plan it"


def test_bad_arguments_do_not_crash():
    s = session([reply(tool_calls=[{"id": "c1", "function": {"name": "read_file", "arguments": "{oops"}}])], [])
    assert s.step().tool_calls[0].args == {"_unparsed": "{oops"}


def test_missing_model_is_a_clear_error():
    s = session([(404, {"error": "model not found"})], [])
    with pytest.raises(ProviderError, match="ollama pull qwen3:8b"):
        s.step()


def test_no_server_is_a_clear_error():
    s = OpenAICompatSession("qwen3:8b", "sys", "task", FILE_TOOLS, base_url="http://127.0.0.1:9/v1")
    with pytest.raises(ProviderError, match="Is Ollama running"):
        s.step()


def test_state_round_trip():
    s = session([reply(tool_calls=[{"id": "c1", "function": {"name": "list_files", "arguments": "{}"}}])], [])
    s.step()
    again = session([reply("done")], seen := [])
    again.load_state(json.loads(json.dumps(s.export_state())))  # must survive JSON, as in a snapshot
    again.step([(ToolCall("c1", "list_files", {}), "lru.py", False)])
    assert [m["role"] for m in seen[0]["messages"]] == ["system", "user", "assistant", "tool"]


def test_context_window_issue_is_logged(monkeypatch):
    from harnesslab import harness
    from harnesslab.harness import HarnessConfig, RunEngine
    from harnesslab.store import Store
    from harnesslab.tasks import load_task
    replies = [reply("done", prompt_tokens=4000)]
    monkeypatch.setitem(harness.__dict__, "open_session",
                        lambda provider, **kw: OpenAICompatSession(transport=fake_server(replies, []), **kw))
    store = Store()
    rec = RunEngine(load_task("t02_fix_lru"), "ollama", "qwen3:8b", HarnessConfig("x"), store).run()
    assert [i["check_name"] for i in store.issues(rec["id"])] == ["context.window"]
