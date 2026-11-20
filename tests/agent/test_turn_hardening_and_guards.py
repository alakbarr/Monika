# ==============================================================================
# File: tests/agent/test_turn_hardening_and_guards.py
# ==============================================================================

import asyncio
import os
import time
import pytest
from unittest.mock import AsyncMock, patch

from monika.application.agent.repetition_guard import (
    is_runaway_repetition,
    is_repetition_dominated,
    sanitize_repetition_in_transcript,
    REPETITION_LOOP_INTERRUPTED,
)
from monika.application.agent.empty_response_guard import (
    EmptyResponseGuard,
    MAX_CONSECUTIVE_EMPTY_FOR_FAILOVER,
)
from monika.application.agent.scratchpad_guard import (
    has_incomplete_scratchpad,
    extract_reasoning_and_content,
    close_dangling_scratchpad,
)
from monika.application.agent.estop import (
    arm_estop,
    disarm_estop,
    is_estop_active,
    check_estop_or_raise,
    ESTOPActiveError,
    get_estop_details,
)
from monika.application.agent.turn_preflight_gate import (
    WallClockBudgetManager,
    TurnPreflightGate,
    RUN_BUDGET_WRAPUP_NOTICE,
)
from monika.application.agent.turn_tool_round import (
    TurnToolRoundCoordinator,
    ToolCallSpec,
)
from monika.infrastructure.credentials.credential_pool import (
    CredentialPool,
    CredentialStatus,
    KeyHealth,
)
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.providers.capabilities import get_model_capabilities


@pytest.fixture(autouse=True)
def isolate_estop_to_tmp(tmp_path, monkeypatch):
    """Isolate ESTOP sentinel file to temporary test directory."""
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
    yield
    disarm_estop()


# ==============================================================================
# 1. Repetition Guard Tests
# ==============================================================================


def test_repetition_guard_normal_text():
    normal_text = (
        "The market is currently trending upwards due to strong US labor data. EURUSD is holding above 1.0850."
    )
    assert not is_repetition_dominated(normal_text)
    assert not is_runaway_repetition(normal_text)


def test_repetition_guard_runaway_loop():
    repeated_phrase = "Buy EURUSD at 1.0850 with tight stop loss at 1.0820 and take profit at 1.0920. "
    # Repeat until it's over 400 characters and dominated
    runaway_text = repeated_phrase * 8
    assert is_repetition_dominated(runaway_text)
    assert is_runaway_repetition(runaway_text)


def test_repetition_guard_tabular_sql_discrimination():
    # 30 lines of SQL insert with varied values
    sql_lines = [
        f"INSERT INTO market_quotes VALUES ('EURUSD', {1.0800 + i * 0.001:.4f}, '{time.time() + i}');"
        for i in range(30)
    ]
    sql_text = "\n".join(sql_lines)
    # Even if long, distinct line ratio is high so it should NOT be flagged as runaway repetition
    assert not is_runaway_repetition(sql_text)


def test_repetition_guard_transcript_immunization():
    repeated_phrase = "Repeating analysis loop text over and over again without stopping now. " * 8
    messages = [
        {"role": "user", "content": "What is EURUSD doing?"},
        {"role": "assistant", "content": repeated_phrase},
    ]
    immunized = sanitize_repetition_in_transcript(messages, repeated_phrase)
    assert immunized[-1]["content"] == REPETITION_LOOP_INTERRUPTED


# ==============================================================================
# 2. Empty Response Guard Tests
# ==============================================================================


def test_empty_response_guard_consecutive_tracking():
    guard = EmptyResponseGuard(cost_threshold_usd=0.25)

    # 1st empty response: eligible for retry
    count1 = guard.record_empty_response("openai", "gpt-4o", "stop")
    assert count1 == 1
    can_retry, reason = guard.evaluate_retry_eligibility(
        "openai", "gpt-4o", "stop", current_attempt=0, max_configured_retries=3
    )
    assert can_retry is True

    # 2nd consecutive empty: failover immediately
    count2 = guard.record_empty_response("openai", "gpt-4o", "stop")
    assert count2 == 2
    can_retry, reason = guard.evaluate_retry_eligibility(
        "openai", "gpt-4o", "stop", current_attempt=1, max_configured_retries=3
    )
    assert can_retry is False
    assert "Deterministic empty response limit reached" in reason


def test_empty_response_guard_cost_clamping():
    guard = EmptyResponseGuard(cost_threshold_usd=0.20)

    # Low cost prompt: allows 3 retries
    can_retry, _ = guard.evaluate_retry_eligibility(
        "anthropic",
        "claude-3-5-sonnet",
        "stop",
        current_attempt=0,
        max_configured_retries=3,
        estimated_input_cost_usd=0.05,
    )
    assert can_retry is True

    # High cost prompt: clamped to 1 retry
    can_retry, reason = guard.evaluate_retry_eligibility(
        "anthropic",
        "claude-3-5-sonnet",
        "stop",
        current_attempt=1,
        max_configured_retries=3,
        estimated_input_cost_usd=0.50,
    )
    assert can_retry is False
    assert "Retry attempts exhausted" in reason


# ==============================================================================
# 3. Scratchpad Guard Tests
# ==============================================================================


def test_scratchpad_guard_incomplete_tag():
    truncated = "Let me think about this trade setup.\n<think>\nLooking at H4 liquidity pool around 1.0850..."
    assert has_incomplete_scratchpad(truncated) is True

    closed = "Let me think.\n<think>\nAll liquidity swept.\n</think>\nSell EURUSD now."
    assert has_incomplete_scratchpad(closed) is False


def test_scratchpad_guard_extraction():
    content = "Initiating analysis.\n<think>\nSMC Orderblock active.\n</think>\nTrade signal: BUY."
    reasoning, visible, is_inc = extract_reasoning_and_content(content)
    assert reasoning == "SMC Orderblock active."
    assert "Trade signal: BUY." in visible
    assert "<think>" not in visible
    assert is_inc is False


def test_scratchpad_guard_close_dangling():
    dangling = "<think>\nThinking about rate cuts..."
    fixed = close_dangling_scratchpad(dangling)
    assert "</think>" in fixed
    assert not has_incomplete_scratchpad(fixed)


def test_scratchpad_guard_cognitive_anatomy_lifecycle():
    # 1. Incomplete tag detection
    truncated = "Summary:\n<cognitive_anatomy>\n[ROLE]: Senior Macro Strategist\n[TASK]: Rate cut preview"
    assert has_incomplete_scratchpad(truncated) is True

    # 2. Synthetic closing of dangling tag
    fixed = close_dangling_scratchpad(truncated)
    assert "</cognitive_anatomy>" in fixed
    assert not has_incomplete_scratchpad(fixed)

    # 3. Clean extraction of reasoning vs visible content
    full = (
        "Overview:\n"
        "<cognitive_anatomy>\n"
        "[ROLE]: SMC Specialist\n"
        "[REASONING]: Orderblock test at 1.0850\n"
        "[STOP CONDITIONS]: Invalidation at 1.0820\n"
        "</cognitive_anatomy>\n"
        "Execution bias: BULLISH EURUSD."
    )
    reasoning, visible, is_inc = extract_reasoning_and_content(full)
    assert is_inc is False
    assert "[ROLE]: SMC Specialist" in (reasoning or "")
    assert "[STOP CONDITIONS]: Invalidation at 1.0820" in (reasoning or "")
    assert "<cognitive_anatomy>" not in visible
    assert "</cognitive_anatomy>" not in visible
    assert "Execution bias: BULLISH EURUSD." in visible


# ==============================================================================
# 4. ESTOP Sentinel Tests
# ==============================================================================


def test_estop_lifecycle():
    # Clean state before test
    disarm_estop()
    assert not is_estop_active()

    # Arm ESTOP
    path = arm_estop(reason="Flash crash test", actor="unit_test")
    assert is_estop_active()
    assert path.exists()

    details = get_estop_details()
    assert details is not None
    assert details.get("reason") == "Flash crash test"
    assert details.get("actor") == "unit_test"

    with pytest.raises(ESTOPActiveError):
        check_estop_or_raise("Order Execution")

    # Disarm ESTOP
    assert disarm_estop() is True
    assert not is_estop_active()


# ==============================================================================
# 5. Turn Preflight Gate Tests
# ==============================================================================


def test_preflight_context_floor():
    ok, _ = TurnPreflightGate.validate_context_floor(context_window=128000, estimated_required_tokens=4096)
    assert ok is True

    fail, msg = TurnPreflightGate.validate_context_floor(context_window=2048, estimated_required_tokens=4096)
    assert fail is False
    assert "Context floor violation" in msg


def test_preflight_compression_progress():
    # Meaningful 50% reduction
    assert TurnPreflightGate.compression_warrants_another_pass(10000, 5000, min_reduction_ratio=0.05) is True

    # Negligible 1% reduction -> blocked
    assert TurnPreflightGate.compression_warrants_another_pass(10000, 9950, min_reduction_ratio=0.05) is False


def test_wall_clock_budget_wrapup():
    budget = WallClockBudgetManager(budget_seconds=1.0, wrapup_ratio=0.80)
    assert not budget.should_inject_wrapup()

    # Simulate time lapse by shifting start_time
    budget.start_time = time.time() - 0.85
    assert budget.should_inject_wrapup() is True

    notice = budget.get_wrapup_notice()
    assert RUN_BUDGET_WRAPUP_NOTICE == notice

    budget.mark_wrapup_injected()
    assert not budget.should_inject_wrapup()


# ==============================================================================
# 6. Turn Tool Round & Persist-Before-Execute Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_turn_tool_round_persist_before_execute_failure():
    # If persistence fails, coordinator fails closed and tool executor is NEVER called
    mock_persist = AsyncMock(return_value=False)
    mock_executor = AsyncMock()

    coordinator = TurnToolRoundCoordinator(persist_callback=mock_persist)
    raw_calls = [{"id": "c1", "function": {"name": "place_order", "arguments": '{"symbol": "EURUSD"}'}}]

    verdict = await coordinator.execute_tool_round(raw_calls, mock_executor)

    assert verdict.action == "break"
    assert verdict.persistence_failed is True
    # The crucial invariant: tool was NEVER executed!
    mock_executor.assert_not_called()


@pytest.mark.asyncio
async def test_turn_tool_round_persist_before_execute_success():
    mock_persist = AsyncMock(return_value=True)
    mock_executor = AsyncMock(return_value={"status": "order_placed"})

    coordinator = TurnToolRoundCoordinator(persist_callback=mock_persist)
    raw_calls = [{"id": "c1", "function": {"name": "place_order", "arguments": '{"symbol": "EURUSD"}'}}]

    verdict = await coordinator.execute_tool_round(raw_calls, mock_executor)

    assert verdict.action == "continue"
    assert verdict.persistence_failed is False
    assert len(verdict.tool_results) == 1
    assert "order_placed" in verdict.tool_results[0]["content"]
    mock_executor.assert_called_once_with("place_order", {"symbol": "EURUSD"})


@pytest.mark.asyncio
async def test_turn_tool_round_estop_halts():
    arm_estop("Test Halt", actor="pytest")
    try:
        mock_persist = AsyncMock(return_value=True)
        mock_executor = AsyncMock()

        coordinator = TurnToolRoundCoordinator(persist_callback=mock_persist)
        raw_calls = [{"id": "c1", "function": {"name": "place_order", "arguments": "{}"}}]

        verdict = await coordinator.execute_tool_round(raw_calls, mock_executor)
        assert verdict.action == "break"
        assert "Emergency Stop" in (verdict.halt_reason or "")
        mock_executor.assert_not_called()
    finally:
        disarm_estop()


# ==============================================================================
# 7. Credential Pool Resilience Enhancements Tests
# ==============================================================================


def test_credential_pool_status_and_sibling_propagation():
    pool = CredentialPool(auto_init_env=False, rotation_strategy="round_robin")

    # Register same key under two providers to test sibling propagation
    shared_key = "sk-shared-key-test-12345"
    pool.add_key("openai", shared_key)
    pool.add_key("openrouter", shared_key)

    k1 = pool._pools["openai"][0]
    k2 = pool._pools["openrouter"][0]

    assert k1.status == CredentialStatus.STATUS_OK
    assert k2.status == CredentialStatus.STATUS_OK

    # Report rate limit on openai -> should propagate to openrouter sibling
    pool.report_rate_limit("openai", shared_key, cooldown_seconds=120.0)

    assert k1.status == CredentialStatus.STATUS_EXHAUSTED
    assert k2.status == CredentialStatus.STATUS_EXHAUSTED
    assert k1.is_in_cooldown
    assert k2.is_in_cooldown


def test_credential_pool_rotation_strategies():
    pool = CredentialPool(auto_init_env=False, rotation_strategy="fill_first")
    pool.add_key("testprov", "key_A")
    pool.add_key("testprov", "key_B")

    # fill_first should always pick key_A until key_A is in cooldown
    assert pool.get_key("testprov") == "key_A"
    assert pool.get_key("testprov") == "key_A"

    # Put key_A in cooldown -> should pick key_B
    pool.report_rate_limit("testprov", "key_A", cooldown_seconds=60.0)
    assert pool.get_key("testprov") == "key_B"


# ==============================================================================
# 8. Modern Capabilities & Prompt Caching 4-Breakpoint Tests
# ==============================================================================


def test_capabilities_modern_models():
    # User specified modern models:
    sonnet5 = get_model_capabilities("claude-sonnet-5")
    assert sonnet5.supports_caching is True
    assert sonnet5.max_output_tokens == 32768

    gemini38 = get_model_capabilities("gemini-3.8-flash")
    assert gemini38.supports_caching is True
    assert gemini38.context_window == 2097152

    gpt6 = get_model_capabilities("gpt-6-astra")
    assert gpt6.supports_caching is True
    assert gpt6.context_window == 500000

    deepseek_v4 = get_model_capabilities("deepseek-v4-pro")
    assert deepseek_v4.supports_caching is True
    assert deepseek_v4.max_output_tokens == 32768


def test_prompt_caching_4breakpoint():
    mgr = CacheBreakpointManager()
    messages = [
        {"role": "user", "content": "Analyze GBPUSD."},
        {"role": "assistant", "content": "Checking market structure."},
        {
            "role": "assistant",
            "content": "Calling tool",
            "tool_calls": [{"id": "c1", "function": {"name": "get_quote"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "1.2750"},
        {"role": "user", "content": "Also check EURUSD."},
    ]

    # Main agent cache uses 1h TTL without exceeding Anthropic's 4-breakpoint budget
    sys_blocks = mgr.wrap_system_tiers(
        tier1_immutable="You are Monika Trading Agent.",
        tier2_session_stable="Tools: get_quote, place_order.",
        tier3_cycle_stable="Market session: LONDON. Open positions: 2.",
        ttl="1h",
    )
    cached_msgs = mgr.apply_to_messages(messages=messages, ttl="1h")

    assert len(sys_blocks) == 2
    assert sys_blocks[0]["cache_control"]["ttl"] == "1h"
    assert sys_blocks[1]["cache_control"]["ttl"] == "1h"
    msg_bp_ttls = [
        b["cache_control"]["ttl"]
        for m in cached_msgs
        if isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and "cache_control" in b
    ]
    assert msg_bp_ttls == ["1h"]

    # Subagent TTL demotion uses 5m TTL
    sub_blocks = mgr.wrap_system_tiers(tier1_immutable="Short worker prompt", ttl="5m")
    sub_msgs = mgr.apply_to_messages(messages=messages, ttl="5m")
    assert sub_blocks[-1]["cache_control"]["ttl"] == "5m"
    sub_msg_ttls = [
        b["cache_control"]["ttl"]
        for m in sub_msgs
        if isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and "cache_control" in b
    ]
    assert sub_msg_ttls == ["5m"]


# ==============================================================================
# 9. Harness Modular Turn Protection Integration Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_harness_scratchpad_guard_integration():
    """Verify AgentHarness automatically closes dangling <think> tag and extracts reasoning."""
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness

    mock_client = AsyncMock()
    mock_client.provider_name = "anthropic"
    mock_client.model = "claude-sonnet-5"
    harness = AgentHarness(llm_client=mock_client)

    # Simulate response with unclosed reasoning tag
    class MockBlock:
        def __init__(self, t, text):
            self.type = t
            self.text = text

    class MockResponse:
        content = [MockBlock("text", "<think>Internal market hypothesis: trend is bullish without close tag")]
        stop_reason = "end_turn"

    blocks, stop_reason, reasoning, in_tok, out_tok, c_tok, th_tok = harness._normalize_response_content(MockResponse())
    # Verify scratchpad tag was auto-closed and reasoning was cleanly extracted
    assert reasoning is not None
    assert "Internal market hypothesis: trend is bullish" in reasoning
    assert stop_reason == "end_turn"


@pytest.mark.asyncio
async def test_harness_empty_response_guard_integration():
    """Verify EmptyResponseGuard tracks consecutive empty responses in AgentHarness."""
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop as AgentHarness

    mock_client = AsyncMock()
    mock_client.provider_name = "openai"
    mock_client.model = "gpt-6-astra"
    harness = AgentHarness(llm_client=mock_client)

    class MockEmptyOpenAIResponse:
        choices = []

    with pytest.raises(ValueError, match="choices.*empty"):
        harness._normalize_response_content(MockEmptyOpenAIResponse())

    # Consecutive empty count must be 1
    key = ("openai", "gpt-6-astra", "empty_choices")
    assert harness.empty_response_guard._consecutive_empty_counts.get(key) == 1


@pytest.mark.asyncio
async def test_harness_readonly_replay_cache_integration():
    """Verify ReadOnlyReplayCache stores and returns cached outputs for idempotent read tools."""
    from monika.application.agent.readonly_replay_cache import ReadOnlyReplayCache

    cache = ReadOnlyReplayCache.get_instance()
    cache.clear()

    tool_name = "get_historical_rates"
    tool_args = {"symbol": "EURUSD", "timeframe": "H1", "count": 100}
    mock_result = {"rates": [1.0850, 1.0855, 1.0860]}

    # First call - cache miss
    assert cache.get(tool_name, tool_args) is None

    # Put in cache
    cache.put(tool_name, tool_args, mock_result, ttl_seconds=60.0)

    # Second call - cache hit
    cached_val = cache.get(tool_name, tool_args)
    assert cached_val == mock_result
    assert cache.stats["hits"] >= 1


@pytest.mark.asyncio
async def test_harness_socket_lifecycle_guard_cleanup():
    """Verify socket_lifecycle_guard graveyard drains cleanly on harness completion."""
    import socket
    from monika.application.agent.socket_lifecycle_guard import (
        clear_socket_graveyard,
        retire_socket_ownership_safe,
        get_socket_guard_diagnostics,
    )

    # Create dummy socket and retire it
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    retire_socket_ownership_safe(s)

    diag = get_socket_guard_diagnostics()
    assert diag["graveyard_size"] >= 1

    cleared = clear_socket_graveyard()
    assert cleared >= 1
    assert get_socket_guard_diagnostics()["graveyard_size"] == 0


@pytest.mark.asyncio
async def test_harness_modular_stop_gates_rejection():
    """Verify TradingRiskStopGate and CodeVerifyStopGate intercept unverified actions."""
    from monika.application.agent.turn_stop_gates import apply_stop_gates, StopGateContext

    # Test 1: Action declared in text without registered proposed_actions
    ctx = StopGateContext(turn_id="turn_1")
    unregistered_text = "My decision: BUY EURUSD immediately at market price."
    can_proceed, msg = apply_stop_gates(unregistered_text, ctx)
    assert can_proceed is False
    assert "Financial Safety Invariant" in msg

    # Test 2: Valid registered action passes
    ctx.proposed_actions = [{"action": "buy", "symbol": "EURUSD", "entry_price": 1.0850, "sl": 1.0800, "tp": 1.0950}]
    can_proceed_valid, msg_valid = apply_stop_gates(unregistered_text, ctx)
    assert can_proceed_valid is True
    assert msg_valid is None

    # Test 3: Invalid SL distance on BUY (SL >= entry)
    ctx.proposed_actions = [{"action": "buy", "symbol": "EURUSD", "entry_price": 1.0850, "sl": 1.0890, "tp": 1.0950}]
    can_proceed_bad_sl, msg_bad_sl = apply_stop_gates(unregistered_text, ctx)
    assert can_proceed_bad_sl is False
    assert "has SL (1.089) above or at entry" in msg_bad_sl


def test_chat_streaming_scratchpad_guard_integration():
    """Verify chat streaming auto-closes incomplete reasoning tags before saving to history."""
    from monika.application.agent.scratchpad_guard import close_dangling_scratchpad

    stream_text = "Berikut analisis kami:<think>Menghitung pivot point EURUSD..."
    sanitized = close_dangling_scratchpad(stream_text)
    assert "</think>" in sanitized
