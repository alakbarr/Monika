"""Unit coverage for Wave 3E Batch B1: anthropic/* and antigravity_provider.py."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock

from anthropic import APIConnectionError, RateLimitError as AnthropicRateLimitError
import httpx
import pytest

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamConfig,
    StreamSafetyTimeoutError,
    StreamTimeoutError,
)
from monika.infrastructure.providers.anthropic import client as anthropic_client_mod
from monika.infrastructure.providers.anthropic import message_builder as mb
from monika.infrastructure.providers.anthropic.client import AnthropicProvider, _safe_int
from monika.infrastructure.providers.anthropic.transport import (
    classify_structured_schema,
    consume_anthropic_stream,
)
from monika.infrastructure.providers.antigravity_provider import AntigravityProvider


class _MockAnthropicStreamCM:
    """Async stream context manager simulating Anthropic SDK streaming."""

    def __init__(self, events: list[Any], final_message: Any) -> None:
        self._events = list(events)
        self._final_message = final_message
        self.closed = False

    async def __aenter__(self) -> "_MockAnthropicStreamCM":
        return self

    async def __aexit__(self, *_a: Any) -> None:
        self.closed = True

    def __aiter__(self) -> AsyncIterator[Any]:
        async def _gen() -> AsyncIterator[Any]:
            for ev in self._events:
                yield ev

        return _gen()

    async def get_final_message(self) -> Any:
        return self._final_message


def _make_anthropic_status_err() -> AnthropicRateLimitError:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(429, request=req)
    return AnthropicRateLimitError("rate limited", response=resp, body={"error": {"message": "429"}})


def _make_anthropic_conn_err() -> APIConnectionError:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return APIConnectionError(message="conn failed", request=req)


def test_anthropic_message_builder_full_branches() -> None:
    assert mb._build_system_blocks("") == []
    assert mb._build_system_blocks("   ") == []
    blocks_list = mb._build_system_blocks(
        [
            {"text": "sys-a", "cache_control": {"type": "ephemeral"}},
            {"text": "sys-b"},
            {"text": "  "},
            "bad",
        ],
        cache_ttl="5m",
    )
    assert len(blocks_list) == 2
    assert blocks_list[0]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}
    assert "cache_control" not in blocks_list[1]

    tuple_blocks = mb._build_system_blocks(("static part", "dynamic part"), cache_ttl="1h")
    assert len(tuple_blocks) == 2
    assert mb._build_system_blocks((" ", " ")) == []
    assert mb._build_system_blocks("plain", cache_ttl="custom")[0]["cache_control"]["ttl"] == "custom"

    raw_msgs = [
        "not-a-dict",
        {"role": "assistant", "content": "plain-string"},
        {
            "role": "assistant",
            "content": [
                "raw-item",
                {"type": "thinking", "thinking": "old-signed", "signature": "sig-ok"},
                {"type": "thinking", "thinking": "old-unsigned"},
                {"type": "redacted_thinking", "data": "opaque"},
                {"type": "redacted_thinking"},
                {"type": "text", "text": "a1"},
            ],
        },
        {"role": "user", "content": "latest user"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "current-unsigned"},
                {"type": "redacted_thinking"},
            ],
        },
    ]
    sanitized_keep = mb.sanitize_anthropic_messages(raw_msgs, preserve_historical_thinking=True)
    assert len(sanitized_keep[2]["content"]) == 4
    assert len(sanitized_keep[4]["content"]) == 2
    sanitized_strip = mb.sanitize_anthropic_messages(raw_msgs, preserve_historical_thinking=False)
    assert len(sanitized_strip[2]["content"]) == 2

    agent_msgs = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "thinking",
            "tool_calls": [
                {"id": "t1", "function": {"name": "search", "arguments": '{"q": 1}'}},
                {"function": {"name": "bad_json", "arguments": "{not-json"}},
            ],
        },
        {
            "role": "assistant",
            "tool_calls": [{"id": "t3", "function": {"name": "dict_args", "arguments": {"x": 2}}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "res1"},
        {"role": "tool", "tool_call_id": "t2", "content": "res2"},
    ]
    norm = mb.normalize_agent_messages(agent_msgs)
    assert norm[1]["content"][1]["input"] == {"q": 1}
    assert norm[1]["content"][2]["input"] == {}
    assert norm[2]["content"][0]["input"] == {"x": 2}
    assert len(norm[3]["content"]) == 2

    assert mb.resolve_anthropic_tool_choice(None) is None
    assert mb.resolve_anthropic_tool_choice("auto") == {"type": "auto"}
    assert mb.resolve_anthropic_tool_choice("none") == {"type": "none"}
    assert mb.resolve_anthropic_tool_choice("required") == {"type": "any"}
    assert mb.resolve_anthropic_tool_choice("my_tool") == {"type": "tool", "name": "my_tool"}
    assert mb.resolve_anthropic_tool_choice({"type": "function", "function": {"name": "f1"}}) == {
        "type": "tool",
        "name": "f1",
    }
    assert mb.resolve_anthropic_tool_choice({"type": "function", "function": {}}) is None
    assert mb.resolve_anthropic_tool_choice({"type": "any"}) == {"type": "any"}
    assert mb.resolve_anthropic_tool_choice(123) is None

    assert mb.extract_structured_payload(
        SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"k": 1})])
    ) == {"k": 1}
    assert mb.extract_structured_payload(
        SimpleNamespace(content=[SimpleNamespace(type="tool_use", input='{"k": 2}')])
    ) == {"k": 2}
    assert mb.extract_structured_payload(SimpleNamespace(content=[SimpleNamespace(type="text", text='{"k": 3}')])) == {
        "k": 3
    }
    assert mb.extract_structured_payload(SimpleNamespace(content=[])) is None
    assert (
        mb.extract_structured_payload(
            SimpleNamespace(
                content=[
                    SimpleNamespace(type="tool_use", input=None),
                    SimpleNamespace(type="tool_use", input="not json"),
                    SimpleNamespace(type="other", text="ignored"),
                    SimpleNamespace(type="text", text="not valid json"),
                ]
            )
        )
        is None
    )


@pytest.mark.asyncio
async def test_anthropic_transport_stream_and_structured(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = StreamConfig(idle_timeout=5.0, safety_timeout=10.0, first_chunk_timeout=5.0)
    with pytest.raises(RuntimeError, match="not initialized"):
        await consume_anthropic_stream(None, "claude-sonnet-5", {}, cfg)

    final_msg = SimpleNamespace(content=[SimpleNamespace(type="text", text="hi")])
    ok_client = SimpleNamespace(
        messages=SimpleNamespace(stream=lambda **_kw: _MockAnthropicStreamCM(["e1"], final_msg))
    )
    clock = {"now": 100.0}
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.anthropic.transport.time.monotonic", lambda: clock["now"])
        assert await consume_anthropic_stream(ok_client, "claude-sonnet-5", {}, cfg) is final_msg

        async def _timeout_wait_for(aw: Any, timeout: float = 1.0) -> Any:
            aw.close()
            raise TimeoutError()

        mp.setattr("monika.infrastructure.providers.anthropic.transport.asyncio.wait_for", _timeout_wait_for)
        with pytest.raises(StreamTimeoutError, match="first chunk"):
            await consume_anthropic_stream(ok_client, "claude-sonnet-5", {}, cfg)

    real_wait_for = asyncio.wait_for
    step = {"n": 0}
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.anthropic.transport.time.monotonic", lambda: clock["now"])

        async def _idle_timeout_wait_for(aw: Any, timeout: float = 1.0) -> Any:
            step["n"] += 1
            if step["n"] == 1:
                return await real_wait_for(aw, timeout=timeout)
            aw.close()
            raise TimeoutError()

        mp.setattr("monika.infrastructure.providers.anthropic.transport.asyncio.wait_for", _idle_timeout_wait_for)
        with pytest.raises(StreamTimeoutError, match="idle"):
            await consume_anthropic_stream(ok_client, "claude-sonnet-5", {}, cfg)

    with monkeypatch.context() as mp:
        mono_vals = iter([100.0, 200.0])
        mp.setattr(
            "monika.infrastructure.providers.anthropic.transport.time.monotonic",
            lambda: next(mono_vals, 200.0),
        )
        with pytest.raises(StreamSafetyTimeoutError, match="safety timeout"):
            await consume_anthropic_stream(ok_client, "claude-sonnet-5", {}, cfg)

    fake_provider = SimpleNamespace(
        model="claude-sonnet-5",
        thinking_level="high",
        thinking_budget=4096,
        THINKING_BUDGETS={"high": 8192},
        _is_thinking_capable=lambda: True,
        _save_token_usage=AsyncMock(),
    )

    from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager

    no_usage_ok = SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"x": 1})])
    assert await classify_structured_schema(
        fake_provider,
        "prompt",
        "sys",
        {"type": "object", "required": ["x"]},
        0.0,
        2048,
        AsyncMock(return_value=no_usage_ok),
    ) == {"x": 1}

    monkeypatch.setattr(CacheBreakpointManager, "wrap_classify_json", lambda *_a, **_kw: ([], []))

    with pytest.raises(AnthropicRateLimitError):
        await classify_structured_schema(
            fake_provider,
            "prompt",
            None,
            {"type": "object", "required": ["x"]},
            0.0,
            2048,
            AsyncMock(side_effect=_make_anthropic_status_err()),
        )

    assert (
        await classify_structured_schema(
            fake_provider, "prompt", "sys", {"type": "object"}, 0.0, 2048, AsyncMock(return_value=None)
        )
        is None
    )

    usage_obj = SimpleNamespace(
        input_tokens=5, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0
    )
    bad_first = SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"y": 1})], usage=usage_obj)
    good_retry = SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"x": 2})])
    fake_provider.thinking_level = "off"
    assert await classify_structured_schema(
        fake_provider,
        "prompt",
        "sys",
        {"type": "object", "required": ["x"]},
        0.2,
        2048,
        AsyncMock(side_effect=[bad_first, good_retry]),
        adaptive_only=True,
    ) == {"x": 2}

    fake_provider.thinking_level = "none"
    with pytest.raises(APIConnectionError):
        await classify_structured_schema(
            fake_provider,
            "prompt",
            "sys",
            {"type": "object", "required": ["x"]},
            0.2,
            2048,
            AsyncMock(side_effect=[bad_first, _make_anthropic_conn_err()]),
        )

    partial = await classify_structured_schema(
        fake_provider,
        "prompt",
        "sys",
        {"type": "object", "required": ["x"]},
        0.2,
        2048,
        AsyncMock(side_effect=[bad_first, RuntimeError("repair err")]),
    )
    assert partial == {"y": 1}

    still_none = await classify_structured_schema(
        fake_provider,
        "prompt",
        "sys",
        {"type": "object", "required": ["x"]},
        0.2,
        2048,
        AsyncMock(side_effect=[bad_first, SimpleNamespace(content=[])]),
    )
    assert still_none == {"y": 1}


@pytest.mark.asyncio
async def test_anthropic_client_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _safe_int(True) == 0
    assert _safe_int("nope") == 0
    assert _safe_int(7.9) == 7

    class _FakeAsyncAnthropic:
        def __init__(self, **kw: Any) -> None:
            self.init_kwargs = kw
            self.closed = False
            self.messages = SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(
                        content=[SimpleNamespace(type="text", text="ok")],
                        usage=SimpleNamespace(
                            input_tokens=4,
                            output_tokens=2,
                            ephemeral_1h_input_tokens=1,
                            output_tokens_details=SimpleNamespace(thinking_tokens=1),
                        ),
                    )
                ),
                stream=lambda **kw: _MockAnthropicStreamCM(
                    ["e1"],
                    SimpleNamespace(
                        content=[SimpleNamespace(type="text", text="stream-ok")],
                        usage=SimpleNamespace(input_tokens=3, output_tokens=1),
                    ),
                ),
            )

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("anthropic.AsyncAnthropic", _FakeAsyncAnthropic)
    monkeypatch.setattr(
        "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
        AsyncMock(),
    )

    p_oat = AnthropicProvider("claude-sonnet-5", api_key="sk-ant-oat-bad", settings={})
    assert p_oat.client is None
    with pytest.raises(APIStatusError):
        await p_oat.generate("p")

    p_auth = AnthropicProvider("claude-sonnet-5", auth_token="bearer-tok", settings={})
    assert p_auth.client is not None

    p_key = AnthropicProvider("claude-sonnet-5", api_key="sk-ant-console", settings={})
    assert p_key.client is not None
    p_haiku = AnthropicProvider("claude-haiku-5.5", api_key="sk-ant-console", settings={})
    assert await p_haiku.generate("p") == "ok"

    p_stream = AnthropicProvider(
        "claude-sonnet-5",
        api_key="sk-ant-console",
        settings={"llm": {"providers": {"anthropic": {"streaming": {"enabled": True}}}}},
    )
    assert await p_stream.generate("p") == "stream-ok"

    with pytest.raises(ValueError, match="consumer OAuth tokens"):
        p_auth.set_api_key("sk-ant-oat-bad")

    p_auth.set_api_key("sk-ant-console-1")
    assert p_auth.api_key == "sk-ant-console-1"
    p_auth.client = None
    p_auth.set_api_key("sk-ant-console-1b")

    real_get_loop = anthropic_client_mod.asyncio.get_running_loop
    monkeypatch.setattr(anthropic_client_mod.asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError()))
    monkeypatch.setattr("anthropic.AsyncAnthropic", lambda **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    p_auth.set_api_key("sk-ant-console-2")
    monkeypatch.setattr(anthropic_client_mod.asyncio, "get_running_loop", real_get_loop)
    monkeypatch.setattr("anthropic.AsyncAnthropic", _FakeAsyncAnthropic)

    monkeypatch.setattr(
        "monika.infrastructure.llm.adaptive_thinking.QuantizedThinkingAllocator.quantize",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("no quant")),
    )
    p_auth.set_thinking_budget(5000)
    assert p_auth.thinking_level == "medium"
    monkeypatch.undo()
    monkeypatch.setattr("anthropic.AsyncAnthropic", _FakeAsyncAnthropic)
    monkeypatch.setattr(
        "monika.infrastructure.llm.rate_limiting.claude_rate_limiter.ClaudeRateLimiter.acquire_session_slot",
        AsyncMock(),
    )

    for b, expected_lvl in (
        (32000, "max"),
        (16000, "xhigh"),
        (8192, "high"),
        (4096, "medium"),
        (1024, "low"),
        (0, "none"),
    ):
        p_auth.set_thinking_budget(b)
        assert p_auth.thinking_level == expected_lvl

    p_auth.thinking_level = "high"
    p_auth.thinking_budget = 4096
    assert (
        await p_auth._consume_anthropic_stream(
            {}, config=StreamConfig(idle_timeout=2.0, safety_timeout=5.0, first_chunk_timeout=2.0)
        )
    ).content[0].text == "stream-ok"

    assert await p_auth.generate("p", system_prompt="sys", adaptive_only=True) == "ok"
    assert await p_auth.generate("p", system="sys", adaptive_only=False) == "ok"
    p_auth.thinking_level = "off"
    assert await p_auth.generate("p", system="sys") == "ok"
    p_auth.thinking_level = "none"
    p_auth.thinking_budget = 0
    assert await p_auth.generate("p", max_tokens=512) == "ok"

    p_auth.client.messages.create = AsyncMock(
        return_value=SimpleNamespace(content=[SimpleNamespace(type="tool", text=None)], usage=None)
    )
    assert await p_auth.generate("p") is None
    p_auth.client.messages.create = AsyncMock(return_value=SimpleNamespace(content=[], usage=None))
    assert await p_auth.generate("p") is None

    p_auth.client.messages.create = AsyncMock(side_effect=_make_anthropic_status_err())
    with pytest.raises(AnthropicRateLimitError):
        await p_auth.generate("p")

    with pytest.raises(APIStatusError):
        await p_oat.classify_json("p")

    p_auth.client.messages.create = AsyncMock(
        return_value=SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"s": 1})], usage=None)
    )
    assert await p_auth.classify_json("p", schema={"type": "object", "required": ["s"]}) == {"s": 1}

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(return_value='{"ok": true}'))
    assert await p_auth.classify_json("p") == {"ok": True}

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(side_effect=RuntimeError("empty")))
    assert await p_auth.classify_json("p") is None

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(return_value="ERROR: blocked"))
    assert await p_auth.classify_json("p") is None

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(side_effect=["not json", '{"repaired": 1}']))
    assert await p_auth.classify_json("p") == {"repaired": 1}

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(side_effect=["not json", RuntimeError("fail")]))
    assert await p_auth.classify_json("p") is None

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(side_effect=["not json", "ERROR: bad"]))
    assert await p_auth.classify_json("p") is None

    monkeypatch.setattr(p_auth, "generate_text", AsyncMock(side_effect=["not json", "still bad"]))
    assert await p_auth.classify_json("p") is None

    with pytest.raises(Exception, match="not initialized"):
        await p_oat.run_tool_agent([], [], "sys")

    assert p_auth._sanitize_messages([{"role": "user", "content": "hi"}]) == [{"role": "user", "content": "hi"}]
    p_auth.client.messages.create = AsyncMock(return_value=SimpleNamespace(content=[]))
    for kw in (
        {"tool_choice": "auto", "max_tokens": 2048, "thinking_level": "high", "adaptive_only": False},
        {"tool_choice": "auto", "max_tokens": 2048, "thinking_level": "high", "adaptive_only": True},
        {"tool_choice": "auto", "max_tokens": 2048, "thinking_level": "off", "adaptive_only": True},
        {"thinking_level": "none", "temperature": 0.3},
    ):
        res_agent = await p_auth.run_tool_agent(
            [{"role": "user", "content": "hi"}],
            [{"name": "t1", "description": "d", "parameters": {"type": "object", "properties": {}}}],
            "sys",
            **kw,
        )
        assert res_agent.content == []
    res_empty_tools = await p_auth.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys")
    assert res_empty_tools.content == []


@pytest.mark.asyncio
async def test_antigravity_provider_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = ["tok-1", "tok-2", "tok-2"]
    monkeypatch.setattr(
        "monika.infrastructure.auth.antigravity_bridge.get_antigravity_bridge_token",
        lambda: tokens.pop(0) if tokens else "tok-2",
    )
    seen_headers: list[Any] = []

    async def _fake_create(**kw: Any) -> Any:
        seen_headers.append(kw.get("extra_headers"))
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content='{"ok": true}', tool_calls=None), finish_reason="stop")
            ],
            usage=None,
        )

    fake_oai = SimpleNamespace(
        base_url="http://127.0.0.1:4242/v1",
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create)),
        close=AsyncMock(),
    )
    monkeypatch.setattr("openai.AsyncOpenAI", lambda **_kw: fake_oai)

    p = AntigravityProvider("gemini-4-argon", role="debate_judge", settings={})
    assert p._get_provider_name() == "antigravity"
    assert p._explicit_api_key is False

    assert await p.generate("hi") == '{"ok": true}'
    assert p.api_key == "tok-2"
    assert seen_headers[0]["X-Monika-Busy-Wait-Sec"] == "5"

    assert await p.generate_content("sys", "msg") == '{"ok": true}'

    p_exp = AntigravityProvider("gemini-4-argon", role="default_non_hot", api_key="explicit-key", settings={})
    assert await p_exp.generate_content("sys", "msg") == '{"ok": true}'
    assert p_exp.api_key == "explicit-key"
    res_tool = await p_exp.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys")
    assert res_tool.choices[0].finish_reason == "stop"
