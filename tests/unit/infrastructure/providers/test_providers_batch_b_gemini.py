"""Unit coverage for Wave 3E Batch B2: gemini/* and gemini_protocol.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import (
    StreamResult,
    StreamTimeoutError,
)
from monika.infrastructure.providers import gemini_protocol as gp
from monika.infrastructure.providers import gemini_provider as gp_facade
from monika.infrastructure.providers.gemini import auth_cooldown as ac
from monika.infrastructure.providers.gemini import request_builder as rb
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini.tool_transport import (
    _json_response_to_mock,
    _stream_result_to_mock,
    execute_tool_agent_loop,
)
from monika.infrastructure.providers.gemini.transport import (
    _build_recovery_payload,
    _extract_text_from_parts,
    _record_gemini_usage,
    execute_generate_loop,
)


def test_gemini_protocol_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    res = StreamResult()
    parser_fn: Any = gp._gemini_stream_parser
    sanitize_fn: Any = gp._sanitize_schema_for_gemini
    assert parser_fn("not-dict", res) is False
    assert parser_fn({"usageMetadata": {"promptTokenCount": 5}}, res) is False
    assert (
        parser_fn(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "t0"},
                                {"thought": True, "text": "t1", "thoughtSignature": "ts1"},
                                {"thought": True, "text": "t2", "thoughtSignature": "ts_second"},
                                {"text": "ans"},
                                {"inlineData": {"mimeType": "image/png", "data": "AA=="}},
                                {"functionCall": {"name": "fn", "args": {"a": 1}}, "thoughtSignature": "ts2"},
                            ]
                        }
                    }
                ]
            },
            res,
        )
        is False
    )
    assert (
        res.thinking_text == "t0t1t2"
        and getattr(res, "thought_signature", None) == "ts1"
        and res.text == "ans"
        and res.tool_calls[0]["thoughtSignature"] == "ts2"
    )
    assert parser_fn({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}, res) is True

    assert sanitize_fn("not-dict") == "not-dict"
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.providers.schema_normalizer.inline_json_refs", lambda _x: "raw-non-dict")
        assert sanitize_fn({"type": "string"}) == "raw-non-dict"

    s_allof = sanitize_fn(
        {
            "$schema": "x",
            "additionalProperties": False,
            "allOf": ["skip-str", {"properties": {"a": {"type": "string"}}, "required": ["a"]}],
            "allOf_empty": {"allOf": [{}]},
            "anyOf_one": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "anyOf_nonnull": {"anyOf": [{"type": "string"}]},
            "anyOf_only_null": {"anyOf": [{"type": "null"}]},
            "anyOf_ints": {"anyOf": [{"type": "integer"}, {"type": "integer"}], "description": "ints"},
            "anyOf_nums": {"anyOf": [{"type": "integer"}, {"type": "number"}]},
            "anyOf_mixed": {"anyOf": [{"type": "string"}, {"type": "object"}, {"type": "null"}]},
            "type_list_null": {"type": ["boolean", "null"]},
            "type_list_nonnull": {"type": ["integer", "string"]},
            "enum_typed": {"type": "integer", "enum": [1, 2]},
            "enum_untyped": {"enum": ["a", "b"]},
            "arr_bare": {"type": "array"},
        }
    )
    assert s_allof["type"] == "OBJECT" and s_allof["arr_bare"]["items"] == {"type": "STRING"}
    assert s_allof["allOf_empty"] == {"type": "OBJECT"}
    assert s_allof["anyOf_one"]["nullable"] is True
    assert s_allof["anyOf_nonnull"] == {"type": "STRING"}
    assert s_allof["anyOf_ints"]["type"] == "INTEGER"
    assert s_allof["anyOf_nums"]["type"] == "NUMBER"
    assert s_allof["anyOf_mixed"]["type"] == "STRING"
    assert s_allof["type_list_null"]["nullable"] is True
    assert s_allof["type_list_nonnull"] == {"type": "INTEGER"}
    assert s_allof["enum_typed"]["type"] == "STRING" and s_allof["enum_untyped"]["enum"] == ["a", "b"]

    assert gp._check_gemini_block("bad") == "invalid_response_format"
    assert gp._check_gemini_block({"promptFeedback": {"blockReason": "SAFETY"}}) == "prompt_blocked:SAFETY"
    assert gp._check_gemini_block({"candidates": []}) == "empty_candidates"
    assert gp._check_gemini_block({"candidates": [{"finishReason": "SAFETY"}]}) == "candidate_blocked:SAFETY"
    assert gp._check_gemini_block({"candidates": [{"finishReason": "STOP"}]}) is None


def test_gemini_auth_cooldown_and_request_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    GeminiProvider.clear_cooldowns()
    try:
        clock = {"now": 1000.0}
        monkeypatch.setattr("monika.infrastructure.providers.gemini.auth_cooldown.time.time", lambda: clock["now"])
        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached", lambda: False
        )

        p = GeminiProvider("gemini-2.5-flash", free_api_keys=["fk1", "fk2"], api_key="fb-key", settings={})
        p.paid_api_key = "pk1"
        assert ac.is_key_cooling(p, None, 1000.0) is False
        assert ac.is_paid_key(p, None) is False
        assert ac.is_paid_key(p, "pk1") is True
        assert ac.is_paid_key(p, "other") is False

        # Expiry pruning across ALL, model-scoped (emptying + retaining _cooling_models), and global buckets
        GeminiProvider._key_cooldowns[("ALL", "fk1")] = 900.0
        GeminiProvider._key_cooldowns[(p.canonical_model, "fk1")] = 900.0
        GeminiProvider._cooling_models.pop("fk1", None)
        GeminiProvider._key_cooldowns["fk1"] = 900.0
        assert ac.is_key_cooling(p, "fk1", 1000.0) is False

        GeminiProvider._key_cooldowns[(p.canonical_model, "fk1")] = 900.0
        GeminiProvider._cooling_models["fk1"] = {p.canonical_model, "other-model"}
        assert ac.is_key_cooling(p, "fk1", 1000.0) is False
        assert GeminiProvider._cooling_models["fk1"] == {"other-model"}

        GeminiProvider._key_cooldowns[(p.canonical_model, "fk1")] = 900.0
        GeminiProvider._cooling_models["fk1"] = {p.canonical_model}
        assert ac.is_key_cooling(p, "fk1", 1000.0) is False
        assert "fk1" not in GeminiProvider._cooling_models

        GeminiProvider._key_cooldowns[("ALL", "fk1")] = 1100.0
        assert ac.is_key_cooling(p, "fk1", 1000.0) is True
        GeminiProvider.clear_cooldowns()

        GeminiProvider._key_cooldowns["fk1"] = 1100.0
        GeminiProvider._cooling_models["fk1"] = {"other-model"}
        assert ac.is_key_cooling(p, "fk1", 1000.0) is False
        GeminiProvider.clear_cooldowns()

        p_paid = GeminiProvider("gemini-2.5-pro", free_api_keys=["fk1", "fk2"], api_key="pk1", settings={})
        p_paid.paid_api_key = "pk1"
        assert ac.get_api_key(p_paid) == "pk1"
        GeminiProvider._key_cooldowns["pk1"] = 1200.0
        assert ac.get_api_key(p_paid) == "fk1"

        # Sticky selection iterating all cooling free keys -> fallback to self.api_key / min-cooldown
        GeminiProvider.clear_cooldowns()
        GeminiProvider._key_index = 0
        GeminiProvider._key_cooldowns[("ALL", "fk1")] = 1200.0
        GeminiProvider._key_cooldowns[("ALL", "fk2")] = 1300.0
        assert ac.get_api_key(p, sticky=True) == "fb-key"
        GeminiProvider.clear_cooldowns()

        # Non-sticky fresh instance with empty free pool hits line 127
        p_fresh_fb = GeminiProvider("gemini-2.5-flash", free_api_keys=[], api_key="fb-fresh", settings={})
        assert ac.get_api_key(p_fresh_fb, sticky=False) == "fb-fresh"

        p_paid_fallback = GeminiProvider("gemini-2.5-pro", free_api_keys=[], api_key="pk1", settings={})
        p_paid_fallback.paid_api_key = "pk1"
        GeminiProvider._key_cooldowns["pk1"] = 0.0
        assert ac.get_api_key(p_paid_fallback) == "pk1"

        p_nokeys = GeminiProvider("gemini-2.5-pro", free_api_keys=[], api_key="fb1", settings={})
        p_nokeys.paid_api_key = "pk1"
        GeminiProvider._key_cooldowns["pk1"] = 1200.0
        assert ac.get_api_key(p_nokeys, sticky=True) == "fb1"
        assert ac.get_api_key(p_nokeys, sticky=False) == "fb1"
        GeminiProvider._key_cooldowns["fb1"] = 1200.0
        assert ac.get_api_key(p_nokeys) == "fb1"
        p_nokeys_free = GeminiProvider("gemini-2.5-flash", free_api_keys=[], api_key="pk1", settings={})
        p_nokeys_free.paid_api_key = "pk1"
        assert ac.get_api_key(p_nokeys_free) is None

        p_all_cool = GeminiProvider("gemini-2.5-flash", free_api_keys=["fk1", "fk2"], settings={})
        GeminiProvider.clear_cooldowns()
        GeminiProvider._key_cooldowns[("ALL", "fk1")] = 1500.0
        GeminiProvider._key_cooldowns[(p_all_cool.canonical_model, "fk2")] = 1200.0
        GeminiProvider._cooling_models["fk2"] = {p_all_cool.canonical_model}
        assert ac.get_api_key(p_all_cool) == "fk2"

        GeminiProvider.clear_cooldowns()
        GeminiProvider._key_cooldowns["fk1"] = 1500.0
        GeminiProvider._cooling_models["fk1"] = {p_all_cool.canonical_model}
        GeminiProvider._key_cooldowns[("ALL", "fk2")] = 1200.0
        assert ac.get_api_key(p_all_cool) == "fk2"

        monkeypatch.setattr(
            "monika.infrastructure.database.cost_tracker.CostTracker.is_budget_paused_cached",
            lambda: (_ for _ in ()).throw(RuntimeError("db off")),
        )
        assert ac.get_api_key(p_paid) is None

        assert ac.is_transient_error(SimpleNamespace(status=400, body="bad")) is False
        assert ac.is_transient_error(SimpleNamespace(status=503, body="")) is True
        assert ac.is_transient_error(RuntimeError("high demand")) is True

        # handle_rate_limit_error including ValueError branches (..s) and RPD canon without retryDelay
        ac.handle_rate_limit_error(
            GeminiProvider, "k1", RateLimitError("requests per day retry_delay", retry_after=10.0), model_name=""
        )
        ac.handle_rate_limit_error(
            GeminiProvider, "k2", RuntimeError('daily limit "retryDelay": "5s"'), model_name="gemini-2.5-flash"
        )
        ac.handle_rate_limit_error(
            GeminiProvider, "k2b", RuntimeError('daily limit "retryDelay": "..s"'), model_name="gemini-2.5-flash"
        )
        ac.handle_rate_limit_error(GeminiProvider, "k3", RuntimeError("per day quota"), model_name="")
        ac.handle_rate_limit_error(GeminiProvider, "k3b", RuntimeError("per day quota"), model_name="gemini-2.5-flash")
        ac.handle_rate_limit_error(
            GeminiProvider, "k4", RateLimitError("503 overload", retry_after=8.0), model_name="gemini-2.5-flash"
        )
        ac.handle_rate_limit_error(GeminiProvider, "k5", RuntimeError('rate limit "retryDelay": "4s"'), model_name="")
        ac.handle_rate_limit_error(GeminiProvider, "k5b", RuntimeError('rate limit "retryDelay": "..s"'), model_name="")
        ac.handle_rate_limit_error(
            GeminiProvider, "k6", RuntimeError("429 try again in 7s"), model_name="gemini-2.5-flash"
        )
        ac.handle_rate_limit_error(
            GeminiProvider, "k6b", RuntimeError("429 try again in ..s"), model_name="gemini-2.5-flash"
        )
        ac.handle_rate_limit_error(GeminiProvider, "k7", RuntimeError("503 unavailable"), model_name="")
        ac.handle_rate_limit_error(GeminiProvider, "k8", RuntimeError("429 burst"), model_name="")

        assert ac.build_stream_config(None, "high").idle_timeout == 240.0
        assert ac.build_stream_config(None, "none").idle_timeout == 120.0

        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.llm.adaptive_thinking.QuantizedThinkingAllocator.quantize",
                lambda *_a: (_ for _ in ()).throw(RuntimeError("no quant")),
            )
            ac.set_thinking_budget_and_level(p, 5000)
            assert p.thinking_level == "medium"
        for b, exp in ((28000, "max"), (16000, "xhigh"), (8192, "high"), (4096, "medium"), (1024, "low"), (0, "none")):
            ac.set_thinking_budget_and_level(p, b)
            assert p.thinking_level == exp

        # Request builder branches (v1.5 no thinking, 2.5 thinking, 3.x/4.x, generate payload, wire conversions, tool_choice)
        p_old = GeminiProvider("gemini-1.5-pro", free_api_keys=["fk1"], thinking_level="none", settings={})
        p_old.resolved_model = "gemini-1.5-pro"
        assert rb.build_thinking_config(p_old) is None

        p_25 = GeminiProvider("gemini-2.5-pro", free_api_keys=["fk1"], thinking_level="high", settings={})
        p_25.resolved_model = "gemini-2.5-pro"
        p_25.set_thinking_budget(8192)
        assert rb.build_thinking_config(p_25, eff_max_tokens=4096)["thinkingBudget"] < 8192
        assert rb.build_thinking_config(p_25, thinking_level_override="none") == {"thinkingBudget": 0}
        assert rb.build_thinking_config(p_25, thinking_budget_override=2048) == {"thinkingBudget": 2048}

        p_38 = GeminiProvider("gemini-3.8-flash", free_api_keys=["fk1"], thinking_level="none", settings={})
        p_38.resolved_model = "gemini-3.8-flash"
        assert rb.build_thinking_config(p_38) is None
        p_30 = GeminiProvider("gemini-3.0-flash", free_api_keys=["fk1"], thinking_level="none", settings={})
        p_30.resolved_model = "gemini-3.0-flash"
        assert rb.build_thinking_config(p_30) == {"thinkingLevel": "MINIMAL"}
        assert rb.build_thinking_config(p_30, thinking_level_override="HIGH") == {"thinkingLevel": "HIGH"}
        p_30.thinking_level = "high"
        p_30.resolved_thinking_level = "HIGH"
        assert rb.build_thinking_config(p_30) == {"thinkingLevel": "HIGH"}

        payload_gen, _ = rb.build_generate_payload(p, "prompt", ("static", "dynamic"), None, 2048, {"type": "object"})
        assert "responseSchema" in payload_gen["generationConfig"]
        payload_gen_no_sys, _ = rb.build_generate_payload(p_old, "prompt", "", 0.2, None, None)
        assert (
            "systemInstruction" not in payload_gen_no_sys
            and "thinkingConfig" not in payload_gen_no_sys["generationConfig"]
        )

        assert rb._parse_tool_response_payload("not-json") == {"result": "not-json"}
        assert rb._parse_tool_response_payload({"ok": 1}) == {"ok": 1}
        assert rb._parse_tool_response_payload(42) == {"result": "42"}
        assert rb._encode_thought_signature(b"ab") == "YWI="
        assert rb._encode_thought_signature("YWI=") == "YWI="
        assert rb._encode_thought_signature("not b64!!") == "bm90IGI2NCEh"

        msgs = [
            {
                "role": "assistant",
                "content": "pre",
                "tool_calls": [
                    {"id": "native_sig", "function": {"name": "fn1", "arguments": "{bad"}},
                    {
                        "id": "call_open",
                        "function": {"name": "fn_ok", "arguments": '{"a": 1}'},
                        "thoughtSignature": "ts-ex",
                    },
                    {"function": {"name": "fn_no_id", "arguments": {"b": 2}}},
                ],
            },
            {"role": "tool", "tool_call_id": "native_sig", "content": '{"x": 1}'},
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "tu_native", "name": "fn2", "input": {"k": 1}},
                    {"type": "tool_use", "id": "", "name": "fn_noid", "input": {}},
                    {"type": "tool_use", "id": "toolu_anth", "name": "fn3", "input": {}},
                    {"type": "thinking", "thinking": "", "text": "", "signature": ""},
                    {"type": "thinking", "text": "t2_nosig"},
                    {"type": "thinking", "text": "t2", "thoughtSignature": "ts3"},
                    {"type": "text", "text": "body"},
                    {"type": "image", "source": {}},
                    {"type": "image", "source": {"media_type": "image/png", "data": "abc"}},
                    {"type": "image_url", "image_url": {"url": "https://ignored.example/x.png"}},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"}},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,xyz"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "tu_native", "content": "done"},
                    {"type": "tool_result", "tool_use_id": None, "content": "noid"},
                    SimpleNamespace(type="text", text="user-obj"),
                    SimpleNamespace(type="unknown"),
                ],
            },
            {"role": "user", "content": "merged-user"},
            {"role": "user", "content": None},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c_emp", "function": {"name": "fn_e", "arguments": {}}}],
            },
        ]
        built_c = rb.messages_to_gemini_contents(msgs, "dyn-note")
        assert any("dyn-note" in str(pt) for c in built_c for pt in c.get("parts", []))
        assert rb.messages_to_gemini_contents(
            [{"role": "user", "content": [{"type": "thinking", "thinking": "th"}]}], "dyn"
        )[-1]["parts"][-1] == {"text": "dyn"}
        assert rb.messages_to_gemini_contents(
            [{"role": "assistant", "content": [SimpleNamespace(text="obj", thought=False)]}], "d2"
        )[-1]["parts"][-1] == {"text": "d2"}
        assert rb.messages_to_gemini_contents(
            [{"role": "user", "content": [SimpleNamespace(text="obj", thought=False)]}], "d2"
        )[-1]["parts"][0] == {"text": "obj\n\nd2"}
        assert rb.messages_to_gemini_contents([], "d3") == []

        tool_def = [{"name": "fn1", "description": "d", "parameters": {"type": "object", "properties": {}}}]
        for tc in (
            None,
            "auto",
            "fn1",
            {"type": "function", "function": {"name": "fn2"}},
            {"type": "other"},
            "required",
            "none",
        ):
            pl, _ = rb.build_tool_agent_payload(
                p, [{"role": "user", "content": "hi"}], tool_def, ("s", "d"), tc, {"temperature": 0.4}
            )
            assert "contents" in pl
        pl_bare, _ = rb.build_tool_agent_payload(p_old, [], [], "", None, {})
        assert "tools" not in pl_bare and "systemInstruction" not in pl_bare
    finally:
        GeminiProvider.clear_cooldowns()


@pytest.mark.asyncio
async def test_gemini_client_and_transports_full(monkeypatch: pytest.MonkeyPatch) -> None:
    GeminiProvider.clear_cooldowns()
    try:
        # Empty credentials warning (client.py:80)
        for ev in ("GEMINI_API_KEYS", "GEMINI_PAID_API_KEY", "GEMINI_API_KEY"):
            monkeypatch.delenv(ev, raising=False)
        p_empty_keys = GeminiProvider("gemini-2.5-flash", free_api_keys=[], api_key="", settings={})
        assert p_empty_keys.api_key is None

        monkeypatch.setenv("GEMINI_PAID_API_KEY", "env-paid-key")
        monkeypatch.setenv("GEMINI_API_KEYS", "fk1,fk2")
        p_env = GeminiProvider("gemini-2.5-flash", settings={})
        assert len(p_env.free_api_keys) >= 2

        p_nokeys = GeminiProvider("gemini-2.5-flash", free_api_keys=[], settings={"llm": {"providers": {"gemini": {}}}})
        p_nokeys.paid_api_key = None
        assert p_nokeys.api_key is None

        p = GeminiProvider("gemini-2.5-flash", gemini_tier="free", free_api_keys=["fk1", "fk2"], settings={})
        p.set_api_key("set-key-1")
        assert p.api_key == "set-key-1"
        p.set_thinking_budget(8192)
        assert p.thinking_level == "high"
        GeminiProvider.rotate_api_key()
        assert p._is_transient_error(RateLimitError("429")) is True
        p._handle_rate_limit_error("fk1", RateLimitError("429"), model_name="gemini-2.5-flash")
        GeminiProvider.clear_cooldowns()
        assert p._resolve_recovery_max_tokens(4096, True) >= 1024

        @asynccontextmanager
        async def _ok_sess():
            yield SimpleNamespace()

        def _patch_facade(name: str, val: Any) -> None:
            monkeypatch.setattr(gp_facade, name, val)
            monkeypatch.setattr(f"monika.infrastructure.providers.gemini.transport.{name}", val, raising=False)
            monkeypatch.setattr(f"monika.infrastructure.providers.gemini.tool_transport.{name}", val, raising=False)

        _patch_facade("get_session", _ok_sess)

        saved_calls: list[Any] = []
        p._save_token_usage = AsyncMock(side_effect=lambda *a, **kw: saved_calls.append((a, kw)))
        p.resolved_thinking_level = "HIGH"

        assert await _record_gemini_usage(p, {}, task_name="t", task_role="r", api_key="fk1") == (0, 0)
        assert await _record_gemini_usage(
            p, {"promptTokenCount": 5, "candidatesTokenCount": 3}, task_name="t", task_role="r", api_key="fk1"
        ) == (3, 0)
        assert _build_recovery_payload(p, {"generationConfig": {}}, 2048)["generationConfig"]["thinkingConfig"] == {
            "thinkingBudget": 0
        }
        assert _extract_text_from_parts({"candidates": []}) is None
        assert (
            _extract_text_from_parts({"candidates": [{"content": {"parts": [{"thought": True, "text": "x"}]}}]}) is None
        )

        class _DenyLimiter:
            def __init__(self, _s: Any) -> None:
                pass

            async def try_acquire(self, *_a: Any, **_kw: Any) -> bool:
                return False

        class _AllowLimiter:
            def __init__(self, _s: Any) -> None:
                pass

            async def try_acquire(self, *_a: Any, **_kw: Any) -> bool:
                return True

        _patch_facade("GeminiRateLimiter", _DenyLimiter)
        with pytest.raises(RateLimitError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        _patch_facade("GeminiRateLimiter", _AllowLimiter)
        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": True}}}}}
        trunc_res = StreamResult(
            finish_reason="MAX_TOKENS", text="partial", usage={"promptTokenCount": 2, "candidatesTokenCount": 3}
        )
        rec_res = StreamResult(text="recovered", usage={"promptTokenCount": 2, "candidatesTokenCount": 4})
        _patch_facade("streaming_request", AsyncMock(side_effect=[trunc_res, rec_res]))
        assert await p.generate("p", system="sys-direct") == "recovered"
        _patch_facade("streaming_request", AsyncMock(side_effect=[trunc_res, rec_res]))
        assert await p.generate("p", system_prompt="sys-kw") == "recovered"

        # Streaming MAX_TOKENS with empty recovery -> returns partial; MINIMAL + outp==0 -> returns partial
        p.resolved_thinking_level = "HIGH"
        _patch_facade("streaming_request", AsyncMock(side_effect=[trunc_res, StreamResult(text="")]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "partial"

        _patch_facade("streaming_request", AsyncMock(side_effect=[trunc_res, RuntimeError("rec fail")]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "partial"

        p.resolved_thinking_level = "MINIMAL"
        _patch_facade("streaming_request", AsyncMock(return_value=trunc_res))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "partial"
        _patch_facade(
            "streaming_request",
            AsyncMock(return_value=StreamResult(finish_reason="MAX_TOKENS", text="min-0", usage={})),
        )
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "min-0"

        # Non-streaming branches: None -> retry -> blocked -> MAX_TOKENS (rec None / empty parts / rec raises / MINIMAL)
        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}}
        p.free_api_keys = ["fk1", "fk2", "fk3", "fk4"]
        p.resolved_thinking_level = "HIGH"
        blocked = {"promptFeedback": {"blockReason": "SAFETY"}}
        non_stream_trunc = {
            "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "p"}]}}],
            "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 2},
        }
        non_stream_rec = {"candidates": [{"content": {"parts": [{"text": "rec-nonstream"}]}}]}
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[None, blocked, non_stream_trunc, non_stream_rec]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "rec-nonstream"

        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[non_stream_trunc, None]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "p"
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[non_stream_trunc, {"candidates": []}]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "p"
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[non_stream_trunc, RuntimeError("rec-err")]))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "p"

        p.resolved_thinking_level = "MINIMAL"
        _patch_facade("fetch_with_retry", AsyncMock(return_value=non_stream_trunc))
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "p"

        non_stream_ok = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "clean"}]}}]}
        _patch_facade(
            "fetch_with_retry", AsyncMock(side_effect=[{"candidates": [{"content": {"parts": []}}]}, non_stream_ok])
        )
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "clean"

        # StreamTimeoutError: empty canon, fallback fail + final raise; also non-streaming StreamTimeoutError
        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": True}}}}}
        p.canonical_model = ""
        p_raw_canon_backup = p.model
        p.model = ""
        _patch_facade("streaming_request", AsyncMock(side_effect=StreamTimeoutError("timed out")))
        _patch_facade(
            "fetch_with_retry", AsyncMock(return_value={"candidates": [{"content": {"parts": [{"text": "fb-ok"}]}}]})
        )
        assert await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {}) == "fb-ok"
        p.model = p_raw_canon_backup
        p.canonical_model = "gemini-2.5-flash"

        p.free_api_keys = []
        p.api_key = "solo"
        _patch_facade("streaming_request", AsyncMock(side_effect=StreamTimeoutError("timed out")))
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=RuntimeError("fb dead")))
        with pytest.raises(StreamTimeoutError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}}
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=StreamTimeoutError("ns timeout")))
        with pytest.raises(StreamTimeoutError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": True}}}}}
        p.free_api_keys = ["fk1", "fk2"]
        _patch_facade(
            "streaming_request",
            AsyncMock(
                side_effect=[
                    StreamTimeoutError("fb-none"),
                    StreamTimeoutError("fb-empty"),
                    RuntimeError("503 unavailable"),
                    RuntimeError("invalid_argument"),
                ]
            ),
        )
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[None, {"candidates": []}]))
        with pytest.raises(APIStatusError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        _patch_facade(
            "streaming_request",
            AsyncMock(
                side_effect=[
                    RuntimeError("weird err"),
                    RuntimeError("403 PERMISSION_DENIED"),
                    RuntimeError("invalid_argument"),
                ]
            ),
        )
        with pytest.raises(APIStatusError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        _patch_facade(
            "streaming_request",
            AsyncMock(side_effect=[RateLimitError("429"), APIStatusError(status=400, message="bad", body="bad req")]),
        )
        with pytest.raises(APIStatusError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        p.free_api_keys = []
        p.api_key = "solo"
        _patch_facade("streaming_request", AsyncMock(side_effect=[RateLimitError("r1"), RateLimitError("r2")]))
        with pytest.raises(RateLimitError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        _patch_facade("streaming_request", AsyncMock(side_effect=[RuntimeError("x1"), RuntimeError("x2")]))
        with pytest.raises(APIStatusError):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        p.api_key = None
        p.paid_api_key = None
        with pytest.raises(APIStatusError, match="No Gemini API key"):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        p.api_key = "solo"
        _patch_facade("streaming_request", AsyncMock(return_value=StreamResult(text="")))
        with pytest.raises(APIStatusError, match="empty candidates"):
            await execute_generate_loop(p, {"generationConfig": {}}, 4096, 4096, {})

        # classify_json FULL tier + None return + array/required failures + required success + schema=None
        monkeypatch.setattr(
            "monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier", lambda **_kw: PromptCapacityTier.FULL
        )
        monkeypatch.setattr(p, "generate", AsyncMock(return_value=None))
        assert await p.classify_json("p", system_prompt="sys") is None

        monkeypatch.setattr(p, "generate", AsyncMock(side_effect=['{"wrong": 1}', '{"items": [1, 2]}']))
        assert await p.classify_json("p", system_prompt="sys", schema={"type": "array"}) == {"items": [1, 2]}

        monkeypatch.setattr(p, "generate", AsyncMock(side_effect=['{"b": 2}', '{"a": 1}']))
        assert await p.classify_json("p", system_prompt="sys", schema={"type": "object", "required": ["a"]}) == {"a": 1}

        monkeypatch.setattr(p, "generate", AsyncMock(return_value='{"x": 9}'))
        assert await p.classify_json("p", system_prompt="sys", schema=None) == {"x": 9}

        monkeypatch.setattr(
            "monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier",
            lambda **_kw: PromptCapacityTier.COMPACT,
        )
        monkeypatch.setattr(p, "generate", AsyncMock(return_value="not valid json"))
        assert await p.classify_json("p", system_prompt="sys", schema={"type": "object", "required": ["a"]}) is None

        # _stream_result_to_mock & _json_response_to_mock branches
        sr = StreamResult(
            finish_reason="MAX_TOKENS",
            thinking_text="th",
            text="tx",
            tool_calls=[{"name": "fn", "args": {"a": 1}, "thoughtSignature": "ts"}, {"name": "fn2", "args": {}}],
            usage={"promptTokenCount": 1, "candidatesTokenCount": 2},
        )
        setattr(sr, "thought_signature", "ts")
        mock_s = _stream_result_to_mock(p, sr, 4096, "solo")
        assert mock_s.stop_reason == "tool_use"
        assert _stream_result_to_mock(p, StreamResult(text=""), 4096, "solo").content == []

        with pytest.raises(Exception, match="empty candidates"):
            _json_response_to_mock(p, {"candidates": []}, 4096, "solo", lambda _d: "SAFETY")

        j_trunc = {
            "candidates": [
                {
                    "finishReason": "MAX_TOKENS",
                    "content": {
                        "parts": [
                            {"text": "th", "thought": True, "thoughtSignature": "s1"},
                            {"text": "tx"},
                            {"unknown": 1},
                            {"functionCall": {"name": "fn", "args": {}}, "thoughtSignature": "s2"},
                            {"functionCall": {"name": "fn2", "args": {}}},
                        ]
                    },
                }
            ]
        }
        assert _json_response_to_mock(p, j_trunc, 4096, "solo", gp._check_gemini_block).stop_reason == "tool_use"

        # execute_tool_agent_loop full branches
        p.free_api_keys = ["fk1", "fk2", "fk3"]
        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": True}}}}}
        p._active_watchdog = SimpleNamespace(advance_generation=lambda _n: None)
        _patch_facade("streaming_request", AsyncMock(return_value=StreamResult(text="agent-ok")))
        assert (await p.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys")).content[0]["text"] == "agent-ok"

        _patch_facade("GeminiRateLimiter", _DenyLimiter)
        with pytest.raises(RateLimitError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        _patch_facade("GeminiRateLimiter", _AllowLimiter)
        _patch_facade("streaming_request", AsyncMock(side_effect=StreamTimeoutError("slow")))
        _patch_facade(
            "fetch_with_retry",
            AsyncMock(return_value={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "fb"}]}}]}),
        )
        assert (await execute_tool_agent_loop(p, {"contents": []}, 4096)).content[0]["text"] == "fb"

        # Timeout with fallback None -> retry; fallback fails on final attempt -> raise StreamTimeoutError; non-streaming timeout
        p.free_api_keys = ["fk1", "fk2"]
        _patch_facade("streaming_request", AsyncMock(side_effect=[StreamTimeoutError("t1"), StreamResult(text="ok2")]))
        _patch_facade("fetch_with_retry", AsyncMock(return_value=None))
        assert (await execute_tool_agent_loop(p, {"contents": []}, 4096)).content[0]["text"] == "ok2"

        p.free_api_keys = []
        p.api_key = "solo"
        p.canonical_model = ""
        p.model = ""
        _patch_facade("streaming_request", AsyncMock(side_effect=StreamTimeoutError("last-t")))
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=RuntimeError("fb fail")))
        with pytest.raises(StreamTimeoutError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)
        p.model = p_raw_canon_backup
        p.canonical_model = "gemini-2.5-flash"

        # No key break -> 502; streaming RateLimitError -> raise last_req_err; streaming generic err -> 502
        p.api_key = None
        with pytest.raises(APIStatusError, match="all attempts failed"):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        p.api_key = "solo"
        _patch_facade("streaming_request", AsyncMock(side_effect=RateLimitError("429-s")))
        with pytest.raises(RateLimitError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        _patch_facade("streaming_request", AsyncMock(side_effect=RuntimeError("other-s")))
        with pytest.raises(APIStatusError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        # Non-streaming None, blocked, ok, RateLimitError, and generic error exhaustion
        p.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}}
        p.free_api_keys = ["fk1", "fk2", "fk3"]
        _patch_facade(
            "fetch_with_retry",
            AsyncMock(
                side_effect=[
                    None,
                    {"promptFeedback": {"blockReason": "SAFETY"}},
                    {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "ns-ok"}]}}]},
                ]
            ),
        )
        assert (await execute_tool_agent_loop(p, {"contents": []}, 4096)).content[0]["text"] == "ns-ok"

        p.free_api_keys = ["fk1", "fk2"]
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=StreamTimeoutError("ns-to")))
        with pytest.raises(StreamTimeoutError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        _patch_facade("fetch_with_retry", AsyncMock(side_effect=[RuntimeError("generic"), RateLimitError("429")]))
        with pytest.raises(RateLimitError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        _patch_facade(
            "fetch_with_retry",
            AsyncMock(
                side_effect=[
                    RuntimeError("503 unavailable"),
                    APIStatusError(status=400, message="invalid_argument", body="invalid_argument"),
                ]
            ),
        )
        with pytest.raises(APIStatusError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)

        p.free_api_keys = []
        p.api_key = "solo"
        _patch_facade("fetch_with_retry", AsyncMock(side_effect=RuntimeError("fatal non-400")))
        with pytest.raises(APIStatusError):
            await execute_tool_agent_loop(p, {"contents": []}, 4096)
    finally:
        GeminiProvider.clear_cooldowns()


@pytest.mark.asyncio
async def test_gemini_classify_json_accepts_results_and_classifications_array_wrappers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini classify_json accepts standard array wrappers ('results', 'data', 'classifications') on attempt 1."""
    p = GeminiProvider(api_key="test-key", model="gemini-3.5-flash")
    array_schema = {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "integer"}}}}

    for key in ("results", "data", "classifications"):
        gen_mock = AsyncMock(return_value=f'{{"{key}": [{{"id": 1}}]}}')
        monkeypatch.setattr(p, "generate", gen_mock)
        out = await p.classify_json("classify", schema=array_schema)
        assert out == {key: [{"id": 1}]}
        assert gen_mock.await_count == 1
