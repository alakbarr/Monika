"""Regression tests for Phase 1 harness resilience, Gemini serialization, and free-tier budgets."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.harness.unified_agent_loop import (
    _DOMAIN_BUDGET_FALLBACKS,
    UnifiedAgentLoop,
)
from monika.application.analysis.tools.composite_tools import (
    _record_bundle_tools,
    _run_tasks_gather,
)
from monika.application.analysis.tools.tool_guardrails import AntiOscillationGuard
from monika.infrastructure.ml import timesfm_engine
from monika.infrastructure.providers.gemini_provider import GeminiProvider


def test_gemini_is_transient_error_fails_fast_on_400_and_thought_sig() -> None:
    err_400 = SimpleNamespace(status=400, body='{"error": {"message": "429 limit thought_signature missing"}}')
    err_404 = SimpleNamespace(status_code=404, body="not found")
    err_429 = SimpleNamespace(status=429, body="RESOURCE_EXHAUSTED")
    assert GeminiProvider._is_transient_error(err_400) is False
    assert GeminiProvider._is_transient_error(err_404) is False
    assert GeminiProvider._is_transient_error(err_429) is True


def test_unified_loop_preserves_thought_signature_end_to_end() -> None:
    mock_block = SimpleNamespace(
        type="tool_use",
        id="sig_abc123",
        name="get_market_quote",
        input={"symbol": "EURUSD"},
        thoughtSignature="sig_abc123",
    )
    mock_resp = SimpleNamespace(
        content=[mock_block],
        stop_reason="tool_use",
        input_tokens=10,
        output_tokens=5,
        thinking_tokens=0,
        cached_tokens=0,
    )
    tcs, text, sr, *_ = UnifiedAgentLoop._normalize_llm_response(mock_resp)
    assert text == ""
    assert sr == "tool_use"
    assert len(tcs) == 1
    assert tcs[0].get("thoughtSignature") == "sig_abc123"


@pytest.mark.asyncio
async def test_gemini_run_tool_agent_serializes_thought_signature_and_merges_roles() -> None:
    provider = GeminiProvider(free_api_keys=["AIzaFreeKey1", "AIzaFreeKey2"], model="gemini-3.5-flash-lite")
    captured_payload: dict = {}

    async def fake_fetch(url, method="POST", json=None, **kwargs):
        captured_payload.update(json or {})
        return {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": "Done"}]},
                }
            ],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2},
        }

    messages = [
        {"role": "user", "content": "Analyze EURUSD"},
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "thoughtSignature": "ts_xyz_999",
                    "function": {"name": "get_market_quote", "arguments": '{"symbol": "EURUSD"}'},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "thoughtSignature": "ts_xyz_888",
                    "function": {"name": "get_atr", "arguments": '{"symbol": "EURUSD"}'},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": '{"bid": 1.1}'},
        {"role": "tool", "tool_call_id": "call_2", "content": '{"atr": 0.005}'},
    ]

    with (
        patch.dict("os.environ", {"GEMINI_API_KEYS": "AIzaFreeKey1"}, clear=True),
        patch("monika.infrastructure.providers.gemini_provider.get_session") as mock_sess,
        patch(
            "monika.infrastructure.providers.gemini_provider.GeminiRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ) as mock_acq,
        patch(
            "monika.infrastructure.providers.gemini_provider.fetch_with_retry",
            side_effect=fake_fetch,
        ),
    ):
        GeminiProvider.clear_cooldowns()
        provider.paid_api_key = None
        provider.api_key = None
        mock_sess.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_sess.return_value.__aexit__ = AsyncMock(return_value=False)
        provider.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}}
        await provider.run_tool_agent(messages=messages, tools=[], system_prompt="sys")

    mock_acq.assert_called_once()
    assert mock_acq.call_args.kwargs.get("api_key") == "AIzaFreeKey1"
    contents = captured_payload["contents"]
    # Adjacent 'tool' turns must merge into one 'user' turn with 2 parts
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert contents[1]["parts"][0]["thoughtSignature"] == "ts_xyz_999"
    assert contents[1]["parts"][1]["thoughtSignature"] == "ts_xyz_888"
    assert len(contents[2]["parts"]) == 2


@pytest.mark.asyncio
async def test_gemini_run_tool_agent_fails_fast_on_400() -> None:
    provider = GeminiProvider(
        free_api_keys=["AIzaFreeKey1", "AIzaFreeKey2", "AIzaFreeKey3"], model="gemini-3.5-flash-lite"
    )

    class Client400(Exception):
        status = 400
        body = '{"error": {"status": "INVALID_ARGUMENT", "message": "corrupted tool call"}}'

    with (
        patch("monika.infrastructure.providers.gemini_provider.get_session") as mock_sess,
        patch(
            "monika.infrastructure.providers.gemini_provider.GeminiRateLimiter.try_acquire",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "monika.infrastructure.providers.gemini_provider.fetch_with_retry",
            new=AsyncMock(side_effect=Client400("400")),
        ) as mock_fetch,
    ):
        mock_sess.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
        mock_sess.return_value.__aexit__ = AsyncMock(return_value=False)
        provider.settings = {"llm": {"providers": {"gemini": {"streaming": {"enabled": False}}}}}
        with pytest.raises(Client400):
            await provider.run_tool_agent(messages=[{"role": "user", "content": "hi"}], tools=[], system_prompt="sys")

    # Deterministic 400 must fail on attempt 1 without burning keys 2 and 3
    assert mock_fetch.await_count == 1


@pytest.mark.asyncio
async def test_loop_free_tier_bypasses_usd_cap_and_rearms_on_paid_spillover() -> None:
    resp_free = SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="c1", name="read_a", input={})],
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=150_000, output_tokens=20_000),
        is_paid=False,
    )
    resp_paid = SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="c2", name="read_b", input={})],
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=2_000_000, output_tokens=500_000),
        is_paid=True,
    )
    resp_done = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Finished")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        is_paid=True,
    )

    class FreeAwareClient:
        model = "gemini-3.5-flash-lite"
        provider = "gemini"
        free_api_keys = ["k1"]

        def __init__(self, responses):
            self._responses = list(responses)

        async def generate_content(self, **kwargs):
            return self._responses.pop(0)

    async def exec_fn(name: str, args: dict) -> dict:
        return {"ok": True}

    assert _DOMAIN_BUDGET_FALLBACKS["trading"] == (1.50, 180.0)

    loop = UnifiedAgentLoop(
        llm_client=FreeAwareClient([resp_free, resp_paid, resp_done]),
        tool_executor=exec_fn,
        max_tool_turns=5,
        max_steps_per_turn=5,
        max_turn_cost_usd=0.05,  # Low cap should NOT trigger on free turn, MUST trigger after paid spillover
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="Sys",
        messages=[{"role": "user", "content": "Go"}],
        tools=[{"name": "read_a"}, {"name": "read_b"}],
        stage_name="general",
    )
    # Free turn executed without triggering cost_governor, then paid spillover armed and tripped cost_governor
    assert res.termination_reason == "cost_governor"
    assert res.tool_calls_made >= 2


@pytest.mark.asyncio
async def test_loop_per_run_executor_preserves_called_tools_without_mutating_self() -> None:
    created_executors = []

    class FakeToolExecutor:
        def __init__(self, session, settings=None, **kwargs):
            self.session = session
            self.called_tools = set()
            self.prefetch_satisfied_tools = set(kwargs.get("prefetch_satisfied_tools") or set())
            self.symbol = kwargs.get("symbol")
            created_executors.append(self)

        async def execute(self, name: str, args: dict):
            self.called_tools.add(name)
            return {"status": "ok", "tool": name, "count": len(self.called_tools)}

        def get_tool_schema(self, name: str):
            return None

    r1 = SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="c1", name="get_market_quote", input={"symbol": "EURUSD"})],
        stop_reason="tool_use",
        input_tokens=10,
        output_tokens=5,
        thinking_tokens=0,
        cached_tokens=0,
    )
    r2 = SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="c2", name="get_atr", input={"symbol": "EURUSD"})],
        stop_reason="tool_use",
        input_tokens=10,
        output_tokens=5,
        thinking_tokens=0,
        cached_tokens=0,
    )
    r3 = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Done")],
        stop_reason="end_turn",
        input_tokens=10,
        output_tokens=5,
        thinking_tokens=0,
        cached_tokens=0,
    )

    class SeqClient:
        model = "gemini-3.5-flash-lite"

        def __init__(self):
            self._r = [r1, r2, r3]

        async def generate_content(self, **kwargs):
            return self._r.pop(0)

    loop = UnifiedAgentLoop(llm_client=SeqClient(), tool_executor=None, max_tool_turns=5)
    with patch("monika.application.analysis.tools.tool_executor.ToolExecutor", FakeToolExecutor):
        res = await loop.run_loop(
            session=MagicMock(),
            system_prompt="Sys",
            messages=[{"role": "user", "content": "Analyze"}],
            tools=[{"name": "get_market_quote"}, {"name": "get_atr"}],
            guard_context={"symbol": "EURUSD"},
        )
    assert res.success is True
    assert loop.tool_executor is None
    assert len(created_executors) == 1
    assert created_executors[0].called_tools == {"get_market_quote", "get_atr"}


def test_anti_oscillation_guard_allows_terminal_submission_repairs() -> None:
    guard = AntiOscillationGuard(threshold=2)
    sig_submit = "submit_asset_analysis:{}"
    for i in range(3):
        verdict = guard.evaluate(sig_submit, "submit_asset_analysis")
        assert verdict.allowed is True, f"Repair attempt {i + 1} should be allowed"
        guard.record(sig_submit)
    # 4th consecutive identical call hits cap
    blocked = guard.evaluate(sig_submit, "submit_asset_analysis")
    assert blocked.allowed is False


@pytest.mark.asyncio
async def test_composite_tools_skip_recording_failed_subtools_and_close_coros() -> None:
    exec_obj = SimpleNamespace(called_tools=set())
    _record_bundle_tools(
        exec_obj,
        "get_macro_rates",
        results={"interest_rates": {"rate": 4.5}, "dxy": {"error": "db_timeout"}},
    )
    assert "get_macro_rates" in exec_obj.called_tools
    assert "get_interest_rates" in exec_obj.called_tools
    assert "get_dxy" not in exec_obj.called_tools

    # Verify _run_tasks_gather cleanly awaits/closes even when a task throws BaseException
    async def good_coro():
        return {"ok": True}

    async def cancel_coro():
        raise KeyboardInterrupt("abort")

    tasks = {"a": cancel_coro(), "b": good_coro()}
    with pytest.raises(KeyboardInterrupt):
        await _run_tasks_gather(tasks)
    # Pending coroutine 'b' must already be closed cleanly (cr_frame is None)
    assert getattr(tasks["b"], "cr_frame", None) is None


def test_timesfm_sidecar_respects_enabled_false() -> None:
    assert timesfm_engine.ensure_timesfm_sidecar_running(enabled=False, force_in_test=True) is False
