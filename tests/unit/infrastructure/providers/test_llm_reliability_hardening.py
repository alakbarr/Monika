"""Comprehensive unit & regression tests for LLM reliability, timeout monotonicity, and concurrency hardening."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.turn_budget import WallClockBudgetManager
from monika.application.agent.harness.turn_runner import TurnRunner
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prefetch.news_digest.base import _NewsDigestBase
from monika.application.analysis.tools.tool_guardrails import DenialCircuitBreakerGuard, ToolGuardrailController
from monika.application.graph.nodes.debate.helpers import resolve_debate_timeout
from monika.infrastructure.auth import acp_protocol, acp_server, acp_worker
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.antigravity_provider import AntigravityProvider
from monika.infrastructure.providers.circuit_breaker import ProviderCircuitBreaker
from monika.infrastructure.providers.failover.payload_adapter import compute_slot_timeout
from monika.infrastructure.providers.failover.slot_runner import execute_with_fallback, handle_slot_exception
from monika.infrastructure.providers.failover.wrapper import FallbackClientWrapper
from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease
from monika.infrastructure.providers.gemini.rpc_error_classifier import GeminiErrorKind, ParsedGeminiError
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


@pytest.mark.asyncio
async def test_antigravity_semaphore_concurrency_reentrancy_and_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    active = 0
    max_active = 0
    seen_headers: list[dict[str, Any]] = []

    async def _fake_create(**kw: Any) -> Any:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        seen_headers.append(dict(kw.get("extra_headers") or {}))
        await asyncio.sleep(0.03)
        active -= 1
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"ok": true}', tool_calls=None),
                    finish_reason="stop",
                )
            ],
            usage=None,
            model="gemini-4-neon",
        )

    fake_oai = SimpleNamespace(
        base_url="http://127.0.0.1:9911/v1",
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create)),
        close=AsyncMock(),
    )
    monkeypatch.setattr("openai.AsyncOpenAI", lambda **_kw: fake_oai)

    # Public get_profile_semaphore caches per (base_url, profile_id) and clamps fail-closed 1..4
    sem_a = AntigravityProvider.get_profile_semaphore("http://127.0.0.1:9911/v1/", "p_test", max_concurrent=0)
    sem_b = AntigravityProvider.get_profile_semaphore("http://127.0.0.1:9911/v1", "p_test", max_concurrent=99)
    assert sem_a is sem_b
    assert sem_a._value == 1  # Clamped from 0 -> 1

    # Zero-thinking hot-path role gets X-Monika-Busy-Wait-Sec: "5" across schema generate_content & run_tool_agent
    p_hot_none = AntigravityProvider(
        "gemini-4-argon",
        role="debate_judge",
        thinking_level="none",
        profile_id="p_hot_none",
        api_key="explicit-key",
        base_url="http://127.0.0.1:9912/v1",
        settings={"llm": {"providers": {"antigravity": {"max_concurrent": 2}}}},
    )
    res_schema = await p_hot_none.generate_content(
        "sys",
        "msg",
        response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
    )
    assert res_schema is not None
    assert seen_headers[-1].get("X-Monika-Busy-Wait-Sec") == "5"

    # Thinking hot-path role (debate_judge xhigh) skips 5s wait cap and queues 3 concurrent calls cleanly at <=2
    p_xhigh = AntigravityProvider(
        "gemini-4-neon",
        role="debate_judge",
        thinking_level="xhigh",
        profile_id="p_xhigh_q",
        api_key="explicit-key",
        base_url="http://127.0.0.1:9913/v1",
        settings={"llm": {"providers": {"antigravity": {"max_concurrent": 2}}}},
    )
    assert "X-Monika-Busy-Wait-Sec" not in p_xhigh._prepare_request_kwargs({}).get("extra_headers", {})
    results = await asyncio.gather(
        p_xhigh.generate("one"),
        p_xhigh.generate("two"),
        p_xhigh.generate("three"),
    )
    assert len(results) == 3 and all(r == '{"ok": true}' for r in results)
    assert max_active <= 2
    assert "X-Monika-Busy-Wait-Sec" not in seen_headers[-1]

    # Re-entrant ContextVar guard prevents self-deadlock on single-slot profile
    p_one = AntigravityProvider(
        "gemini-4-neon",
        role="stage1_fundamental",
        thinking_level="xhigh",
        profile_id="p_reentrant",
        api_key="explicit-key",
        base_url="http://127.0.0.1:9914/v1",
        settings={"llm": {"providers": {"antigravity": {"max_concurrent": 1}}}},
    )
    async with p_one.acquire_transport_slot(queue_timeout=2.0):
        async with p_one.acquire_transport_slot(queue_timeout=0.05):
            nested_ok = True
    assert nested_ok is True


def test_antigravity_bridge_busy_classifier_and_acp_worker_protocol() -> None:
    err = APIStatusError(
        status=429,
        body='{"error":{"message":"antigravity_bridge_busy: Antigravity bridge busy serving another role","code":"antigravity_bridge_busy"}}',
    )
    setattr(err, "retry_after", 5.0)
    reason, detail = classify_error(err)
    assert reason == FailoverReason.TRANSIENT_RATE_LIMIT
    assert "bridge busy" in detail.lower()

    # Worker recycle drain uses antigravity_bridge_busy message & skips bridge model cooldown
    state = acp_protocol.BridgeState()
    worker = acp_worker.AntigravityACPWorker(state=state)
    worker._recycle_pending = True
    worker._active_turns = 1
    with pytest.raises(acp_protocol.BridgeUpstreamError) as exc_info:
        worker._enter_active_turn(timeout_sec=0.01)
    assert exc_info.value.http_status == 429
    assert "antigravity_bridge_busy" in exc_info.value.message
    assert "model rate limit" not in exc_info.value.message
    assert acp_server.DEFAULT_TIMEOUT_SEC == 450


@pytest.mark.asyncio
async def test_slot_runner_bridge_busy_retries_and_single_turn_slot_acquire(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    cb_calls: list[Any] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    monkeypatch.setattr("monika.infrastructure.providers.failover.slot_runner.asyncio.sleep", _fake_sleep)
    monkeypatch.setattr(
        ProviderCircuitBreaker,
        "record_provider_failure",
        classmethod(lambda cls, *a, **kw: cb_calls.append((a, kw))),
    )

    wrapper = SimpleNamespace(
        task_role="debate_judge",
        _slot_cooldowns={},
        _candidate_skipper=SimpleNamespace(record_failure=MagicMock()),
        _identity_for_slot=lambda p, m, c: (p, m),
        _schedule_hot_path_failover_alert=MagicMock(),
    )
    thinking_client = SimpleNamespace(thinking_level="xhigh")
    busy_exc = RuntimeError("antigravity_bridge_busy: queue busy")
    setattr(busy_exc, "retry_after", 2.0)

    # Attempt 1 & 2 retry with clamped retry_after (5.0s); attempt 3 fails over without circuit-breaker poisoning
    should_retry_1, retries_1, _, _ = await handle_slot_exception(
        wrapper, thinking_client, "primary", "gemini-4-neon", "antigravity", "generate_content", {}, 0, busy_exc
    )
    assert should_retry_1 is True and retries_1 == 1 and sleeps == [5.0]

    should_retry_2, retries_2, _, _ = await handle_slot_exception(
        wrapper, thinking_client, "primary", "gemini-4-neon", "antigravity", "generate_content", {}, 1, busy_exc
    )
    assert should_retry_2 is True and retries_2 == 2 and sleeps == [5.0, 5.0]

    should_retry_3, retries_3, last_err, failed = await handle_slot_exception(
        wrapper, thinking_client, "primary", "gemini-4-neon", "antigravity", "generate_content", {}, 2, busy_exc
    )
    assert should_retry_3 is False and retries_3 == 2 and last_err is busy_exc
    assert failed is not None and failed["reason"] == "transient_rate_limit"
    assert wrapper._slot_cooldowns == {}
    assert cb_calls == []
    wrapper._candidate_skipper.record_failure.assert_not_called()

    # Zero-thinking hot-path role fails over immediately without sleep or circuit-breaker poisoning
    fast_client = SimpleNamespace(thinking_level="none")
    body_exc = RuntimeError("http 429")
    setattr(body_exc, "body", "antigravity_bridge_busy")
    should_retry_fast, _, _, _ = await handle_slot_exception(
        wrapper, fast_client, "primary", "gemini-3.8-flash", "antigravity", "generate_content", {}, 0, body_exc
    )
    assert should_retry_fast is False
    assert len(sleeps) == 2

    # Single-turn execute_with_fallback acquires transport slot outside slot_timeout
    slot_acquired: list[float] = []
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_acquire_slot(queue_timeout: float | None = None):
        slot_acquired.append(float(queue_timeout or 0.0))
        yield

    single_client = SimpleNamespace(
        supports_transport_slot=True,
        acquire_transport_slot=_fake_acquire_slot,
        generate=AsyncMock(return_value="ok"),
    )

    async def _prep(client, method, method_name, model, provider, role, is_none, args, kwargs):
        return list(args), dict(kwargs)

    w_exec = SimpleNamespace(
        task_role="debate_judge",
        primary="gemini-4-neon-antigravity",
        fallbacks=[],
        role_config={"per_model_timeout_seconds": 600.0},
        settings={},
        thinking_level="xhigh",
        _dynamic_thinking_budget=None,
        _budget_bucket="trading",
        _slot_cooldowns={},
        _candidate_skipper=SimpleNamespace(is_skipped=lambda *a, **kw: False),
        _identity_for_slot=lambda p, m, c: (p, m),
        _maybe_restore_primary=lambda: None,
        _is_budget_paused_now=lambda *_a, **_kw: False,
        _prepare_slot_call=_prep,
        _create_and_configure_slot_client=AsyncMock(return_value=(single_client, "debate_judge", False)),
        _get_provider_for_model=lambda m: "antigravity",
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.failover.slot_runner.resolve_candidate_models",
        lambda _w: [("primary", "gemini-4-neon-antigravity")],
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.failover.slot_runner.resolve_slot_provider_if_usable",
        lambda *_a, **_kw: ("antigravity", None),
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.failover.slot_runner.sync_runtime_hot_models", lambda *_a: None
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.failover.slot_runner.record_slot_success", lambda *_a, **_kw: None
    )
    monkeypatch.setattr("monika.infrastructure.providers.failover.slot_runner.emit_plugin_hook", AsyncMock())
    res_single = await execute_with_fallback(w_exec, "generate", "hi")
    assert res_single == "ok"
    assert len(slot_acquired) == 1 and slot_acquired[0] >= 600.0


def test_payload_adapter_wall_clock_slot_floor_and_wrapper_decide_timeout() -> None:
    wrapper = SimpleNamespace(
        task_role="stage1_fundamental",
        domain_profile="trading",
        role_config={"max_tool_turns": 5, "max_wall_clock_seconds": 780.0},
        settings={
            "llm": {
                "task_roles": {
                    "stage1_fundamental": {
                        "thinking": "xhigh",
                        "max_wall_clock_seconds": 780.0,
                    }
                }
            }
        },
        thinking_level="xhigh",
        _dynamic_thinking_budget=None,
    )
    slot_t = compute_slot_timeout(
        wrapper,
        SimpleNamespace(thinking_level="xhigh", capabilities=None),
        "run_agent",
        "gemini-4-neon",
        None,
        600.0,
        {"stage_name": "fundamental"},
    )
    assert slot_t >= 780.0 + 240.0

    wrapper_zero = SimpleNamespace(
        task_role="stage1_fundamental",
        domain_profile="trading",
        role_config={"max_tool_turns": 5, "max_wall_clock_seconds": 0},
        settings={"llm": {"task_roles": {"stage1_fundamental": {"max_wall_clock_seconds": 0}}}},
        thinking_level="none",
        _dynamic_thinking_budget=None,
    )
    slot_t_zero = compute_slot_timeout(
        wrapper_zero,
        SimpleNamespace(thinking_level="none", capabilities=None),
        "run_agent",
        "gemini-3.5-flash-lite",
        None,
        120.0,
        {},
    )
    assert slot_t_zero >= 300.0


@pytest.mark.asyncio
async def test_fallback_wrapper_decide_preserves_slot_timeout_when_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    async def _fake_exec(method_name: str, *args: Any, **kwargs: Any) -> Any:
        captured.append({"method": method_name, "kwargs": kwargs})
        return {"ok": True}

    wrapper = FallbackClientWrapper.__new__(FallbackClientWrapper)
    monkeypatch.setattr(wrapper, "_execute_with_fallback", _fake_exec)
    assert await wrapper.decide(state="s", questions={"q": 1}) == {"ok": True}
    assert "timeout" not in captured[0]["kwargs"]
    assert await wrapper.decide(state="s", questions={"q": 1}, timeout=20.0) == {"ok": True}
    assert captured[1]["kwargs"]["timeout"] == 20.0


@pytest.mark.asyncio
async def test_gemini_lease_503_jittered_backoff_cap_and_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    monkeypatch.setattr("monika.infrastructure.providers.gemini.auth_cooldown.asyncio.sleep", _fake_sleep)
    monkeypatch.setattr(
        "monika.infrastructure.providers.gemini.auth_cooldown.classify_gemini_rpc_error",
        lambda exc, model_name=None: (
            ParsedGeminiError(kind=GeminiErrorKind.SERVER_OVERLOAD, cooldown_seconds=0.0, detail="503")
            if getattr(exc, "status", None) == 503
            else ParsedGeminiError(kind=GeminiErrorKind.UNKNOWN, cooldown_seconds=0.0, detail="other")
        ),
    )

    class _FakeLimiter(GeminiRateLimiter):
        def __init__(self, _settings: Any = None) -> None:
            self.idx = 0

        async def acquire_lease(self, model: str, candidate_keys: list[str], **_kw: Any) -> Any:
            key = candidate_keys[self.idx % len(candidate_keys)]
            self.idx += 1
            return SimpleNamespace(api_key=key, prior_rpm_count=1)

        def release_on_error(self, *_a: Any, **_kw: Any) -> None:
            return None

        def release_aborted(self, *_a: Any, **_kw: Any) -> None:
            return None

        def commit_lease(self, *_a: Any, **_kw: Any) -> None:
            return None

    # 1) 5 consecutive 503s: 1st has 0 sleep, 2nd..4th sleep, 5th breaks and raises APIStatusError
    keys = [f"k{i}" for i in range(10)]
    attempts = 0

    async def _always_503(_k: str, _l: Any) -> tuple[Any, int, int, int, int]:
        nonlocal attempts
        attempts += 1
        raise APIStatusError(status=503, body="unavailable")

    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-3.5-flash",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=50,
            task_role="news_digest",
            method_name="generate",
            attempt_fn=_always_503,
            rate_limiter_cls=_FakeLimiter,
            timeout_seconds=60.0,
        )
    assert attempts == 5
    assert len(sleeps) == 3

    # 2) Loop deadline remaining <= 1.5s aborts cleanly on 1st 503 (when timeout_seconds >= 2.0)
    mono = {"t": 100.0}
    monkeypatch.setattr("monika.infrastructure.providers.gemini.auth_cooldown.time.monotonic", lambda: mono["t"])

    async def _slow_503(_k: str, _l: Any) -> tuple[Any, int, int, int, int]:
        mono["t"] += 19.0
        raise APIStatusError(status=503, body="unavailable")

    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=50,
            task_role="news_classification",
            method_name="decide",
            attempt_fn=_slow_503,
            rate_limiter_cls=_FakeLimiter,
            timeout_seconds=20.0,
        )

    # 3) Loop deadline remaining <= 1.5s aborts cleanly on 2nd 503
    mono["t"] = 200.0
    call_n = {"n": 0}

    async def _second_slow_503(_k: str, _l: Any) -> tuple[Any, int, int, int, int]:
        call_n["n"] += 1
        if call_n["n"] == 2:
            mono["t"] += 19.0
        raise APIStatusError(status=503, body="unavailable")

    with pytest.raises(APIStatusError):
        await execute_with_gemini_lease(
            provider_obj=None,
            model="gemini-decision-1",
            candidate_keys=keys,
            tier="free",
            estimated_tokens=50,
            task_role="news_classification",
            method_name="decide",
            attempt_fn=_second_slow_503,
            rate_limiter_cls=_FakeLimiter,
            timeout_seconds=20.0,
        )
    assert call_n["n"] == 2


def test_denial_circuit_breaker_fail_closed_wait_only_and_batch_read_aggregation() -> None:
    breaker = DenialCircuitBreakerGuard(threshold=2)
    breaker.record_denial()
    breaker.record_denial()

    # Tripped: fundamental brief & aliases allowed
    assert breaker.evaluate("submit_fundamental_brief").allowed is True
    assert breaker.evaluate("submit_fundamental").allowed is True
    # Tripped: submit_asset_analysis allowed ONLY for explicit WAIT
    assert breaker.evaluate("submit_asset_analysis", {"decision": "WAIT"}).allowed is True
    assert breaker.evaluate("submit_asset", {"decision": " wait "}).allowed is True
    # Tripped: BUY, SELL, missing args, and other tools strictly blocked (fail-closed!)
    assert breaker.evaluate("submit_asset_analysis", {"decision": "BUY"}).allowed is False
    assert breaker.evaluate("submit_asset_analysis", {"decision": "sell"}).allowed is False
    assert breaker.evaluate("submit_asset_analysis").allowed is False
    assert breaker.evaluate("get_price_history").allowed is False

    # Controller propagates args to DenialCircuitBreakerGuard
    controller = ToolGuardrailController({"denial_breaker_threshold": 2})
    controller.record_denial()
    controller.record_denial()
    assert controller.validate_tool_call("submit_asset_analysis", {"decision": "wait"}).allowed is True
    assert controller.validate_tool_call("submit_asset_analysis", {"decision": "buy"}).allowed is False


@pytest.mark.asyncio
async def test_tool_dispatch_batch_aggregates_read_only_errors_deterministically() -> None:
    controller = ToolGuardrailController({"denial_breaker_threshold": 3})

    def _make_ctx() -> Any:
        return SimpleNamespace(
            session=None,
            turns=1,
            total_steps=1,
            cycle_id="c1",
            cancel_event=None,
            effective_parallel_calls=4,
            effective_max_turns=5,
            effective_approval_cb=None,
            effective_require_approval=False,
            raw_sess_id="s1",
            called_tools=set(),
            prefetch_tools=set(),
            unpersisted_validation_failures=set(),
            merged_guard_ctx={"stage_name": "fundamental"},
            seen_signatures=set(),
            signature_counts={},
            repeat_suppress_threshold=3,
            turn_state=SimpleNamespace(turn_id="turn_1", tool_calls_executed=0, failed_tools=[]),
            interrupted_tools=[],
            dynamic_tool_schemas={},
            target_symbol_ctx=None,
            loop_executor=None,
            active_surface=SimpleNamespace(append_event=MagicMock()),
            active_tools=[],
            active_tool_name_set=set(),
            dynamic_promoted_lru=[],
            max_tool_result_chars=10000,
            tool_calls_made=0,
            escalation_steps=0,
            stage_name="fundamental",
            phase_latencies={},
        )

    async def _mixed_exec(
        *, call: PlannedToolCall, deferred_read_errors: list[str] | None = None, **_kw: Any
    ) -> ToolCallOutcome:
        is_err = call.call_id != "ok1"
        if is_err and deferred_read_errors is not None and ToolDispatchCoordinator.is_read_only_planned_call(call):
            deferred_read_errors.append(call.name)
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content="err" if is_err else "ok", is_error=is_err)

    harness = SimpleNamespace(
        guardrail_controller=controller,
        stall_guard=SimpleNamespace(
            record_turn_tools=lambda *_a, **_kw: SimpleNamespace(should_warn=False, should_terminate=False)
        ),
        _is_cancel_requested=lambda _ev: False,
        _is_tool_concurrency_safe=lambda _n: True,
        _detect_intra_batch_dependencies=lambda calls: calls,
        _execute_planned_tool_call=_mixed_exec,
        get_mandatory_tool_for_stage=lambda _s: "submit_fundamental_brief",
        _process_and_append_tool_outcomes=lambda **_kw: (len(_kw["outcomes"]), 0),
    )

    # 1) 4 read errors + 1 read success -> 0 denials recorded
    calls_mixed = [{"id": f"e{i}", "name": "get_price_history", "input": {}} for i in range(4)] + [
        {"id": "ok1", "name": "get_dxy", "input": {}}
    ]
    await ToolDispatchCoordinator.dispatch_tool_batch(harness, _make_ctx(), calls_mixed, "")
    assert controller.denial_breaker._consecutive_denials == 0

    # 2) All 5 read errors -> exactly 1 denial recorded (NOT 5)
    calls_all_err = [{"id": f"e{i}", "name": "get_price_history", "input": {}} for i in range(5)]
    await ToolDispatchCoordinator.dispatch_tool_batch(harness, _make_ctx(), calls_all_err, "")
    assert controller.denial_breaker._consecutive_denials == 1
    assert controller.denial_breaker._is_tripped is False


@pytest.mark.asyncio
async def test_turn_runner_wrapup_grace_turn_and_prefetch_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    # WallClockBudgetManager monotonic clock + mandatory wrap-up notice
    t_now = {"v": 100.0}
    mgr = WallClockBudgetManager(budget_seconds=100.0, clock=lambda: t_now["v"])
    t_now["v"] = 185.0
    assert mgr.should_inject_wrapup() is True
    assert "submit_fundamental_brief" in mgr.get_wrapup_notice("submit_fundamental_brief")
    assert "Do NOT initiate any new tool calls" in mgr.get_wrapup_notice(None)

    # ContextBudgetManager helpers
    assert ContextBudgetManager.compute_loop_deadline_budget(480.0, 780.0, 5) == 960.0
    assert ContextBudgetManager.compute_loop_deadline_budget(480.0, None, 3) == 1440.0
    assert ContextBudgetManager.clamp_step_timeout(480.0, None) == 480.0
    assert ContextBudgetManager.clamp_step_timeout(480.0, time.monotonic() + 30.0) <= 30.5

    class APITimeoutError(Exception):
        pass

    assert ContextBudgetManager.is_timeout_exception(TimeoutError()) is True
    assert ContextBudgetManager.is_timeout_exception(APITimeoutError("timeout")) is True
    err_504 = RuntimeError("gw")
    setattr(err_504, "status_code", 504)
    assert ContextBudgetManager.is_timeout_exception(err_504) is True
    assert ContextBudgetManager.is_timeout_exception(ValueError("bad")) is False

    # Grace submission turn triggers once with mandatory-tool-only tools, then halts if budget still exceeded
    seen_tools_per_turn: list[list[str]] = []
    seen_called_for_thinking: list[set[str]] = []
    call_idx = {"n": 0}

    class _GraceClient:
        thinking_level = "xhigh"
        model_name = "gemini-4-neon"
        provider_name = "antigravity"

        async def run_tool_agent(
            self, messages: Any, tools: list[dict[str, Any]], system_prompt: Any, **_kw: Any
        ) -> Any:
            call_idx["n"] += 1
            seen_tools_per_turn.append([t["name"] for t in tools])
            return SimpleNamespace(
                content="",
                tool_calls=[{"id": f"tc{call_idx['n']}", "name": "submit_fundamental_brief", "input": {}}],
                stop_reason="tool_use",
                is_paid=False,
                usage={"input_tokens": 10, "output_tokens": 10},
            )

    class _FakeExec:
        prefetch_satisfied_tools = {"get_macro_rates", "get_dxy"}

        async def execute(self, name: str, _args: Any, **_kw: Any) -> dict[str, Any]:
            return {"status": "ok", "tool": name}

    loop = UnifiedAgentLoop(
        llm_client=_GraceClient(),
        tool_executor=_FakeExec(),
        settings={"llm": {"per_turn_timeout_seconds": 480.0}},
        max_tool_turns=3,
        max_turn_wall_clock_seconds=100.0,
    )
    assert loop.per_turn_timeout_seconds == 480.0

    orig_apply = loop._apply_turn_thinking_budget

    def _spy_thinking(*args: Any, **kwargs: Any) -> Any:
        seen_called_for_thinking.append(set(kwargs.get("called_tools", set())))
        return orig_apply(*args, **kwargs)

    monkeypatch.setattr(loop, "_apply_turn_thinking_budget", _spy_thinking)

    # Force immediate wall-clock expiry on turn 0 -> triggers 1 mandatory-only grace turn!
    monkeypatch.setattr(
        ContextBudgetManager,
        "check_turn_budget_limits",
        staticmethod(lambda **_kw: ("wall_clock_governor", None)),
    )
    res = await loop.run_loop(
        session=None,
        system_prompt="sys",
        messages=[{"role": "user", "content": "analyze"}],
        tools=[
            {"name": "get_macro_rates", "input_schema": {"type": "object"}},
            {"name": "submit_fundamental_brief", "input_schema": {"type": "object"}},
        ],
        stage_name="fundamental",
    )
    assert seen_tools_per_turn == [["submit_fundamental_brief"]]
    assert {"get_macro_rates", "get_dxy"}.issubset(seen_called_for_thinking[0])
    assert res.termination_reason in ("completed", "wall_clock_governor")

    # prepare_mandatory_grace_turn returns None when <45s left or no matching tool
    fake_ctx = SimpleNamespace(
        active_tool_name_set={"submit_fundamental_brief"},
        called_tools=set(),
        unpersisted_validation_failures=set(),
        active_tools=[{"name": "get_dxy"}],
    )
    assert ContextBudgetManager.prepare_mandatory_grace_turn(loop, fake_ctx, "fundamental", 100.0, 80.0) is None
    assert ContextBudgetManager.prepare_mandatory_grace_turn(loop, fake_ctx, "fundamental", 200.0, 100.0) is None

    # execute_llm_turn_with_retries skips blind retry when effective_timeout >= 240s
    attempts_to = {"n": 0}

    async def _always_timeout(*_a: Any, **_kw: Any) -> Any:
        attempts_to["n"] += 1
        raise TimeoutError("slow")

    loop_to = UnifiedAgentLoop(llm_client=SimpleNamespace(), max_tool_turns=1)
    monkeypatch.setattr(loop_to, "_invoke_llm_step", _always_timeout)
    monkeypatch.setattr(loop_to, "_try_fallback_swap", lambda *_a, **_kw: False)
    surface: Any = SimpleNamespace(append_event=MagicMock(), derive_messages=lambda **_kw: [])
    resp_to, err_to, _ = await TurnRunner.execute_llm_turn_with_retries(
        harness=loop_to,
        active_surface=surface,
        current_messages=[{"role": "user", "content": "hi"}],
        active_tools=[],
        system_prompt="sys",
        turns=1,
        total_steps=0,
        effective_timeout=480.0,
        stage_name="fundamental",
        phase_latencies={},
        deadline=time.monotonic() + 600.0,
    )
    assert resp_to is None and isinstance(err_to, TimeoutError)
    assert attempts_to["n"] == 1


def test_news_digest_base_helpers_and_debate_timeout_headroom() -> None:
    class _DummyNews(_NewsDigestBase):
        def __init__(self, settings: dict[str, Any]) -> None:
            self.settings = settings

    d_role = _DummyNews({"llm": {"task_roles": {"news_classification": {"batch_size": 10}}}})
    assert d_role._resolve_news_batch_size() == 10
    d_explicit = _DummyNews({"news_classification": {"batch_size": 25}})
    assert d_explicit._resolve_news_batch_size() == 10
    d_default = _DummyNews({})
    assert d_default._resolve_news_batch_size() == 6

    # _resolve_news_call_timeout: no deadline, healthy remaining, expired (<8s)
    assert d_default._resolve_news_call_timeout() == 45.0
    d_default._active_pass_deadline = time.monotonic() + 30.0
    t_rem = d_default._resolve_news_call_timeout()
    assert t_rem is not None and 20.0 <= t_rem <= 30.5
    d_default._active_pass_deadline = time.monotonic() + 2.0
    assert d_default._resolve_news_call_timeout() is None

    # resolve_debate_timeout gives +120s headroom above role per_model_timeout_seconds while preserving {} == 360.0
    assert resolve_debate_timeout({}, None) == 360.0
    judge_cli = SimpleNamespace(
        model="gemini-4-neon",
        task_role="debate_judge",
        thinking_level="xhigh",
        thinking_budget=16000,
        capabilities=SimpleNamespace(supports_native_thinking=True),
    )
    settings_judge = {
        "llm": {
            "per_turn_timeout_seconds": 480.0,
            "task_roles": {"debate_judge": {"per_model_timeout_seconds": 600.0}},
        }
    }
    assert resolve_debate_timeout(settings_judge, judge_cli) >= 720.0


@pytest.mark.asyncio
async def test_remaining_harness_tdc_and_news_deadline_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from monika.application.agent.harness.tool_scheduler import ToolCallRecovery
    from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor

    # 1) ContextBudgetManager.acquire_optional_transport_slot (True branch) + maybe_inject_wall_clock_wrapup (True branch)
    entered: list[bool] = []

    @asynccontextmanager
    async def _slot():
        entered.append(True)
        yield

    slot_cli = SimpleNamespace(supports_transport_slot=True, acquire_transport_slot=_slot)
    async with ContextBudgetManager.acquire_optional_transport_slot(slot_cli):
        assert entered == [True]

    t_val = {"v": 0.0}
    wm = WallClockBudgetManager(budget_seconds=100.0, clock=lambda: t_val["v"])
    t_val["v"] = 85.0
    appended_events: list[dict[str, Any]] = []
    fake_ctx = SimpleNamespace(
        called_tools=set(),
        unpersisted_validation_failures=set(),
        active_surface=SimpleNamespace(append_event=lambda **kw: appended_events.append(kw)),
    )
    fake_h = SimpleNamespace(get_mandatory_tool_for_stage=lambda _s: "submit_fundamental_brief")
    assert ContextBudgetManager.maybe_inject_wall_clock_wrapup(fake_h, fake_ctx, wm, "fundamental") is True
    assert "submit_fundamental_brief" in appended_events[-1]["message"]["content"]
    assert ContextBudgetManager.maybe_inject_wall_clock_wrapup(fake_h, fake_ctx, wm, "fundamental") is False

    # 2) TurnRunner with wall_clock=0 (wall_clock_mgr is None branch)
    class _DoneClient:
        async def generate_content(self, **_kw: Any) -> Any:
            return SimpleNamespace(
                content="done",
                tool_calls=[],
                stop_reason="end_turn",
                is_paid=False,
                usage={"input_tokens": 1, "output_tokens": 1},
            )

    loop_nowall = UnifiedAgentLoop(llm_client=_DoneClient(), max_tool_turns=1, max_turn_wall_clock_seconds=0)
    res_nw = await loop_nowall.run_loop(
        session=None, system_prompt="s", messages=[{"role": "user", "content": "hi"}], tools=[]
    )
    assert res_nw.success is True

    # 3) ToolDispatchCoordinator.execute_planned_tool_call records read error into deferred_read_errors (line 529)
    deferred: list[str] = []
    ctrl = ToolGuardrailController({"denial_breaker_threshold": 3})
    tdc_harness = UnifiedAgentLoop(llm_client=SimpleNamespace(), guardrail_controller=ctrl)
    monkeypatch.setattr(tdc_harness, "_check_safety_fortress", AsyncMock(return_value=None))
    monkeypatch.setattr(
        tdc_harness,
        "_execute_tool_with_financial_shield",
        AsyncMock(
            return_value=ToolCallOutcome(call_id="c_read", name="get_price_history", content="offline", is_error=True)
        ),
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.tool_dispatch_coordinator.check_observed_state_write",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr(
        "monika.application.agent.harness.tool_dispatch_coordinator.emit_pre_tool_call_hook",
        AsyncMock(return_value=None),
    )
    rec = ToolCallRecovery()
    planned = PlannedToolCall(
        call_id="c_read", name="get_price_history", arguments={"symbol": "XAUUSD"}, is_concurrency_safe=True
    )
    rec.register_assistant_tool_calls([{"id": "c_read", "name": "get_price_history", "input": {"symbol": "XAUUSD"}}])
    out = await ToolDispatchCoordinator.execute_planned_tool_call(
        harness=tdc_harness,
        call=planned,
        recovery=rec,
        session=None,
        turns=1,
        effective_max_turns=3,
        effective_approval_cb=None,
        effective_require_approval=False,
        raw_sess_id="s_tdc",
        called_tools=set(),
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"stage_name": "fundamental"},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=3,
        turn_state=SimpleNamespace(turn_id="turn_1", tool_calls_executed=0, failed_tools=[]),
        interrupted_tools=[],
        deferred_read_errors=deferred,
    )
    assert out.is_error is True
    assert deferred == ["get_price_history"]
    assert ctrl.denial_breaker._consecutive_denials == 0

    # 4) News verification_escalation & classification skip optional LLM calls when <8s pass deadline remains
    class _NativeDecisionVerifier:
        supports_native_decisions = True
        provider_name = "typesafe"

        def __init__(self) -> None:
            self.calls = 0

        async def classify_json(self, **_kw: Any) -> Any:
            self.calls += 1
            return None

    proc = NewsDigestProcessor.__new__(NewsDigestProcessor)
    proc.settings = {"news_classification": {"batch_timeout_seconds": 45.0}}
    proc._classification_escalation = SimpleNamespace(classify_json=AsyncMock(return_value=[]))
    native_ver = _NativeDecisionVerifier()
    proc._classification_verifier = native_ver
    proc._active_pass_deadline = time.monotonic() + 2.0  # < 8s -> _resolve_news_call_timeout() returns None
    monkeypatch.setattr(proc, "_build_5day_macro_context", AsyncMock(return_value="ctx"))
    n_item = SimpleNamespace(
        id=99,
        title="CPI shock",
        summary="Inflation jumps unexpectedly",
        impact="HIGH",
        fetched_at=datetime.now(timezone.utc),
    )
    now_utc = datetime.now(timezone.utc)
    assert await proc._reverify_candidates(None, [({"impact": "MEDIUM"}, n_item)], now_utc) == {}
    assert await proc._escalate_low_confidence_items(None, [({"impact": "HIGH"}, n_item)], now_utc) == {}
    await proc._verify_high_medium_boundary(None, [n_item, n_item, n_item])
    assert native_ver.calls == 0

    # Native decision returns None and deadline expires right before fallback call (line 372)
    seq_timeouts = iter([10.0, None])
    monkeypatch.setattr(proc, "_resolve_news_call_timeout", lambda: next(seq_timeouts))
    await proc._verify_high_medium_boundary(None, [n_item, n_item, n_item])
    assert native_ver.calls == 1

    # BREAKING second-pass verifier breaks cleanly when pass deadline expires (classification.py:654)
    b_item = SimpleNamespace(
        id=101,
        title="Emergency Fed rate cut 50bps shocks markets",
        summary="Unexpected emergency central bank easing",
        source="Reuters",
        published_at=now_utc,
        impact=None,
        sentiment=None,
        currency_tags=None,
        prefilter_flags=None,
        key_data_point=None,
        fetched_at=now_utc,
    )
    fake_macro = SimpleNamespace(
        get_unclassified_news_items=AsyncMock(return_value=[b_item]),
        count_news_items_by_impact=AsyncMock(return_value=0),
        get_economic_calendar=AsyncMock(return_value=[]),
        get_recent_news_items=AsyncMock(return_value=[]),
    )
    fake_data = SimpleNamespace(
        get_system_config=AsyncMock(return_value=None),
        set_system_config=AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.application.analysis.prefetch.news_digest.classification.get_macro_data_port",
        lambda _s: fake_macro,
    )
    monkeypatch.setattr(
        "monika.application.analysis.prefetch.news_digest.classification.get_analysis_data_port",
        lambda _s: fake_data,
    )
    proc_brk = NewsDigestProcessor.__new__(NewsDigestProcessor)
    proc_brk.settings = {"news_classification": {"batch_timeout_seconds": 45.0, "max_pass_seconds": 120.0}}
    proc_brk._classifier = SimpleNamespace(
        supports_native_decisions=False,
        classify_json=AsyncMock(return_value=[{"index": 1, "news_id": 101, "impact": "BREAKING", "confidence": 0.95}]),
    )
    proc_brk._flash_lite = proc_brk._classifier
    proc_brk._classification_escalation = proc_brk._classifier
    proc_brk._classification_verifier = SimpleNamespace(
        supports_native_decisions=False,
        classify_json=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(proc_brk, "_get_recent_classified_titles", AsyncMock(return_value=[]))
    monkeypatch.setattr(proc_brk, "_build_5day_macro_context", AsyncMock(return_value="ctx"))
    monkeypatch.setattr(proc_brk, "_get_calendar_impact_priors", AsyncMock(return_value={}))
    monkeypatch.setattr(
        proc_brk, "_validate_classification_batch", AsyncMock(side_effect=lambda _s, res, *_a: list(res))
    )
    monkeypatch.setattr(proc_brk, "_detect_under_classification_candidates", lambda *_a: [])
    monkeypatch.setattr(proc_brk, "_verify_high_medium_boundary", AsyncMock())
    monkeypatch.setattr(proc_brk, "_track_classification_metrics", AsyncMock())
    monkeypatch.setattr(proc_brk, "_resolve_news_call_timeout", lambda: None)
    monkeypatch.setattr("monika.application.analysis.prefetch.news_digest.classification.commit_session", AsyncMock())
    monkeypatch.setattr(
        "monika.application.analytics.news_classification_tracker.snapshot_classification_for_tracking", AsyncMock()
    )
    cnt_brk = await proc_brk.classify_unscored_news(SimpleNamespace())
    assert cnt_brk == 1
    proc_brk._classification_verifier.classify_json.assert_not_called()


@pytest.mark.asyncio
async def test_batch_denial_aggregation_and_breaker_no_self_increment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify batch denials count at most 1 per batch, reset on advancing success, and never self-increment when tripped."""
    from types import SimpleNamespace
    from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
    from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome, ToolCallRecovery
    from monika.application.agent.harness.tool_shield_executor import ToolShieldExecutor
    from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController

    ctrl = ToolGuardrailController({"denial_breaker_threshold": 5})

    _DummyHarness_exec = SimpleNamespace(
        get_tool_schema=lambda name: (
            {
                "type": "object",
                "properties": {"symbol": {"type": "string"}},
                "required": ["symbol"],
                "additionalProperties": False,
            }
            if name == "get_market_quote"
            else None
        )
    )

    class _DummyHarness:
        def __init__(self, controller: ToolGuardrailController) -> None:
            self.guardrail_controller = controller
            self.tool_executor = _DummyHarness_exec
            self.compactor = None
            self.journal = None
            self.stall_guard = SimpleNamespace(check_stall=lambda: (False, False, ""))
            self.pre_tool_hooks: list[Any] = []
            self.post_tool_hooks: list[Any] = []

        @staticmethod
        def _maybe_extend_elastic_turns(**_kw: Any) -> tuple[int, int]:
            return (10, 50)

        @staticmethod
        def _is_mandatory_stage_tool(name: str, stage: str) -> bool:
            return name == "submit_fundamental_brief" and stage == "fundamental"

        @staticmethod
        async def _check_safety_fortress(*_a: Any, **_kw: Any) -> Any:
            return None

        @staticmethod
        def compute_tool_signature(name: str, args: dict[str, Any]) -> str:
            return f"{name}:{sorted(args.items())}"

        @staticmethod
        async def _execute_tool_with_financial_shield(**_kw: Any) -> ToolCallOutcome:
            return ToolCallOutcome(call_id="x", name="get_market_quote", content='{"price": 1.0}', is_error=False)

        @staticmethod
        def _record_tool_success_side_effects(**_kw: Any) -> ToolCallOutcome:
            return ToolCallOutcome(call_id="x", name="get_market_quote", content='{"price": 1.0}', is_error=False)

        @staticmethod
        def _is_cancel_requested(_ev: Any) -> bool:
            return False

        @staticmethod
        def _is_tool_concurrency_safe(_name: str) -> bool:
            return True

        @staticmethod
        def _detect_intra_batch_dependencies(calls: list[PlannedToolCall]) -> list[PlannedToolCall]:
            return calls

        @staticmethod
        def get_mandatory_tool_for_stage(_stage: str) -> str:
            return "submit_fundamental_brief"

        @staticmethod
        def _process_and_append_tool_outcomes(
            *, outcomes: list[ToolCallOutcome], tool_calls_made: int, escalation_steps: int, **_kw: Any
        ) -> tuple[int, int]:
            return tool_calls_made + len(outcomes), escalation_steps + 1

        async def _execute_planned_tool_call(self, **kw: Any) -> ToolCallOutcome:
            return await ToolDispatchCoordinator.execute_planned_tool_call(self, **kw)

    harness = _DummyHarness(ctrl)

    # 1) Direct deferred vs immediate _record_batch_or_immediate_denial & validate_schema_and_repair
    ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, "web_search", None)
    assert ctrl.denial_breaker._consecutive_denials == 1
    ctrl.denial_breaker.reset()

    deferred: list[str] = []
    rec_schema = ToolCallRecovery()
    schema_blk = await ToolShieldExecutor.validate_schema_and_repair(
        harness=harness,
        call=PlannedToolCall(call_id="c1", name="get_market_quote", arguments={}, is_concurrency_safe=True),
        args_dict={},
        active_exec=_DummyHarness_exec,
        dynamic_tool_schemas=None,
        turns=1,
        stage_ctx="fundamental",
        unpersisted_validation_failures=set(),
        recovery=rec_schema,
        assistant_text="",
        target_symbol=None,
        deferred_batch_denials=deferred,
    )
    assert schema_blk is not None and schema_blk.is_error is True
    assert deferred == ["get_market_quote"]
    assert ctrl.denial_breaker._consecutive_denials == 0

    # 2) Guardrail rejection when tripped does NOT self-increment counter
    for _ in range(5):
        ctrl.record_denial()
    assert ctrl.denial_breaker._consecutive_denials == 5
    tripped_outcome = await ToolDispatchCoordinator.execute_planned_tool_call(
        harness=harness,
        call=PlannedToolCall(
            call_id="t1", name="get_market_quote", arguments={"symbol": "EURUSD"}, is_concurrency_safe=True
        ),
        recovery=ToolCallRecovery(),
        session=None,
        turns=1,
        effective_max_turns=10,
        effective_approval_cb=None,
        effective_require_approval=False,
        raw_sess_id=None,
        called_tools=[],
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"stage_name": "fundamental"},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=2,
        turn_state=SimpleNamespace(),
        interrupted_tools=[],
        dynamic_tool_schemas=None,
        deferred_batch_denials=None,
    )
    assert tripped_outcome.is_error is True
    assert "submit_fundamental_brief" in tripped_outcome.content
    assert ctrl.denial_breaker._consecutive_denials == 5

    # 3) Batch dispatch: 5 denials + 1 already_executed (suppressed) => increments by exactly 1
    ctrl.denial_breaker.reset()

    async def batch_exec_suppressed(**kw: Any) -> ToolCallOutcome:
        call = kw["call"]
        deferred_list = kw["deferred_batch_denials"]
        if call.name == "get_candles":
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content='{"status": "already_executed"}',
                is_error=False,
            )
        ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_list)
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content='{"error": "blocked"}', is_error=True)

    monkeypatch.setattr(harness, "_execute_planned_tool_call", batch_exec_suppressed)
    surface = SimpleNamespace(append_tool_result=lambda *_a, **_kw: None, append_event=lambda *_a, **_kw: None)

    def _make_ctx() -> SimpleNamespace:
        return SimpleNamespace(
            session=None,
            stage_name="fundamental",
            turns=1,
            total_steps=1,
            cycle_id="c1",
            cancel_event=None,
            active_surface=surface,
            effective_parallel_calls=4,
            base_max_turns=10,
            effective_max_turns=10,
            elastic_max_turns_ceiling=12,
            max_total_steps=50,
            stall_reminders_sent=0,
            dedup_refunds_used=0,
            effective_approval_cb=None,
            effective_require_approval=False,
            raw_sess_id=None,
            called_tools=[],
            prefetch_tools=set(),
            unpersisted_validation_failures=set(),
            merged_guard_ctx={"stage_name": "fundamental"},
            seen_signatures=set(),
            signature_counts={},
            repeat_suppress_threshold=2,
            turn_state=SimpleNamespace(stop_gate_context=SimpleNamespace(has_unverified_file_edits=False)),
            interrupted_tools=[],
            dynamic_tool_schemas=None,
            dynamic_promoted_lru=[],
            active_tools=[],
            active_tool_name_set=set(),
            max_tool_result_chars=8000,
            tool_calls_made=0,
            escalation_steps=0,
            target_symbol_ctx=None,
            loop_executor=None,
            phase_latencies={},
            final_text="",
        )

    tool_calls_batch = [{"id": f"d{i}", "name": "web_search", "input": {"query": f"q{i}"}} for i in range(5)] + [
        {"id": "s1", "name": "get_candles", "input": {"symbol": "EURUSD"}}
    ]

    await ToolDispatchCoordinator.dispatch_tool_batch(harness, _make_ctx(), tool_calls_batch, "")
    assert ctrl.denial_breaker._consecutive_denials == 1

    # 4) Batch dispatch: 5 denials + 1 advancing success => 0 new denials (resets/no-op)
    ctrl.denial_breaker.reset()

    async def batch_exec_with_advancing_success(**kw: Any) -> ToolCallOutcome:
        call = kw["call"]
        deferred_list = kw["deferred_batch_denials"]
        if call.name == "get_market_quote":
            return ToolCallOutcome(call_id=call.call_id, name=call.name, content='{"bid": 1.08}', is_error=False)
        ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_list)
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content='{"error": "blocked"}', is_error=True)

    monkeypatch.setattr(harness, "_execute_planned_tool_call", batch_exec_with_advancing_success)
    tool_calls_adv = [{"id": f"d{i}", "name": "web_search", "input": {"query": f"q{i}"}} for i in range(5)] + [
        {"id": "ok1", "name": "get_market_quote", "input": {"symbol": "EURUSD"}}
    ]
    await ToolDispatchCoordinator.dispatch_tool_batch(harness, _make_ctx(), tool_calls_adv, "")
    assert ctrl.denial_breaker._consecutive_denials == 0

    # 5) Batch dispatch: quota_exceeded is NOT advancing => increments by 1
    ctrl.denial_breaker.reset()

    async def batch_exec_quota(**kw: Any) -> ToolCallOutcome:
        call = kw["call"]
        deferred_list = kw["deferred_batch_denials"]
        if call.name == "get_candles":
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content='{"status": "quota_exceeded"}',
                is_error=False,
            )
        ToolDispatchCoordinator._record_batch_or_immediate_denial(harness, call.name, deferred_list)
        return ToolCallOutcome(call_id=call.call_id, name=call.name, content='{"error": "blocked"}', is_error=True)

    monkeypatch.setattr(harness, "_execute_planned_tool_call", batch_exec_quota)
    await ToolDispatchCoordinator.dispatch_tool_batch(harness, _make_ctx(), tool_calls_batch, "")
    assert ctrl.denial_breaker._consecutive_denials == 1

    # 6) Interactive HITL pending_operator_approval early yield + malformed/unrelated string edge branches
    assert (
        ToolDispatchCoordinator._outcomes_have_pending_approval(
            [
                ToolCallOutcome(call_id="p1", name="read_file", content="plain ok", is_error=False),
                ToolCallOutcome(
                    call_id="p2",
                    name="write_file",
                    content='{"status": "ok", "note": "pending_operator_approval"}',
                    is_error=False,
                ),
            ]
        )
        is False
    )
    assert (
        ToolDispatchCoordinator._outcomes_have_pending_approval(
            [ToolCallOutcome(call_id="p3", name="write_file", content="pending_operator_approval: raw", is_error=False)]
        )
        is True
    )

    async def batch_exec_hitl(**kw: Any) -> ToolCallOutcome:
        call = kw["call"]
        return ToolCallOutcome(
            call_id=call.call_id,
            name=call.name,
            content='{"status": "pending_operator_approval", "action_id": "a1"}',
            is_error=False,
        )

    monkeypatch.setattr(harness, "_execute_planned_tool_call", batch_exec_hitl)
    hitl_ctx = _make_ctx()
    hitl_ctx.merged_guard_ctx = {"stage_name": "chat", "interactive_chat": True}
    hitl_res = await ToolDispatchCoordinator.dispatch_tool_batch(
        harness, hitl_ctx, [{"id": "h1", "name": "write_file", "input": {}}], ""
    )
    assert hitl_res.action == "break"
    assert hitl_res.termination_reason == "pending_operator_approval"
