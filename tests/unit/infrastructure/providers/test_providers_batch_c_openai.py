"""Unit coverage for Wave 3E Batch C1: openai/*, openai_chat/protocol, deepseek, groq, zai, ollama, 9router."""

from __future__ import annotations

import asyncio
import sys
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import StreamSafetyTimeoutError, StreamTimeoutError
from monika.infrastructure.providers import groq_provider as gp_mod
from monika.infrastructure.providers import nine_router_provider as nr_mod
from monika.infrastructure.providers import openai_protocol as op
from monika.infrastructure.providers.capabilities import headroom_already_resolved
from monika.infrastructure.providers.deepseek_provider import DeepSeekProvider
from monika.infrastructure.providers.ollama_provider import OllamaProvider
from monika.infrastructure.providers.openai import completion_flow as cf
from monika.infrastructure.providers.openai import reasoning as oai_reason
from monika.infrastructure.providers.openai import stream_recovery as sr
from monika.infrastructure.providers.openai import structured as oai_struct
from monika.infrastructure.providers.openai.client import OpenAIProvider
from monika.infrastructure.providers.zai_provider import ZAIProvider


class _FakeAsyncStream:
    def __init__(self, items: list[Any], *, closer: Any = None, has_resp: bool = True) -> None:
        self._items = list(items)
        self._closer = closer
        if has_resp and closer is not None:
            self.response = SimpleNamespace(aclose=closer)
        self.aclose = closer

    def __aiter__(self) -> "_FakeAsyncStream":
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


def test_openai_protocol_and_url_and_reasoning_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    # _extract_message_text paths
    assert op._extract_message_text(None) == ""
    assert op._extract_message_text(SimpleNamespace(message=SimpleNamespace(content="plain"))) == "plain"
    assert (
        op._extract_message_text(SimpleNamespace(message=SimpleNamespace(content="<think>x</think>clean"))) == "clean"
    )
    assert (
        op._extract_message_text(SimpleNamespace(message=SimpleNamespace(content="<think>only</think>")))
        == "<think>only</think>"
    )
    assert op._extract_message_text(SimpleNamespace(message=SimpleNamespace(content=None, reasoning="r1"))) == "r1"
    assert (
        op._extract_message_text(
            SimpleNamespace(message=SimpleNamespace(content=None, reasoning=None, model_extra={"thought": "t1"}))
        )
        == "t1"
    )
    assert (
        op._extract_message_text(SimpleNamespace(message=SimpleNamespace(content=None, reasoning=None, model_extra={})))
        == ""
    )

    class _DumpMsg:
        content = None
        model_extra = "not-dict"

        def model_dump(self) -> Any:
            return {"reasoning_content": "from-dump"}

    assert op._extract_message_text(SimpleNamespace(message=_DumpMsg())) == "from-dump"

    class _NonDictDump:
        content = None

        def model_dump(self) -> Any:
            return "not-dict"

    assert op._extract_message_text(SimpleNamespace(message=_NonDictDump())) == ""

    class _EmptyDictDump:
        content = None

        def model_dump(self) -> Any:
            return {"content": "   "}

    assert op._extract_message_text(SimpleNamespace(message=_EmptyDictDump())) == ""

    class _BadDumpMsg:
        content = ""
        model_extra = {"reasoning": ""}

        def model_dump(self) -> dict[str, Any]:
            raise RuntimeError("boom")

    assert op._extract_message_text(SimpleNamespace(message=_BadDumpMsg())) == ""

    assert op._canonicalize_schema({"b": [2, {"y": 1, "x": 0}], "a": 1}) == {"a": 1, "b": [2, {"x": 0, "y": 1}]}

    sanitize_fn: Any = op.sanitize_tool_parameters_schema
    assert sanitize_fn("non-dict") == "non-dict"
    cleaned = sanitize_fn(
        {
            "type": "object",
            "properties": {
                "a": {"type": ["string", "null"], "default": None},
                "b": {"type": ["integer", "string"]},
                "c": {"type": ["null"]},
                "d": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "e": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                "f": {"anyOf": [{"type": "null"}]},
                "g": {"type": "array"},
                "h": {"type": "object"},
                "items_list": [{"type": "string", "default": None}],
            },
        }
    )
    assert cleaned["properties"]["a"] == {"type": "string"}
    assert cleaned["properties"]["b"]["type"] == "integer"
    assert cleaned["properties"]["c"]["type"] == "string"
    assert cleaned["properties"]["d"] == {"type": "number"}
    assert len(cleaned["properties"]["e"]["anyOf"]) == 2
    assert cleaned["properties"]["f"] == {"type": "string"}
    assert cleaned["properties"]["g"]["items"] == {"type": "string"}
    assert cleaned["properties"]["h"]["properties"] == {}

    strict_fn: Any = op.make_openai_strict_schema
    assert strict_fn("non-dict") == "non-dict"
    strict_res = strict_fn(
        {
            "type": "object",
            "properties": {
                "req": {"type": "string"},
                "opt_str": {"type": "string"},
                "opt_null": {"type": "null"},
                "opt_list": {"type": ["integer"]},
                "opt_list_null": {"type": ["integer", "null"]},
                "opt_int_type": {"type": 123},
                "opt_any": {"anyOf": [{"type": "boolean"}]},
                "opt_any_null": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
                "opt_bare": {"description": "untyped"},
            },
            "required": ["req"],
            "nested_list": [{"type": "object", "properties": {"k": {"type": "string"}}}, "skip"],
        }
    )
    assert strict_res["additionalProperties"] is False
    assert set(strict_res["required"]) == set(strict_res["properties"].keys())
    assert strict_res["properties"]["opt_null"] == {"type": "null"}
    assert strict_res["properties"]["opt_list"] == {"type": ["integer", "null"]}
    assert strict_res["properties"]["opt_list_null"] == {"type": ["integer", "null"]}
    assert strict_res["properties"]["opt_bare"]["anyOf"][-1] == {"type": "null"}

    # validate_provider_base_url branches (incl. httpx.InvalidURL -> 49-50)
    for bad in (
        "",
        "http://host:notaport",
        "ftp://example.com",
        "https://",
        "http://169.254.169.254",
        "http://169.254.1.2",
        "http://8.8.8.8",
    ):
        with pytest.raises(ValueError):
            sr.validate_provider_base_url(bad)
    assert sr.validate_provider_base_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    assert sr.validate_provider_base_url("http://localhost:11434/") == "http://localhost:11434"
    assert sr.validate_provider_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"

    assert sr.build_stream_config(None, "groq").idle_timeout == 30.0
    assert (
        sr.build_stream_config({"llm": {"openai": {"streaming": {"idle_timeout_seconds": 55}}}}, "openai").idle_timeout
        == 55.0
    )

    # Reasoning helpers + _base_max_tokens + strict o3 with reasoning_effort False
    stub = SimpleNamespace(
        thinking_budget=0, thinking_level="none", settings={}, model="gpt-5", _base_max_tokens=None, max_tokens=4096
    )
    oai_reason.quantize_and_set_thinking_budget(stub, 0)
    assert stub.thinking_level == "none"
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.llm.adaptive_thinking.QuantizedThinkingAllocator.quantize",
            lambda _b: (_ for _ in ()).throw(RuntimeError("x")),
        )
        oai_reason.quantize_and_set_thinking_budget(stub, 5000)
        assert stub.thinking_level == "medium"
        oai_reason.quantize_and_set_thinking_budget(stub, 500)
        assert stub.thinking_level == "low"
    with monkeypatch.context() as mp:
        for val, exp in ((24000, "max"), (13000, "xhigh"), (7000, "high"), (2500, "medium"), (1024, "low")):
            mp.setattr(
                "monika.infrastructure.llm.adaptive_thinking.QuantizedThinkingAllocator.quantize", lambda _b, v=val: v
            )
            oai_reason.quantize_and_set_thinking_budget(stub, val)
            assert stub.thinking_level == exp

    kw_o3: dict[str, Any] = {"temperature": 0.7}
    p_o3 = SimpleNamespace(
        model="o3-mini",
        thinking_level="high",
        thinking_budget=8192,
        max_tokens=4096,
        _base_max_tokens=2048,
        settings={"llm": {"providers": {"openai": {"features": {"reasoning_effort": False}}}}},
        capabilities=SimpleNamespace(max_output_tokens=8192),
    )
    oai_reason.apply_reasoning_params(p_o3, "openai", kw_o3)
    assert "temperature" not in kw_o3 and "reasoning_effort" not in kw_o3

    p_o3.settings = {"llm": {"providers": {"openai": {"features": {"reasoning_effort": True}}}}}
    kw_o3_re: dict[str, Any] = {"temperature": 0.7, "max_tokens": 2048}
    oai_reason.apply_reasoning_params(p_o3, "openai", kw_o3_re)
    assert "reasoning_effort" in kw_o3_re

    kw_o3_off: dict[str, Any] = {"max_tokens": 1000, "temperature": 0.2}
    oai_reason.apply_reasoning_params(
        p_o3, "openai", kw_o3_off, thinking_level_override="none", thinking_budget_override=0
    )
    assert kw_o3_off["max_completion_tokens"] >= 1000 and "temperature" not in kw_o3_off

    kw_ds: dict[str, Any] = {}
    p_ds = SimpleNamespace(
        model="deepseek-chat",
        thinking_level="high",
        max_tokens=2048,
        settings={},
        capabilities=SimpleNamespace(max_output_tokens=8192),
    )
    oai_reason.apply_reasoning_params(p_ds, "deepseek", kw_ds)
    assert kw_ds["extra_body"] == {"thinking": {"type": "enabled"}} and "max_tokens" in kw_ds

    kw_agy: dict[str, Any] = {}
    p_agy = SimpleNamespace(
        model="gemini-3",
        thinking_level="none",
        max_tokens=2048,
        settings={"llm": {"providers": {"agy": {"features": {"reasoning_effort": True}}}}},
        capabilities=SimpleNamespace(max_output_tokens=8192),
    )
    oai_reason.apply_reasoning_params(p_agy, "agy", kw_agy)
    assert kw_agy["reasoning_effort"] == "low"

    for gm, exp_cap in (("gpt-oss-120b", 65536), ("qwen-70b", 32768), ("compound-8b", 8192), ("llama-4", 4096)):
        p_grq = SimpleNamespace(
            model=gm,
            thinking_level="none",
            max_tokens=100000,
            settings={},
            capabilities=SimpleNamespace(max_output_tokens=4096),
        )
        kw_g: dict[str, Any] = {"max_tokens": 100000}
        with headroom_already_resolved():
            oai_reason.apply_reasoning_params(p_grq, "groq", kw_g)
        assert kw_g["max_completion_tokens"] <= exp_cap
    p_grq_zero = SimpleNamespace(
        model="llama-4",
        thinking_level="none",
        max_tokens=0,
        settings={},
        capabilities=SimpleNamespace(max_output_tokens=4096),
    )
    kw_g0: dict[str, Any] = {"max_completion_tokens": 0}
    oai_reason.apply_reasoning_params(p_grq_zero, "groq", kw_g0)

    msgs_sys: list[dict[str, Any]] = []
    oai_reason.append_system_message(msgs_sys, "", "claude", "openrouter", None)
    oai_reason.append_system_message(msgs_sys, "sys", "claude-3", "openrouter", None)
    oai_reason.append_system_message(msgs_sys, "sys", "gpt-4o", "openai", None)
    assert isinstance(msgs_sys[0]["content"], list) and msgs_sys[1]["content"] == "sys"

    # Sync set_api_key outside running event loop (client.py:141-144) + pool cache keys outside loop
    p_sync = OpenAIProvider("gpt-4o", api_key="k1", init_client=False)
    p_sync.client = SimpleNamespace(close=lambda: None)
    p_sync.set_api_key("k2")
    assert p_sync.api_key == "k2"
    assert gp_mod.GroqProvider._pool_cache_key("k").startswith("0:")
    assert "::0::" in nr_mod.NineRouterProvider._pool_cache_key("http://localhost", "k")


@pytest.mark.asyncio
async def test_openai_stream_recovery_and_structured_full(monkeypatch: pytest.MonkeyPatch) -> None:
    # _close_stream_handle paths
    async def _bad_aclose() -> None:
        raise RuntimeError("close fail")

    await sr._close_stream_handle(_FakeAsyncStream([], closer=_bad_aclose, has_resp=True))
    closed = []
    await sr._close_stream_handle(_FakeAsyncStream([], closer=lambda: closed.append(1), has_resp=False))
    await sr._close_stream_handle(SimpleNamespace(close=lambda: asyncio.sleep(0)))
    await sr._close_stream_handle(SimpleNamespace())
    assert closed == [1]

    # consume_openai_stream rich chunks + default finish_reason
    wd = SimpleNamespace(advance_generation=lambda _n: None)
    prov = SimpleNamespace(
        model="gpt-4o", _active_watchdog=wd, _build_stream_config=lambda: sr.build_stream_config(None, "openai")
    )
    prov_no_wd = SimpleNamespace(
        model="gpt-4o", _active_watchdog=None, _build_stream_config=lambda: sr.build_stream_config(None, "openai")
    )
    c_no_wd = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content="", reasoning_content=None, reasoning=None, tool_calls=[]),
                finish_reason=None,
            )
        ]
    )
    await sr.consume_openai_stream(prov_no_wd, _FakeAsyncStream([c_no_wd]))

    c1 = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        model="gpt-4o-served",
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content="he",
                    reasoning_content="rc1",
                    thought_signature="ts1",
                    reasoning_details=[{"step": 1}],
                    tool_calls=[SimpleNamespace(index=0, id="", function=SimpleNamespace(name="", arguments=""))],
                ),
                finish_reason=None,
            )
        ],
    )
    c2 = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content="llo",
                    reasoning_content=None,
                    reasoning="r2",
                    reasoning_details=[{"step": 2}],
                    tool_calls=[
                        SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="fn", arguments='{"x":1}'))
                    ],
                ),
                finish_reason=None,
            ),
            SimpleNamespace(delta=None, finish_reason="stop"),
        ]
    )
    c3 = SimpleNamespace(choices=None)
    res_stream = await sr.consume_openai_stream(prov, _FakeAsyncStream([c1, c2, c3]))
    assert res_stream.choices[0].message.content == "hello" and res_stream.choices[0].finish_reason == "stop"

    res_tool_def = await sr.consume_openai_stream(prov, _FakeAsyncStream([c1]))
    assert res_tool_def.choices[0].finish_reason == "tool_calls"

    async def _timeout_wait(coro: Any, **_kw: Any) -> Any:
        coro.close()
        raise asyncio.TimeoutError

    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.openai.stream_recovery.asyncio.wait_for", _timeout_wait)
        with pytest.raises(StreamTimeoutError, match="first chunk"):
            await sr.consume_openai_stream(prov, _FakeAsyncStream([c1]))

    step_calls = {"n": 0}
    orig_wait_for = asyncio.wait_for

    async def _idle_timeout_wait(coro: Any, timeout: float | None = None) -> Any:
        step_calls["n"] += 1
        if step_calls["n"] == 1:
            return await orig_wait_for(coro, timeout=timeout)
        coro.close()
        raise asyncio.TimeoutError

    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.openai.stream_recovery.asyncio.wait_for", _idle_timeout_wait)
        with pytest.raises(StreamTimeoutError, match="idle"):
            await sr.consume_openai_stream(prov, _FakeAsyncStream([c1, c2]))

    mono_vals = iter([0.0, 2000.0, 2000.0])
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.openai.stream_recovery.time.monotonic", lambda: next(mono_vals, 2000.0)
        )
        with pytest.raises(StreamSafetyTimeoutError):
            await sr.consume_openai_stream(prov, _FakeAsyncStream([c1]), config=sr.StreamConfig(safety_timeout=5.0))

    # call_chat_completions_with_recovery branches
    assert await sr.call_chat_completions_with_recovery(SimpleNamespace(client=None, model="m")) is None
    saved_upc = set(OpenAIProvider._UNSUPPORTED_PROMPT_CACHE_MODELS)
    try:
        rec_prov = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
        calls: list[dict[str, Any]] = []

        async def _create_seq(**kw: Any) -> Any:
            calls.append(dict(kw))
            n = len(calls)
            if n == 1:
                raise RuntimeError("unsupported parameter: prompt_cache_key")
            if n == 2:
                raise RuntimeError("max_tokens is not supported, use max_completion_tokens")
            return "ok-rec"

        rec_prov.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create_seq)))
        assert (
            await sr.call_chat_completions_with_recovery(rec_prov, {"prompt_cache_key": "k", "max_tokens": 500})
            == "ok-rec"
        )
    finally:
        OpenAIProvider._UNSUPPORTED_PROMPT_CACHE_MODELS.clear()
        OpenAIProvider._UNSUPPORTED_PROMPT_CACHE_MODELS.update(saved_upc)

    rec_prov2 = OpenAIProvider("", api_key="k", init_client=False)
    seq2 = iter(
        [
            RuntimeError("unsupported parameter: prompt_cache_key"),
            RuntimeError("maximum value for max_completion_tokens is 4096"),
            RuntimeError("unsupported parameter: tool_choice"),
        ]
    )

    async def _create_seq2(**_kw: Any) -> Any:
        raise next(seq2, RuntimeError("boom"))

    rec_prov2.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create_seq2)))
    assert (
        await sr.call_chat_completions_with_recovery(
            rec_prov2, {"prompt_cache_key": "k", "max_completion_tokens": 8000, "tool_choice": "auto"}
        )
        is None
    )

    rec_prov3 = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
    rec_prov3.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(side_effect=[RuntimeError("unsupported parameter: max_completion_tokens"), "swapped"])
            )
        )
    )
    assert await sr.call_chat_completions_with_recovery(rec_prov3, {"max_completion_tokens": 100}) == "swapped"

    rec_prov3.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(side_effect=RuntimeError("must be <= 4096 token")))
        )
    )
    with pytest.raises(RuntimeError):
        await sr.call_chat_completions_with_recovery(rec_prov3, {"max_tokens": 1000})

    # extract_usage & record_response_usage
    assert sr.extract_usage(None) == (0, 0, 0, 0, None, 0)
    u_full = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "prompt_cache_hit_tokens": 4,
        "prompt_tokens_details": {"cached_tokens": 0, "cache_creation_tokens": 2},
        "completion_tokens_details": {"reasoning_tokens": 3},
        "model_extra": {"cost": 0.05},
    }
    assert sr.extract_usage(u_full) == (10, 5, 4, 3, 0.05, 2)
    assert sr.extract_usage(
        {"prompt_tokens": 1, "prompt_tokens_details": {"cached_tokens": 3}, "model_extra": {"other": 1}}
    ) == (1, 0, 3, 0, None, 0)
    assert sr.extract_usage({"prompt_tokens": "bad", "total_cost": -1, "model_extra": "not-dict"}) == (
        0,
        0,
        0,
        0,
        None,
        0,
    )

    saved_u: list[Any] = []
    u_prov = SimpleNamespace(
        model="gpt-4o",
        _extract_usage=sr.extract_usage,
        _save_token_usage=AsyncMock(side_effect=lambda *a, **kw: saved_u.append((a, kw))),
    )
    await sr.record_response_usage(u_prov, SimpleNamespace(), "t")
    await sr.record_response_usage(
        u_prov,
        SimpleNamespace(usage=u_full),
        "t",
        call_task_role="r",
        call_subsystem="sub",
        call_symbol="SYM",
        call_prefix_hash="ph",
    )
    await sr.record_response_usage(u_prov, SimpleNamespace(usage={"prompt_tokens": 1, "completion_tokens": 1}), "t")
    assert len(saved_u) == 2

    # Structured helpers
    oai_struct._append_user_hint([], "x")
    list_msgs = [{"role": "user", "content": [{"type": "text", "text": "q"}]}, {"role": "user", "content": 123}]
    oai_struct._append_user_hint(list_msgs[:1], " hint")
    oai_struct._append_user_hint(list_msgs, " ignored")
    assert list_msgs[0]["content"][-1]["text"] == " hint"

    kw_ol: dict[str, Any] = {"messages": [{"role": "user", "content": "q"}], "extra_body": {"keep_alive": "1h"}}
    oai_struct.configure_schema_kwargs(
        SimpleNamespace(model="llama3", client=None, thinking_level="none"), "ollama", kw_ol, {"type": "string"}, True
    )
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.llm.constrained_sampling.resolve_grammar_for_provider", lambda *_a: {})
        oai_struct.configure_schema_kwargs(
            SimpleNamespace(model="llama3", client=None, thinking_level="none"),
            "ollama",
            {"messages": [{"role": "user", "content": "q"}]},
            {"type": "object"},
            False,
        )

    for pname, tl, is_arr in (
        ("openrouter", "none", False),
        ("openrouter", "high", True),
        ("agy", "none", False),
        ("groq", "none", False),
        ("groq", "none", True),
    ):
        kw_p: dict[str, Any] = {"messages": [{"role": "user", "content": "q"}]}
        oai_struct.configure_schema_kwargs(
            SimpleNamespace(model="m", client=None, thinking_level=tl), pname, kw_p, {"type": "object"}, is_arr
        )

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.capabilities.get_model_capabilities",
            lambda _m: SimpleNamespace(supports_structured_output=False),
        )
        kw_non_strict: dict[str, Any] = {"messages": [{"role": "user", "content": "q"}]}
        oai_struct.configure_schema_kwargs(
            SimpleNamespace(model="m", client=None, thinking_level="none"),
            "deepseek",
            kw_non_strict,
            {"type": "object"},
            False,
        )
        assert kw_non_strict["response_format"] == {"type": "json_object"}
        kw_non_strict_arr: dict[str, Any] = {"messages": [{"role": "user", "content": "q"}]}
        oai_struct.configure_schema_kwargs(
            SimpleNamespace(model="m", client=None, thinking_level="none"),
            "deepseek",
            kw_non_strict_arr,
            {"type": "array"},
            True,
        )

    assert oai_struct.validate_parsed_json_against_schema(None, {}, is_array_schema=False) is not None
    assert oai_struct.validate_parsed_json_against_schema({"items": [1]}, {}, is_array_schema=True) is None
    assert oai_struct.validate_parsed_json_against_schema([1], {}, is_array_schema=True) is None
    assert oai_struct.validate_parsed_json_against_schema({"bad": 1}, {}, is_array_schema=True) is not None
    assert oai_struct.validate_parsed_json_against_schema([1], {}, is_array_schema=False) is not None
    assert (
        oai_struct.validate_parsed_json_against_schema({"a": 1}, {"required": ["b"]}, is_array_schema=False) is not None
    )
    assert oai_struct.validate_parsed_json_against_schema({"b": 1}, {"required": ["b"]}, is_array_schema=False) is None

    rep_prov = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
    rep_prov._save_token_usage = AsyncMock()
    assert (
        await rep_prov._validate_or_repair_structured_content(
            content='```json\n{"a": 1}\n```',
            response_schema={"type": "object"},
            base_kwargs={"messages": []},
            is_array_schema=False,
        )
        == '{"a": 1}'
    )

    rep_prov._create_chat_completion = AsyncMock(return_value=None)
    assert (
        await rep_prov._validate_or_repair_structured_content(
            content="", response_schema={"required": ["a"]}, base_kwargs={"messages": []}, is_array_schema=False
        )
        is None
    )

    rep_prov._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content='{"a": 2}'))])
    )
    assert (
        await rep_prov._validate_or_repair_structured_content(
            content="bad", response_schema={"required": ["a"]}, base_kwargs={"messages": []}, is_array_schema=False
        )
        == '{"a": 2}'
    )

    rep_prov._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="still-bad"))]
        )
    )
    assert (
        await rep_prov._validate_or_repair_structured_content(
            content="bad", response_schema={"required": ["a"]}, base_kwargs={"messages": []}, is_array_schema=False
        )
        is None
    )

    rep_prov._create_chat_completion = AsyncMock(side_effect=RuntimeError("repair err"))
    assert (
        await rep_prov._validate_or_repair_structured_content(
            content="bad", response_schema={"required": ["a"]}, base_kwargs={"messages": []}, is_array_schema=False
        )
        is None
    )

    monkeypatch.setattr("monika.infrastructure.providers.openai.structured.asyncio.sleep", AsyncMock())
    cls_prov = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
    assert await cls_prov.classify_json("p") is None
    cls_prov.client = object()

    cls_prov.generate_content = AsyncMock(side_effect=[None, ""])
    assert await cls_prov.classify_json("p", {"type": "object"}) is None

    cls_prov.generate_content = AsyncMock(side_effect=["<invoke name='x'>", '{"ok": 1}'])
    assert await cls_prov.classify_json("p", system_prompt="sys") == {"ok": 1}

    cls_prov.generate_content = AsyncMock(side_effect=["bad json", "still bad json"])
    assert await cls_prov.classify_json("p") is None

    cls_prov.generate_content = AsyncMock(return_value="x" * 20005 + '{"ok": 2}')
    assert await cls_prov.classify_json("p") == {"ok": 2}

    cls_prov.generate_content = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await cls_prov.classify_json("p")


@pytest.mark.asyncio
async def test_openai_client_completion_flow_chat_and_subproviders(monkeypatch: pytest.MonkeyPatch) -> None:
    # OpenAIProvider init ImportError + set_api_key inside event loop + set_thinking_budget
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "openai", None)
        p_no_pkg = OpenAIProvider("gpt-4o", api_key="k1")
        assert p_no_pkg.client is None

    p = OpenAIProvider("gpt-4o", api_key="k1", base_url="http://127.0.0.1:9000/v1")
    old_c = SimpleNamespace(close=AsyncMock())
    p.client = old_c
    p.set_api_key("k2")
    p.set_thinking_budget(8192)
    await asyncio.sleep(0)
    old_c.close.assert_awaited()

    p.client = SimpleNamespace(close=lambda: asyncio.sleep(10))
    p.set_api_key("k2b")
    for bg_t in list(p._bg_close_tasks):
        bg_t.cancel()
    await asyncio.sleep(0)
    p.client = None
    p.set_api_key("k2c")

    # set_api_key when AsyncOpenAI fails -> logger debug caught
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "openai", None)
        p.set_api_key("k3")

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("monika.core.security.credential_vault.vault.get_secret", lambda *_a: "")
    p_none = OpenAIProvider("gpt-4o", resolve_openai_env_key=True, init_client=True)
    assert p_none.api_key is None

    # _get_provider_name via subclass & OpenAIProvider instances
    p_or = type("CustomOpenRouterSub", (OpenAIProvider,), {})("m", api_key="k", init_client=False)
    assert p_or._get_provider_name() == "openrouter"
    p_ds_name = OpenAIProvider("deepseek-v3", api_key="k", init_client=False)
    assert p_ds_name._get_provider_name() == "deepseek"
    p_url_hint = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
    p_url_hint.client = SimpleNamespace(base_url="https://api.groq.com/openai/v1")
    assert p_url_hint._get_provider_name() == "groq"
    p_url_hint.client = SimpleNamespace(base_url="https://api.openai.com/v1")
    assert p_url_hint._get_provider_name() == "openai"

    p = OpenAIProvider("gpt-4o", api_key="k", init_client=False, session_id="my-session")
    assert p._supports_prompt_cache_key("groq") is False
    p._prompt_cache_key_supported = False
    assert p._supports_prompt_cache_key("openai") is False
    p._prompt_cache_key_supported = True
    p.model = "qwen/qwen3.8-27b"
    assert p._supports_prompt_cache_key("openai") is False
    p.model = "gpt-4o"
    assert p._supports_prompt_cache_key("openai") is True

    # Direct forwarding helpers on OpenAIProvider (client.py:204,207,210)
    assert p._build_stream_config().idle_timeout > 0
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.openai.client.consume_openai_stream", AsyncMock(return_value="stream-res")
        )
        mp.setattr(
            "monika.infrastructure.providers.openai.client.call_chat_completions_with_recovery",
            AsyncMock(return_value="rec-res"),
        )
        assert await p._consume_openai_stream([]) == "stream-res"
        assert await p._call_chat_completions_with_recovery({"messages": []}) == "rec-res"

    # create_chat_completion paths (incl. monika_ prefix session_id, no affinity headers, preset prompt_cache_key, and custom session_id)
    with pytest.raises(RuntimeError):
        await cf.create_chat_completion(p, {})
    p.client = object()
    p._get_session_affinity_headers = lambda: {}
    p.session_id = "monika_existing"
    p.settings = {"llm": {"providers": {"openai": {"streaming": {"enabled": False}}}}}
    p._call_chat_completions_with_recovery = AsyncMock(return_value="non-stream")
    assert await p._create_chat_completion({"messages": []}) == "non-stream"
    assert await p._create_chat_completion({"messages": [], "prompt_cache_key": "preset"}) == "non-stream"

    p._get_session_affinity_headers = lambda: {"x-aff": "1"}
    p.sub_task = "sub"
    p.session_id = "short"
    p.settings = {"llm": {"providers": {"openai": {"streaming": {"enabled": True}}}}}
    p._call_chat_completions_with_recovery = AsyncMock(
        side_effect=[None, SimpleNamespace(choices=[1]), _FakeAsyncStream([]), "raw-obj"]
    )
    p._consume_openai_stream = AsyncMock(return_value="consumed")
    assert await p._create_chat_completion({}) is None
    assert (await p._create_chat_completion({})).choices == [1]
    assert await p._create_chat_completion({}) == "consumed"
    assert await p._create_chat_completion({}) == "raw-obj"

    # generate & generate_content error/recovery paths
    p.client = None
    assert await p.generate("hi") is None
    p.client = object()
    p._save_token_usage = AsyncMock()
    p._create_chat_completion = AsyncMock(return_value=None)
    assert await p.generate("hi", system_prompt=("st", "dyn")) is None
    p._create_chat_completion = AsyncMock(return_value=SimpleNamespace(choices=[], usage=None))
    assert await p.generate("hi") == ""
    p._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content="trunc"))], usage=None
        )
    )
    assert await p.generate("hi") == "trunc"
    p._create_chat_completion = AsyncMock(side_effect=StreamTimeoutError("to"))
    with pytest.raises(StreamTimeoutError):
        await p.generate("hi")

    p._create_chat_completion = AsyncMock(
        side_effect=[RuntimeError("402 prompt tokens limit exceeded"), RuntimeError("402 can only afford 600"), None]
    )
    with pytest.raises(RuntimeError):
        await p.generate("hi")
    assert await p.generate("hi") is None

    p._create_chat_completion = AsyncMock(
        side_effect=[
            RuntimeError("402 can only afford 600"),
            SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="clamped"))],
                usage={"prompt_tokens": 1, "completion_tokens": 1},
            ),
        ]
    )
    assert await p.generate("hi") == "clamped"
    p._create_chat_completion = AsyncMock(side_effect=RuntimeError("other gen err"))
    with pytest.raises(RuntimeError):
        await p.generate("hi")

    p._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"ok": 1}'))], usage=None
        )
    )
    assert await p.generate_content("", "hi", response_schema=None) == '{"ok": 1}'
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) == '{"ok": 1}'
    p._create_chat_completion = AsyncMock(
        side_effect=[
            RuntimeError("400 schema rejected"),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": 2}'))], usage=None),
        ]
    )
    assert (
        await p.generate_content("sys", [{"type": "text", "text": "hi"}], response_schema={"type": "object"})
        == '{"ok": 2}'
    )
    p._create_chat_completion = AsyncMock(
        side_effect=[
            RuntimeError("400 schema rejected"),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": 3}'))], usage=None),
        ]
    )
    assert (
        await p.generate_content("sys", "You MUST return valid JSON already", response_schema={"type": "object"})
        == '{"ok": 3}'
    )
    p._create_chat_completion = AsyncMock(return_value=None)
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) is None
    p._create_chat_completion = AsyncMock(return_value=SimpleNamespace(choices=[], usage=None))
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) is None
    p._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="length", message=SimpleNamespace(content='{"a":1}'))], usage=None
        )
    )
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) == '{"a":1}'
    p._create_chat_completion = AsyncMock(side_effect=StreamTimeoutError("gc to"))
    with pytest.raises(StreamTimeoutError):
        await p.generate_content("sys", "hi", response_schema={"type": "object"})
    p._create_chat_completion = AsyncMock(side_effect=RuntimeError("402 fewer max_tokens"))
    with pytest.raises(RuntimeError):
        await p.generate_content("sys", "hi", response_schema={"type": "object"})
    p._create_chat_completion = AsyncMock(
        side_effect=[RuntimeError("402 can only afford 600"), SimpleNamespace(choices=[], usage=None)]
    )
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) == ""
    p._create_chat_completion = AsyncMock(side_effect=[RuntimeError("unsupported response_format"), None])
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) == ""
    p._create_chat_completion = AsyncMock(
        side_effect=[RuntimeError("400 schema rejected"), SimpleNamespace(choices=[], usage=None)]
    )
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) is None
    p._create_chat_completion = AsyncMock(
        side_effect=[
            RuntimeError("json_schema error"),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": 1}'))], usage=None),
        ]
    )
    assert await p.generate_content("sys", "hi", response_schema={"type": "object"}) == '{"ok": 1}'
    p._create_chat_completion = AsyncMock(side_effect=RuntimeError("fatal 500"))
    with pytest.raises(RuntimeError):
        await p.generate_content("sys", "hi", response_schema={"type": "object"})

    # OpenAIChatComponent normalization & pseudo tool calling
    p_gem = OpenAIProvider("google/gemini-2.5", api_key="k", init_client=False)
    msgs_hetero = [
        "skip-non-dict",
        {
            "role": "assistant",
            "tool_calls": ["bad-tc", {"id": ""}, {"id": "cid1", "function": {"name": "fn1"}}],
            "content": [
                {"type": "tool_use", "id": ""},
                {"type": "tool_use", "id": "tu1", "name": "fn2", "input": {"k": 1}},
                {"type": "thinking", "text": "th"},
                {"type": "thinking", "text": ""},
                {"type": "text", "text": ""},
                {"type": "text", "text": "hi"},
                {"type": "image", "source": "bad"},
                {"type": "image", "source": {"data": ""}},
                {"type": "image_url", "image_url": 123},
                {"type": "unknown"},
            ],
            "thought_signature": "sig",
        },
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "tu2", "name": "fn3", "input": {}},
                {"type": "tool_result", "tool_use_id": "tu2", "name": "fn3", "content": "r2"},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "tu1", "name": "named_t", "content": '"json-scalar"'},
                {"type": "tool_result", "tool_use_id": "tu2", "name": "named_t", "content": '{"ok": 1}'},
                {"type": "image", "source": {"media_type": "image/png", "data": "AA=="}},
                {"type": "image_url", "image_url": {"url": "https://img/a.png"}},
                {"type": "image_url", "image_url": "https://img/b.png"},
                {"type": "text", "text": "ask"},
            ],
        },
        {"role": "user", "content": [{"type": "image_url", "image_url": "https://img/only.png"}]},
        {"role": "tool", "tool_call_id": "cid1", "name": "named_tool", "content": '"plain-scalar"'},
        {"role": "tool", "tool_call_id": "cid2", "name": "named_tool", "content": '{"ok": 2}'},
        {"role": "tool", "tool_call_id": "cid1", "name": "none", "content": "plain-tool"},
        {"role": "assistant", "reasoning_content": "rc", "content": [{"type": "thinking", "thinking": "t"}]},
    ]
    norm_g = p_gem._normalize_messages(msgs_hetero)
    assert any(m.get("role") == "tool" and '"output"' in m["content"] for m in norm_g)
    p._normalize_messages(
        [
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "c"}]},
            {"role": "tool", "tool_call_id": "x", "name": "n", "content": "c"},
        ]
    )

    p_cat = OpenAIProvider(
        "prov:model-x",
        api_key="k",
        init_client=False,
        settings={"llm": {"model_catalog": {"model-x": {"supports_tool_calling": False}}}},
    )
    assert p_cat._supports_native_tool_calling() is False
    p_cat_unk = OpenAIProvider(
        "other-model",
        api_key="k",
        init_client=False,
        settings={"llm": {"model_catalog": {"model-x": {"supports_tool_calling": False}}}},
    )
    assert p_cat_unk._supports_native_tool_calling() is True
    p_cat.supports_tool_calling = True
    assert p_cat._supports_native_tool_calling() is True
    p_cat_unk.settings = None
    assert p_cat_unk._supports_native_tool_calling() is True

    tools_mix = [
        {
            "type": "function",
            "function": {
                "name": "f1",
                "description": "d1",
                "parameters": {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
            },
        },
        {"name": "f2", "description": "d2", "input_schema": {"type": "object", "properties": {}}},
        SimpleNamespace(name="f3", description="d3", parameters={}),
        {"name": ""},
    ]
    grammar = p_cat._format_pseudo_tool_grammar_block(tools_mix, tool_choice="f1")
    assert "Required next tool call: f1" in grammar
    assert "Required next tool call" not in p_cat._format_pseudo_tool_grammar_block(tools_mix, tool_choice="auto")
    conv = p_cat._convert_messages_for_pseudo_tools(
        [
            {"role": "tool", "name": "f1", "tool_call_id": "1", "content": {"ok": 1}},
            {"role": "tool", "name": "f1", "tool_call_id": "2", "content": "text-body"},
            {"role": "assistant", "content": "hi", "tool_calls": [{"function": {"name": "f1", "arguments": "{}"}}]},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": ""}}]},
        ]
    )
    assert "[TOOL RESULT" in conv[0]["content"] and "<tool_call" in conv[2]["content"]

    assert p_cat._attach_pseudo_tool_calls_if_needed(None, tools_mix) is None
    assert p_cat._attach_pseudo_tool_calls_if_needed(SimpleNamespace(choices=[]), tools_mix).choices == []
    assert p_cat._attach_pseudo_tool_calls_if_needed(
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=["existing"]))]),
        tools_mix,
    ).choices[0].message.tool_calls == ["existing"]
    assert (
        p_cat._attach_pseudo_tool_calls_if_needed(
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=None))]), tools_mix
        )
        is not None
    )
    with monkeypatch.context() as mp:
        mp.setattr("monika.domain.ports.llm_hooks.get_pseudo_tool_parser", lambda: None)
        r_plain = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="text", tool_calls=None))])
        assert p_cat._attach_pseudo_tool_calls_if_needed(r_plain, tools_mix) is r_plain

    class _FrozenObj:
        def __init__(self, **kw: Any) -> None:
            object.__setattr__(self, "_d", kw)

        def __getattr__(self, name: str) -> Any:
            return self._d.get(name)

        def __setattr__(self, name: str, val: Any) -> None:
            raise AttributeError("frozen")

    with monkeypatch.context() as mp:
        mp.setattr("monika.domain.ports.llm_hooks.get_pseudo_tool_parser", lambda: lambda _c, _a, _b: [{"name": ""}])
        r_empty_pc = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="<tool_call></tool_call>", tool_calls=None))]
        )
        assert p_cat._attach_pseudo_tool_calls_if_needed(r_empty_pc, tools_mix) is r_empty_pc

        mp.setattr(
            "monika.domain.ports.llm_hooks.get_pseudo_tool_parser",
            lambda: lambda _c, _a, _b: [{"id": "pc1", "name": "f1", "input": {"k": 1}}],
        )
        fr = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=_FrozenObj(
                        role="assistant", content='<tool_call name="f1">{"k":1}</tool_call>', tool_calls=None
                    ),
                    finish_reason="stop",
                    index=0,
                )
            ],
            usage=None,
            model="m",
        )
        rebuilt = p_cat._attach_pseudo_tool_calls_if_needed(fr, tools_mix)
        assert rebuilt.choices[0].message.tool_calls[0].function.name == "f1"

        mut_r = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='<tool_call name="f1">{}</tool_call>', tool_calls=None),
                    finish_reason="stop",
                )
            ]
        )
        assert p_cat._attach_pseudo_tool_calls_if_needed(mut_r, tools_mix).choices[0].finish_reason == "tool_calls"
        mut_no_fr = SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content='<tool_call name="f1">{}</tool_call>', tool_calls=None))
            ]
        )
        assert (
            p_cat._attach_pseudo_tool_calls_if_needed(mut_no_fr, tools_mix)
            .choices[0]
            .message.tool_calls[0]
            .function.name
            == "f1"
        )

    p_no_c = OpenAIProvider("gpt-4o", api_key="k", init_client=False)
    with pytest.raises(Exception, match="not initialized"):
        await p_no_c.run_tool_agent([], [], "sys")

    p_or_qwen = OpenAIProvider("qwen-3", api_key="k", provider_name="openrouter", init_client=False)
    p_or_qwen.client = SimpleNamespace(base_url="https://openrouter.ai/api/v1")
    p_or_qwen.supports_tool_calling = False
    p_or_qwen._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=None))]
        )
    )
    sp_obj = SimpleNamespace(compile_stable_system=lambda: "stable", tier3_volatile="vol")
    await p_or_qwen.run_tool_agent([{"role": "assistant", "content": "hi"}], tools_mix, sp_obj, tool_choice="f1")
    p_or_qwen.supports_tool_calling = True
    await p_or_qwen.run_tool_agent(
        [{"role": "user", "content": [{"type": "image_url", "image_url": "https://x/img.png"}]}],
        tools_mix,
        ("st", "dy"),
        tool_choice="auto",
    )
    await p_or_qwen.run_tool_agent(
        [{"role": "user", "content": "<context_snapshot>already</context_snapshot>"}],
        tools_mix,
        ("", "dy"),
        tool_choice=None,
    )
    p.client = SimpleNamespace(base_url="https://api.openai.com/v1")
    p._create_chat_completion = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="done", tool_calls=None))]
        )
    )
    await p.run_tool_agent(
        [{"role": "user", "content": "u"}],
        tools_mix,
        "sys",
        tool_choice={"type": "function", "function": {"name": "f1"}},
    )
    await p_or_qwen.run_tool_agent(
        [{"role": "user", "content": {"raw": 1}}],
        tools_mix,
        ("st", "dy"),
        tool_choice="f1",
    )
    await p_or_qwen.run_tool_agent(
        [{"role": "user", "content": "plain user"}],
        tools_mix,
        ("st", "dy"),
        tool_choice="auto",
    )
    p._normalize_messages([{"role": "user", "content": [{"type": "text", "text": "only-txt"}]}])
    await p.run_tool_agent([{"role": "user", "content": "u"}], tools_mix, "sys", tool_choice=123)

    # Subproviders: DeepSeek, ZAI, Ollama, Groq, NineRouter
    for _ek in (
        "DEEPSEEK_API_KEY",
        "ZAI_API_KEY",
        "GLM_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "NINE_ROUTER_API_KEY",
        "NINEROUTER_API_KEY",
        "OLLAMA_API_KEY",
        "OLLAMA_BASE_URL",
    ):
        monkeypatch.delenv(_ek, raising=False)
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "openai", None)
        assert DeepSeekProvider("deepseek/deepseek-chat", api_key="k").client is None
        assert ZAIProvider("z-ai/glm-5:free", api_key="k").client is None
        assert OllamaProvider("ollama-m", base_url="http://localhost:11434").client is None
    assert DeepSeekProvider("deepseek-chat", api_key="", settings={}).client is None
    ds = DeepSeekProvider("deepseek-chat", api_key="k")
    assert ds.get_session_affinity_headers("s1", is_compaction=True) == {
        "x-monika-session-id": "s1",
        "x-monika-compact": "1",
    }
    assert ds.get_session_affinity_headers() == {}

    zai_empty = ZAIProvider("glm-5", api_key="", settings={})
    assert zai_empty.client is None
    zai_ok = ZAIProvider("glm-5", api_key="k", thinking_level="high")
    kw_z: dict[str, Any] = {}
    zai_ok._apply_reasoning_params(kw_z)
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.capabilities.map_effort_for_model", lambda *_a, **_kw: "")
        zai_ok._apply_reasoning_params(kw_z)
    zai_ok._apply_reasoning_params(kw_z, thinking_level_override="off")
    zai_ok._apply_reasoning_params(kw_z, thinking_level_override="none")
    assert kw_z["extra_body"]["thinking"] is False

    ol = OllamaProvider(model="llama3", api_key="ok", base_url="http://localhost:11434/v1")
    kw_ol2: dict[str, Any] = {"extra_body": {"keep_alive": "5m"}}
    ol._apply_reasoning_params(kw_ol2)
    assert kw_ol2["extra_body"]["keep_alive"] == "5m"
    kw_ol3: dict[str, Any] = {"extra_body": {}}
    ol._apply_reasoning_params(kw_ol3)
    assert kw_ol3["extra_body"]["keep_alive"] == "1h"

    # GroqProvider
    try:
        gp_mod.GroqProvider._key_cooldowns.clear()
        gp_mod.GroqProvider._client_pool.clear()
        g0 = gp_mod.GroqProvider("llama-3", api_key="", settings={}, groq_api_keys="")
        g0._api_keys = []
        assert g0._get_api_key() is None
        with pytest.raises(APIStatusError):
            await g0.generate("p")
        with pytest.raises(APIStatusError):
            await g0.classify_json("p")
        with pytest.raises(RuntimeError):
            await g0.run_tool_agent([], [], "s")

        g = gp_mod.GroqProvider("llama-3", api_key="gk1", settings={})
        g.set_api_key("gk1")
        g.set_api_key("gk2")
        assert g._get_client_for_key("") is None
        assert g._make_client("gk2") is not None
        with monkeypatch.context() as mp:
            mp.setitem(sys.modules, "openai", None)
            assert g._make_client("gk_new") is None

        gp_mod.GroqProvider._handle_rate_limit_error("k", RuntimeError("503 overloaded"))
        gp_mod.GroqProvider._handle_rate_limit_error("k", RuntimeError("requests per day exhausted"))
        gp_mod.GroqProvider._handle_rate_limit_error("k", RuntimeError("429 try again in 5.0s"))
        gp_mod.GroqProvider._handle_rate_limit_error("k", RuntimeError("429 try again in ..s"))

        gp_mod.GroqProvider._key_cooldowns["gk1"] = time.time() + 100
        gp_mod.GroqProvider._key_cooldowns["gk2"] = time.time() + 100
        with pytest.raises(RateLimitError):
            await g.generate("p")
        with pytest.raises(RateLimitError):
            await g.classify_json("p")
        with pytest.raises(RuntimeError):
            await g.run_tool_agent([], [], "s")
        gp_mod.GroqProvider._key_cooldowns.clear()

        with monkeypatch.context() as mp:
            mp.setattr(type(gp_mod._groq_limiter), "try_acquire", AsyncMock(return_value=False))
            with pytest.raises(RateLimitError):
                await g.generate("p")
            with pytest.raises(RateLimitError):
                await g.classify_json("p")
            with pytest.raises(RuntimeError):
                await g.run_tool_agent([], [], "s")

        with monkeypatch.context() as mp:
            mp.setattr(type(gp_mod._groq_limiter), "try_acquire", AsyncMock(return_value=True))
            mp.setattr(g, "_get_client_for_key", lambda _k: None)
            with pytest.raises(APIStatusError):
                await g.generate("p")
            with pytest.raises(APIStatusError):
                await g.classify_json("p")
            with pytest.raises(RuntimeError):
                await g.run_tool_agent([], [], "s")

        with monkeypatch.context() as mp:
            mp.setattr(type(gp_mod._groq_limiter), "try_acquire", AsyncMock(return_value=True))
            mp.setattr(OpenAIProvider, "generate", AsyncMock(side_effect=RuntimeError("429 limit")))
            with pytest.raises(RateLimitError):
                await g.generate("p")
            gp_mod.GroqProvider._key_cooldowns.clear()
            mp.setattr(OpenAIProvider, "generate", AsyncMock(side_effect=ValueError("bad")))
            with pytest.raises(ValueError):
                await g.generate("p")

            gp_mod.GroqProvider._key_cooldowns.clear()
            mp.setattr(OpenAIProvider, "classify_json", AsyncMock(side_effect=RuntimeError("429 limit")))
            with pytest.raises(RateLimitError):
                await g.classify_json("p")
            gp_mod.GroqProvider._key_cooldowns.clear()
            mp.setattr(OpenAIProvider, "classify_json", AsyncMock(side_effect=ValueError("bad")))
            with pytest.raises(ValueError):
                await g.classify_json("p")

            gp_mod.GroqProvider._key_cooldowns.clear()
            mp.setattr(OpenAIProvider, "run_tool_agent", AsyncMock(side_effect=RuntimeError("429 limit")))
            with pytest.raises(RuntimeError):
                await g.run_tool_agent([], [], "s")
            gp_mod.GroqProvider._key_cooldowns.clear()
            mp.setattr(OpenAIProvider, "run_tool_agent", AsyncMock(side_effect=ValueError("bad")))
            with pytest.raises(ValueError):
                await g.run_tool_agent([], [], "s")
    finally:
        gp_mod.GroqProvider._key_cooldowns.clear()
        gp_mod.GroqProvider._client_pool.clear()

    # NineRouterProvider
    try:
        nr_mod.NineRouterProvider._client_pool.clear()
        assert nr_mod.normalize_9router_model_name("") == ""
        assert nr_mod.normalize_9router_model_name("9r/deepseek-r1") == nr_mod.normalize_9router_model_name(
            "deepseek-r1"
        )
        assert nr_mod.normalize_9router_model_name("9router/cx/gpt-6-astra") == "cx/gpt-6-astra"
        assert nr_mod.normalize_9router_model_name("CX/GPT-6-ASTRA") == "cx/gpt-6-astra"

        with monkeypatch.context() as mp:
            mp.setitem(sys.modules, "openai", None)
            nr_nopkg = nr_mod.NineRouterProvider("9router/gpt-4o", api_key="k")
            assert nr_nopkg.client is None

        nr = nr_mod.NineRouterProvider("9router/gpt-4o", api_key="k")
        assert nr._get_provider_name() == "9router"
        assert nr._get_client("k", nr.base_url) is nr.client
        assert nr.is_model_free(next(iter(nr_mod.get_9router_free_model_ids()))) is True
        assert nr.is_model_free("custom-m:free") is True
        nr.client = None
        assert await nr.fetch_available_models() == []
        nr.client = SimpleNamespace(
            models=SimpleNamespace(
                list=AsyncMock(
                    return_value=SimpleNamespace(
                        data=[SimpleNamespace(id="", owned_by="x"), SimpleNamespace(id="free/m", owned_by="o")]
                    )
                )
            )
        )
        assert len(await nr.fetch_available_models()) == 1
        nr.client = SimpleNamespace(models=SimpleNamespace(list=AsyncMock(side_effect=RuntimeError("list fail"))))
        assert await nr.fetch_available_models() == []

        with monkeypatch.context() as mp:
            from contextlib import nullcontext

            mp.setattr("socket.create_connection", lambda *_a, **_kw: nullcontext())
            assert nr_mod.NineRouterProvider.is_alive() is True
            assert nr_mod.NineRouterProvider.ensure_running() is True
            assert await nr_mod.async_try_auto_spawn_9router() is True
            mp.setattr("socket.create_connection", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("refused")))
            assert nr_mod.is_9router_alive() is False

        with monkeypatch.context() as mp:
            import os

            seen_nr_kwargs: list[dict[str, object]] = []
            mp.setattr("shutil.which", lambda name: "/usr/bin/9router" if name == "9router" else None)
            mp.setattr("subprocess.Popen", lambda *_a, **kw: seen_nr_kwargs.append(dict(kw)))
            assert nr_mod._spawn_9router_process() is True
            if os.name == "nt":
                nr_flags = seen_nr_kwargs[-1]["creationflags"]
                assert isinstance(nr_flags, int)
                assert nr_flags & 0x08000000
                assert nr_flags & 0x00000200
                assert not (nr_flags & 0x00000008)
            mp.setattr(
                "shutil.which",
                lambda name: "/usr/bin/npx.cmd" if name == "npx.cmd" else ("/usr/bin/npx" if name == "npx" else None),
            )
            assert nr_mod._spawn_9router_process() is True
            mp.setattr("shutil.which", lambda name: "/usr/bin/npx" if name == "npx" else None)
            mp.setattr(nr_mod, "os", SimpleNamespace(name="posix"))
            assert nr_mod._spawn_9router_process() is True
            mp.setattr("shutil.which", lambda _name: None)
            assert nr_mod._spawn_9router_process() is False
            mp.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: False)
            mp.setattr(nr_mod, "_spawn_9router_process", lambda: False)
            assert nr_mod.try_auto_spawn_9router(wait_seconds=0.1) is False
            assert await nr_mod.NineRouterProvider.async_ensure_running(wait_seconds=0.1) is False

            with monkeypatch.context() as mp_ev:
                mp_ev.setattr("threading.Event.wait", lambda *_a, **_kw: None)
                alive_seq = iter([False, True])
                mp_ev.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: next(alive_seq, True))
                mp_ev.setattr(nr_mod, "_spawn_9router_process", lambda: True)
                assert nr_mod.try_auto_spawn_9router(wait_seconds=0.5) is True

                mp_ev.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: False)
                mono_sync = iter([0.0, 0.1, 1.0])
                mp_ev.setattr(nr_mod, "time", SimpleNamespace(time=time.time, monotonic=lambda: next(mono_sync, 1.0)))
                assert nr_mod.try_auto_spawn_9router(wait_seconds=0.5) is False

            mp.setattr(nr_mod, "_spawn_9router_process", lambda: True)

            alive_seq2 = iter([False, False, True])
            mp.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: next(alive_seq2, False))
            mp.setattr("monika.infrastructure.providers.nine_router_provider.asyncio.sleep", AsyncMock())
            mp.setattr(nr_mod, "time", SimpleNamespace(time=time.time, monotonic=lambda: 0.0))
            assert await nr_mod.async_try_auto_spawn_9router(wait_seconds=0.2) is True

            mp.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: False)
            mono_async = iter([0.0, 0.5])
            mp.setattr(nr_mod, "time", SimpleNamespace(time=time.time, monotonic=lambda: next(mono_async, 0.5)))
            assert await nr_mod.async_try_auto_spawn_9router(wait_seconds=0.2) is False

            mp.setattr(nr_mod, "is_9router_alive", lambda *_a, **_kw: False)
            mp.setattr(nr_mod, "_spawn_9router_process", lambda: (_ for _ in ()).throw(RuntimeError("spawn err")))
            assert nr_mod.try_auto_spawn_9router(wait_seconds=0.1) is False
            assert await nr_mod.async_try_auto_spawn_9router(wait_seconds=0.1) is False
    finally:
        nr_mod.NineRouterProvider._client_pool.clear()


@pytest.mark.asyncio
async def test_openai_run_tool_agent_and_completions_sanitizer_real_sdk_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify real AsyncOpenAI.chat.completions.create never receives prefix_hash or internal kwargs."""
    import json
    from unittest.mock import patch

    import httpx
    from openai._client import AsyncOpenAI as RealAsyncOpenAI

    from monika.infrastructure.providers.antigravity_provider import AntigravityProvider

    captured_bodies: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        if body.get("stream"):
            chunk1 = {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": None}],
            }
            chunk2 = {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            }
            sse = f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1700000000,
                "model": body.get("model", "gemini-4-neon"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )

    settings_non_stream = {
        "llm": {
            "providers": {
                "antigravity": {"enabled": True, "streaming": False},
                "openai": {"enabled": True, "streaming": False},
            }
        }
    }
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))
    try:
        ag = AntigravityProvider(
            model="gemini-4-neon-antigravity",
            api_key="antigravity_local_token",
            settings=settings_non_stream,
            role="debate_judge",
        )
        ag.client = RealAsyncOpenAI(
            api_key="antigravity_local_token",
            base_url="http://127.0.0.1:41999/v1",
            http_client=http_client,
            max_retries=0,
        )
        res_ag = await ag.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            prefix_hash="sha_test_1234",
            sub_task="judge_step",
            task_role="debate_judge",
        )
        assert res_ag.choices[0].message.content == "ok"

        oai = OpenAIProvider(model="gpt-4o", api_key="sk-test", settings=settings_non_stream)
        oai.client = RealAsyncOpenAI(
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
            http_client=http_client,
            max_retries=0,
        )
        res_oai = await oai.run_tool_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            system_prompt="sys",
            prefix_hash="sha_test_5678",
            sub_task="s1",
            task_role="debate_judge",
        )
        assert res_oai.choices[0].message.content == "ok"

        # Direct _create_chat_completion with polluted kwargs must still be sanitized
        res_direct = await oai._create_chat_completion(
            {
                "model": "gpt-4o",
                "messages": [{"role": "user", "content": "hi"}],
                "prefix_hash": "leak",
                "sub_task": "leak_sub",
                "task_role": "leak_role",
                "unexpected_non_sdk_arg": 42,
            }
        )
        assert res_direct.choices[0].message.content == "ok"
    finally:
        await http_client.aclose()

    assert len(captured_bodies) == 3
    for body in captured_bodies:
        assert "prefix_hash" not in body
        assert "sub_task" not in body
        assert "task_role" not in body
        assert "unexpected_non_sdk_arg" not in body

    # Cover _sanitize_completions_kwargs branches: strict signature (with/without drops) and signature error
    async def _strict_create(model: str, messages: list[Any]) -> str:
        return f"{model}:{len(messages)}"

    cleaned_drop = sr._sanitize_completions_kwargs(
        _strict_create, {"model": "m", "messages": [], "prefix_hash": "p", "extra_unknown": 1}
    )
    assert cleaned_drop == {"model": "m", "messages": []}

    cleaned_exact = sr._sanitize_completions_kwargs(_strict_create, {"model": "m", "messages": []})
    assert cleaned_exact == {"model": "m", "messages": []}

    with patch("monika.infrastructure.providers.openai.stream_recovery.inspect.signature", side_effect=ValueError("x")):
        cleaned_err = sr._sanitize_completions_kwargs(
            _strict_create, {"model": "m", "prefix_hash": "p", "keep_other": 2}
        )
    assert cleaned_err == {"model": "m", "keep_other": 2}
