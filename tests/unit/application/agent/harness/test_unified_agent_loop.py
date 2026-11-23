# ==============================================================================
# Package: tests.agent
# File: test_unified_agent_loop.py
# ==============================================================================

"""
Unit and invariant tests for UnifiedAgentLoop.
Covers:
1. Turn/step lifecycle with SessionSurface event recording.
2. In-step retry without turn penalties on transient errors.
3. Anti-orphan tool result synthesis on execution failures.
4. Financial shield protection and broker reconciliation trigger on in-flight interruptions.
5. Mapping protocol compatibility for AgentExecutionResult.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest

from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.unified_agent_loop import (
    AgentExecutionResult,
    UnifiedAgentLoop,
)


class MockLLMResponse:
    def __init__(self, content, tool_calls=None, usage=None, stop_reason="stop"):
        self.content = content
        self.tool_calls = tool_calls or []
        self.usage = usage or MagicMock(
            input_tokens=100, output_tokens=50, thinking_tokens=0, cache_read_input_tokens=0
        )
        self.stop_reason = stop_reason


@pytest.mark.asyncio
async def test_unified_agent_loop_direct_text_generation():
    """Verify single turn text generation without tool calls records proper surface events."""
    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(
        return_value=MockLLMResponse(content="Analysis complete: EURUSD looks bullish.")
    )

    loop = UnifiedAgentLoop(llm_client=mock_client)
    messages = [{"role": "user", "content": "Analyze EURUSD"}]

    res = await loop.run_loop(
        session=None,
        system_prompt="You are an expert financial analyst.",
        messages=messages,
        tools=[],
        max_turns=5,
    )

    assert res.success is True
    assert res.turns == 1
    assert res.steps == 1
    assert res.tool_calls_made == 0
    assert "EURUSD looks bullish" in res.final_text
    assert res["final_text"] == res.final_text  # Mapping protocol check
    assert res.surface is not None

    # Check surface events
    event_types = [ev.event_type for ev in res.surface.log]
    assert "system/message" in event_types
    assert "user/message" in event_types
    assert "turn/start" in event_types
    assert "step/start" in event_types
    assert "assistant/message" in event_types
    assert "turn/end" in event_types


@pytest.mark.asyncio
async def test_unified_agent_loop_multi_turn_tool_execution():
    """Verify multi-turn tool execution loop continues and records tool results."""
    # Turn 1: Emit tool call
    tc = MagicMock()
    tc.id = "call_price_1"
    tc.function = MagicMock()
    tc.function.name = "get_price"
    tc.function.arguments = '{"symbol": "EURUSD"}'
    resp_turn_1 = MockLLMResponse(content="", tool_calls=[tc])

    # Turn 2: Conclude with text
    resp_turn_2 = MockLLMResponse(content="Final price is 1.0850.")

    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(side_effect=[resp_turn_1, resp_turn_2])

    mock_executor = MagicMock()
    mock_executor.execute = AsyncMock(return_value={"symbol": "EURUSD", "bid": 1.0850, "ask": 1.0852})

    loop = UnifiedAgentLoop(llm_client=mock_client, tool_executor=mock_executor)
    messages = [{"role": "user", "content": "Check price"}]

    res = await loop.run_loop(
        session=None,
        system_prompt="System instructions",
        messages=messages,
        tools=[{"name": "get_price"}],
        max_turns=5,
    )

    assert res.success is True
    assert res.turns == 2
    assert res.tool_calls_made == 1
    assert "1.0850" in res.final_text
    mock_executor.execute.assert_called_once_with("get_price", {"symbol": "EURUSD"})

    # Check that tool/result exists on surface
    event_types = [ev.event_type for ev in res.surface.log]
    assert "tool/result" in event_types


@pytest.mark.asyncio
async def test_unified_agent_loop_in_step_retry_without_turn_penalty():
    """Verify transient rate limit errors trigger in-step retries without consuming turn quota."""
    resp_success = MockLLMResponse(content="Recovered after transient rate limit.")

    mock_client = MagicMock()
    # Step 1 fails with transient 429, Step 2 succeeds
    mock_client.run_tool_agent = AsyncMock(
        side_effect=[
            RuntimeError("Rate limit exceeded 429: Too Many Requests"),
            resp_success,
        ]
    )

    loop = UnifiedAgentLoop(llm_client=mock_client)
    messages = [{"role": "user", "content": "Hello"}]

    res = await loop.run_loop(
        session=None,
        system_prompt="System",
        messages=messages,
        tools=[],
        max_turns=3,
    )

    assert res.success is True
    assert res.turns == 1  # Turn count remained 1!
    assert res.steps == 2  # 2 steps occurred due to in-step retry
    assert "Recovered" in res.final_text


@pytest.mark.asyncio
async def test_unified_agent_loop_anti_orphan_tool_synthesis():
    """Verify unfulfilled tool calls receive synthetic results when a batch fails."""
    tc1 = MagicMock(id="call_1")
    tc1.function = MagicMock()
    tc1.function.name = "failing_tool"
    tc1.function.arguments = "{}"

    tc2 = MagicMock(id="call_2")
    tc2.function = MagicMock()
    tc2.function.name = "unstarted_tool"
    tc2.function.arguments = "{}"
    resp = MockLLMResponse(content="", tool_calls=[tc1, tc2])

    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(return_value=resp)

    mock_executor = MagicMock()
    mock_executor.execute = AsyncMock(side_effect=RuntimeError("Database connection lost"))

    loop = UnifiedAgentLoop(llm_client=mock_client, tool_executor=mock_executor)
    messages = [{"role": "user", "content": "Execute tools"}]

    res = await loop.run_loop(
        session=None,
        system_prompt="System",
        messages=messages,
        tools=[{"name": "failing_tool"}, {"name": "unstarted_tool"}],
        max_turns=1,
    )

    # Check surface tool/result messages: call_2 must be synthesized so history has no dangling calls
    tool_results = [ev.message for ev in res.surface.log if ev.event_type == "tool/result" and ev.message is not None]
    assert len(tool_results) >= 2
    call_ids = [m.get("tool_call_id") for m in tool_results]
    assert "call_1" in call_ids
    assert "call_2" in call_ids


@pytest.mark.asyncio
async def test_unified_agent_loop_financial_shield_and_reconciliation():
    """Verify protected financial tools are shielded and trigger broker reconciliation on cancellation."""
    tc = MagicMock(id="call_ord_1")
    tc.function = MagicMock()
    tc.function.name = "place_order"
    tc.function.arguments = '{"symbol": "EURUSD", "volume": 0.1}'
    resp = MockLLMResponse(content="", tool_calls=[tc])

    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(return_value=resp)

    async def _slow_order(*args, **kwargs):
        # Simulate cancellation during order dispatch
        raise asyncio.CancelledError("Turn cancelled")

    mock_executor = MagicMock()
    mock_executor.execute = AsyncMock(side_effect=_slow_order)

    mock_reconciler = MagicMock()
    mock_reconciler.reconcile_once = AsyncMock(return_value={"reconciled": 1})

    loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        order_reconciler=mock_reconciler,
    )

    messages = [{"role": "user", "content": "Place trade"}]

    with pytest.raises(asyncio.CancelledError):
        await loop.run_loop(
            session=None,
            system_prompt="System",
            messages=messages,
            tools=[{"name": "place_order"}],
            max_turns=2,
        )

    # Verify reconciliation hook was triggered
    mock_reconciler.reconcile_once.assert_called_once()


@pytest.mark.asyncio
async def test_interactive_chat_propose_action_allowed_while_direct_writes_blocked():
    """interactive_chat permits propose_action even sessionless while still blocking direct broker writes & non-chat propose_action."""
    tc_prop = MagicMock(id="call_prop_1")
    tc_prop.function = MagicMock()
    tc_prop.function.name = "propose_action"
    tc_prop.function.arguments = (
        '{"action_type": "save_market_intelligence", "params": {"title": "FOMC"}, "reason": "Save research"}'
    )
    tc_place = MagicMock(id="call_ord_direct")
    tc_place.function = MagicMock()
    tc_place.function.name = "place_order"
    tc_place.function.arguments = '{"symbol": "XAUUSD", "direction": "buy", "lot_size": 0.05}'

    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(
        side_effect=[
            MockLLMResponse(content="", tool_calls=[tc_prop, tc_place]),
            MockLLMResponse(content="Proposal queued; direct order refused."),
        ]
    )

    chat_loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=None,
        guard_context={"allow_broker_write": False, "interactive_chat": True},
    )
    res_chat = await chat_loop.run_loop(
        session=None,
        system_prompt="You are Monika.",
        messages=[{"role": "user", "content": "Save intel and buy XAUUSD"}],
        tools=[{"name": "propose_action"}, {"name": "place_order"}],
        max_turns=3,
    )
    assert res_chat.success is True
    assert res_chat.proposed_action is not None
    assert res_chat.proposed_action["action_type"] == "save_market_intelligence"
    tool_msgs = [ev.message for ev in res_chat.surface.log if ev.event_type == "tool/result" and ev.message]
    assert any(
        m.get("tool_call_id") == "call_ord_direct" and "blocked_by_role_capability" in str(m.get("content"))
        for m in tool_msgs
    )

    # Non-interactive subagent/cron MUST still block propose_action when allow_broker_write=False
    mock_client_sub = MagicMock()
    mock_client_sub.run_tool_agent = AsyncMock(
        side_effect=[
            MockLLMResponse(content="", tool_calls=[tc_prop]),
            MockLLMResponse(content="Blocked as expected."),
        ]
    )
    sub_loop = UnifiedAgentLoop(
        llm_client=mock_client_sub,
        tool_executor=None,
        guard_context={"allow_broker_write": False},
    )
    res_sub = await sub_loop.run_loop(
        session=None,
        system_prompt="Subagent.",
        messages=[{"role": "user", "content": "Propose"}],
        tools=[{"name": "propose_action"}],
        max_turns=3,
    )
    assert res_sub.proposed_action is None
    sub_msgs = [ev.message for ev in res_sub.surface.log if ev.event_type == "tool/result" and ev.message]
    assert any("blocked_by_role_capability" in str(m.get("content")) for m in sub_msgs)
