from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.providers.failover.slot_runner import execute_with_fallback
from monika.infrastructure.providers.openai.client import OpenAIProvider
from monika.infrastructure.providers.openai.completion_flow import extract_choice_text_with_recovery
from monika.infrastructure.providers.openai.stream_recovery import call_chat_completions_with_recovery
from monika.infrastructure.providers.openai_protocol import _extract_message_text, inspect_choice_text
from monika.infrastructure.providers.openrouter.client import OpenRouterProvider
from monika.infrastructure.providers.openrouter.routing import (
    _should_disable_reasoning_explicitly,
    apply_reasoning_params,
)
from monika.infrastructure.providers.streaming_think_scrubber import StreamingThinkScrubber


def test_streaming_think_scrubber_case_insensitive_partial_and_unicode() -> None:
    scrubber = StreamingThinkScrubber()
    d1_c, d1_t = scrubber.feed_chunk("Prefix \u0130 <TH")
    d2_c, d2_t = scrubber.feed_chunk("INK>inner </thi")
    d3_c, d3_t = scrubber.feed_chunk("nk> suffix")
    f_c, f_t = scrubber.finalize()

    assert (d1_c + d2_c + d3_c + f_c).strip() == "Prefix \u0130  suffix"
    assert (d1_t + d2_t + d3_t + f_t).strip() == "inner"
    assert scrubber.had_unclosed_think is False

    clean, thought, unclosed = StreamingThinkScrubber.scrub_text_with_meta("<REASONING>hidden plan that never closed")
    assert clean == ""
    assert thought == "hidden plan that never closed"
    assert unclosed is True


def test_inspect_choice_text_fails_closed_on_truncated_cot_and_preserves_stop_compat() -> None:
    assert inspect_choice_text(None) == ("", False, 0, 0)

    # 1. Mixed CoT + visible answer succeeds even when finish_reason == "length"
    choice_closed = SimpleNamespace(
        finish_reason="length",
        message=SimpleNamespace(content="<THINK>analyze</think>\nFinal Verdict"),
    )
    text, exhausted, c_len, r_len = inspect_choice_text(choice_closed)
    assert text == "Final Verdict"
    assert exhausted is False
    assert c_len == len("Final Verdict")
    assert r_len == len("analyze")

    # 2. Unclosed <think> fails closed even if finish_reason != "length"
    choice_unclosed = SimpleNamespace(
        finish_reason="stop",
        message=SimpleNamespace(content="<THINK>Thinking Process:\n1. Endless"),
    )
    assert inspect_choice_text(choice_unclosed) == ("", True, 0, len("<THINK>Thinking Process:\n1. Endless"))
    assert _extract_message_text(choice_unclosed) == ""

    # 3. Separate reasoning field + finish_reason == "length" fails closed
    choice_len_reason = SimpleNamespace(
        finish_reason="length",
        message=SimpleNamespace(
            content=None,
            reasoning="Step 1: check DXY...",
            model_extra={"reasoning_content": "Step 2..."},
        ),
    )
    t_lr, exh_lr, c_lr, r_lr = inspect_choice_text(choice_len_reason)
    assert t_lr == ""
    assert exh_lr is True
    assert c_lr == 0
    assert r_lr > 10

    # 4. Separate reasoning with finish_reason == "stop" keeps legacy compat
    choice_stop_reason = SimpleNamespace(
        finish_reason="stop",
        message=SimpleNamespace(content="", reasoning="Direct answer inside reasoning"),
    )
    assert _extract_message_text(choice_stop_reason) == "Direct answer inside reasoning"

    # 5. model_dump fallback branches
    class _DumpMsg:
        content = None
        reasoning = None
        reasoning_content = None
        model_extra = None

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def model_dump(self) -> dict[str, Any]:
            return self._payload

    assert inspect_choice_text(SimpleNamespace(finish_reason="stop", message=_DumpMsg({"content": "ok"}))) == (
        "ok",
        False,
        2,
        0,
    )
    assert inspect_choice_text(SimpleNamespace(finish_reason="length", message=_DumpMsg({"reasoning": "cut off"}))) == (
        "",
        True,
        0,
        7,
    )
    assert inspect_choice_text(SimpleNamespace(finish_reason="stop", message=_DumpMsg({"thought": "complete"}))) == (
        "complete",
        False,
        0,
        8,
    )
    assert inspect_choice_text(SimpleNamespace(finish_reason="length", message=_DumpMsg({}))) == ("", True, 0, 0)


def test_openrouter_explicit_reasoning_disable_routing() -> None:
    assert _should_disable_reasoning_explicitly("openrouter/free") is True
    assert _should_disable_reasoning_explicitly("qwen/qwen3-32b:free") is True
    assert _should_disable_reasoning_explicitly("deepseek/deepseek-r1:free") is True
    assert _should_disable_reasoning_explicitly("stepfun/step-3.5-flash:free") is True
    assert _should_disable_reasoning_explicitly("meta-llama/llama-3.1-8b-instruct:free") is False

    prov_free = SimpleNamespace(
        model="openrouter/free",
        thinking_level="none",
        settings={},
        _get_session_affinity_headers=lambda: {},
    )
    kw_free: dict[str, Any] = {}
    apply_reasoning_params(prov_free, kw_free)
    assert kw_free["extra_body"]["reasoning"] == {"enabled": False}

    kw_free_existing: dict[str, Any] = {"extra_body": {"custom_flag": True}}
    apply_reasoning_params(prov_free, kw_free_existing)
    assert kw_free_existing["extra_body"]["reasoning"] == {"enabled": False}
    assert kw_free_existing["extra_body"]["custom_flag"] is True

    prov_plain = SimpleNamespace(
        model="meta-llama/llama-3.1-8b-instruct:free",
        thinking_level="off",
        settings={},
        _get_session_affinity_headers=lambda: {},
    )
    kw_plain: dict[str, Any] = {"extra_body": {"reasoning": {"effort": "low"}}}
    apply_reasoning_params(prov_plain, kw_plain)
    assert "reasoning" not in kw_plain["extra_body"]


@pytest.mark.asyncio
async def test_call_chat_completions_auto_recovers_rejected_reasoning_extra_body() -> None:
    ok_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="recovered"))])
    create_mock = AsyncMock(
        side_effect=[
            RuntimeError("400 Bad Request: reasoning parameter cannot be disabled for this mandatory reasoning model"),
            ok_resp,
        ]
    )
    provider = SimpleNamespace(
        model="openrouter/free",
        max_tokens=4096,
        _get_provider_name=lambda: "openrouter",
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_mock))),
    )
    resp = await call_chat_completions_with_recovery(
        provider,
        {"model": "openrouter/free", "messages": [], "extra_body": {"reasoning": {"enabled": False}}},
    )
    assert resp is ok_resp
    assert create_mock.await_count == 2
    assert "reasoning" not in create_mock.await_args_list[1].kwargs["extra_body"]


@pytest.mark.asyncio
async def test_extract_choice_text_with_recovery_paths(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. OpenRouter truncated reasoning-only retries 1-shot with reasoning={"enabled": False}
    or_prov = OpenRouterProvider(model="openrouter/free", thinking_level="medium", max_tokens=4096)
    or_prov.client = SimpleNamespace()
    or_prov.last_served_model = "stepfun/step-3.5-flash:free"

    first_resp = SimpleNamespace(
        model="stepfun/step-3.5-flash:free",
        usage=None,
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(content=None, reasoning="1. Analyze gold...", model_extra={}),
            )
        ],
    )
    retry_resp = SimpleNamespace(
        model="nvidia/nemotron:free",
        usage=None,
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="USD bias bullish.", reasoning=None, model_extra={}),
            )
        ],
    )
    create_or_mock = AsyncMock(side_effect=[first_resp, retry_resp])
    monkeypatch.setattr(or_prov, "_create_chat_completion", create_or_mock)

    with caplog.at_level(logging.WARNING):
        out = await or_prov.generate("Summarize USD macro.")
    assert out == "USD bias bullish."
    assert any("served_model=stepfun/step-3.5-flash:free" in r.message for r in caplog.records)
    retry_call_kwargs = create_or_mock.await_args_list[1].args[0]
    assert retry_call_kwargs["extra_body"]["reasoning"] == {"enabled": False}

    # 2. generate_content with response_schema bumps max_tokens when reasoning already disabled, fails closed on exhaustion
    oa_prov = OpenAIProvider(model="gpt-4o-mini", max_tokens=2048, init_client=False)
    oa_prov.client = SimpleNamespace()
    exhausted_resp = SimpleNamespace(
        model="gpt-4o-mini",
        usage=None,
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(content="<think>still thinking", model_extra={}),
            )
        ],
    )
    create_oa_mock = AsyncMock(side_effect=[exhausted_resp, exhausted_resp])
    monkeypatch.setattr(oa_prov, "_create_chat_completion", create_oa_mock)
    out_empty = await oa_prov.generate_content(
        system_prompt="sys",
        user_message="usr",
        response_schema={"type": "object", "properties": {"a": {"type": "string"}}},
        max_tokens=2048,
    )
    assert out_empty is None
    assert create_oa_mock.await_count == 2
    assert create_oa_mock.await_args_list[1].args[0]["max_tokens"] == 8192

    # 3. Direct helper exception branch fails closed
    bad_prov = SimpleNamespace(
        model="gpt-4o-mini",
        last_served_model=None,
        _get_provider_name=lambda: "openai",
        _create_chat_completion=AsyncMock(side_effect=RuntimeError("boom")),
    )
    bad_choice = SimpleNamespace(
        finish_reason="length",
        message=SimpleNamespace(content=None, reasoning="long reasoning", model_extra={}),
    )
    res_fail = await extract_choice_text_with_recovery(bad_prov, bad_choice, {"max_tokens": 4096}, "generate", {})
    assert res_fail == ""

    # 4. Retry returning None or model=None/empty choices fails closed, plus 400 schema fallback empty
    none_prov = SimpleNamespace(
        model="gpt-4o-mini",
        last_served_model=None,
        _get_provider_name=lambda: "openai",
        _create_chat_completion=AsyncMock(side_effect=[None, SimpleNamespace(model=None, usage=None, choices=[])]),
    )
    assert await extract_choice_text_with_recovery(none_prov, bad_choice, {"max_tokens": 4096}, "generate", {}) == ""
    assert await extract_choice_text_with_recovery(none_prov, bad_choice, {"max_tokens": 4096}, "generate", {}) == ""

    oa_fb = OpenAIProvider(model="gpt-4o-mini", max_tokens=2048, init_client=False)
    oa_fb.client = SimpleNamespace()
    monkeypatch.setattr(
        oa_fb,
        "_create_chat_completion",
        AsyncMock(side_effect=[RuntimeError("400 unsupported json_schema"), exhausted_resp, exhausted_resp]),
    )
    assert (
        await oa_fb.generate_content(
            system_prompt="sys",
            user_message="usr",
            response_schema={"type": "object", "properties": {"a": {"type": "string"}}},
        )
        is None
    )


@pytest.mark.asyncio
async def test_slot_runner_passes_model_to_cooldown_backoff_on_empty_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.infrastructure.providers.failover import slot_runner as sr_mod

    empty_client = SimpleNamespace(generate=AsyncMock(return_value=""), provider_name="openrouter")
    fallback_client = SimpleNamespace(generate=AsyncMock(return_value="valid output"), provider_name="gemini")

    async def _create_slot(slot_name: str, _model: str) -> tuple[Any, str, bool]:
        if slot_name == "fallback_2":
            return empty_client, "openrouter", False
        return fallback_client, "gemini", False

    async def _prep_call(
        _c: Any, _m: Any, _mn: str, _p: str, _mo: str, _cr: str, _nt: bool, args: tuple, kwargs: dict
    ) -> tuple[list, dict]:
        return list(args), dict(kwargs)

    wrapper = SimpleNamespace(
        task_role="news_digest",
        role_config={},
        primary="gemini-3.1-flash-lite",
        _budget_bucket="default",
        _slot_cooldowns={},
        _slot_cooldown_reasons={},
        _primary_cooldown_until=0.0,
        _maybe_restore_primary=lambda: None,
        _is_budget_paused_now=lambda *_a, **_kw: False,
        _create_and_configure_slot_client=_create_slot,
        _prepare_slot_call=_prep_call,
    )

    slots = [("fallback_2", "openrouter/free"), ("fallback_3", "gemini-flash")]
    with (
        patch("monika.infrastructure.providers.failover.slot_runner.sync_runtime_hot_models"),
        patch("monika.infrastructure.providers.failover.slot_runner.resolve_candidate_models", return_value=slots),
        patch(
            "monika.infrastructure.providers.failover.slot_runner.resolve_slot_provider_if_usable",
            side_effect=[("openrouter", None), ("gemini", None)],
        ),
        patch("monika.infrastructure.providers.failover.slot_runner.compute_per_model_timeout", return_value=10.0),
        patch("monika.infrastructure.providers.failover.slot_runner.compute_slot_timeout", return_value=10.0),
        patch("monika.infrastructure.providers.failover.slot_runner.record_slot_success"),
        patch("monika.infrastructure.providers.failover.slot_runner.emit_plugin_hook", AsyncMock()),
        patch("monika.infrastructure.providers.failover.slot_runner.apply_slot_cooldown_backoff") as mock_backoff,
    ):
        res = await execute_with_fallback(wrapper, "generate", "hi")
    assert res == "valid output"
    assert any(call.kwargs.get("model") == "openrouter/free" for call in mock_backoff.call_args_list)

    # Also exercise baseline guard branches in slot_runner & OpenAI no-base-url init/set_api_key
    sr_mod._MODEL_404_ALERT_LAST_TS.clear()
    with patch("monika.core.streaming.live_event_hub.broadcast_live_event", side_effect=RuntimeError("hub off")):
        sr_mod._schedule_debounced_404_alert(wrapper, "openrouter", "m404-a", "not found")
    sr_mod._schedule_debounced_404_alert(wrapper, "openrouter", "m404-a", "not found")  # debounced second call

    async def _ok_bcast(*_a: Any, **_kw: Any) -> None:
        return None

    with patch("monika.core.streaming.live_event_hub.broadcast_live_event", side_effect=_ok_bcast):
        sr_mod._schedule_debounced_404_alert(wrapper, "openrouter", "m404-b", "not found")  # no _background_tasks set
        await asyncio.sleep(0)

    cont, _ret, _err, failed_info = await sr_mod.handle_slot_exception(
        wrapper,
        empty_client,
        "fallback_2",
        "m402",
        "openrouter",
        "generate",
        {},
        0,
        RuntimeError("402 insufficient credits"),
    )
    assert cont is False and failed_info is not None

    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    oa_plain = OpenAIProvider(model="gpt-4o-mini", api_key="k1", init_client=True)
    oa_plain._configured_base_url = None
    oa_plain.client = None
    oa_plain.set_api_key("k2")
