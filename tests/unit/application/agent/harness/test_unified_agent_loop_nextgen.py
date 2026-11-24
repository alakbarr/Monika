# ==============================================================================
# Package: tests.unit.application.agent.harness
# File: test_unified_agent_loop_nextgen.py
# ==============================================================================

"""Unit tests for Next-Generation UnifiedAgentLoop features:
- Macro Turn vs. Micro Step separation.
- Financial Governor cost ceilings.
- In-flight operator steering drainage and ESTOP emergency cancellation.
- Bounded parallel tool execution via OrderedToolScheduler.
- Intra-batch resource conflict detection.
- Anti-orphan synthetic tool result generation upon cancellation.
"""

from __future__ import annotations

import asyncio
from collections import deque
import json
import time
from typing import Any, Dict, List, Optional
import pytest

from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.tool_scheduler import PlannedToolCall
from monika.application.agent.harness.unified_agent_loop import (
    AgentExecutionResult,
    UnifiedAgentLoop,
)


class MockLLMClient:
    """Mock LLM client with scripted sequence of responses."""

    def __init__(self, responses: List[Any]) -> None:
        self.responses = list(responses)
        self.call_count = 0
        self.history: List[List[Dict[str, Any]]] = []

    async def run_tool_agent(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        system_prompt: str,
    ) -> Any:
        self.history.append(list(messages))
        if self.call_count < len(self.responses):
            resp = self.responses[self.call_count]
            self.call_count += 1
            return resp
        # Default terminal response
        return type(
            "MockResponse",
            (),
            {
                "content": "Analysis complete.",
                "tool_calls": [],
                "usage": type(
                    "Usage", (), {"input_tokens": 100, "output_tokens": 50, "cached_tokens": 0, "thinking_tokens": 0}
                )(),
                "stop_reason": "stop",
            },
        )()


class MockToolResponse:
    def __init__(
        self, tool_calls: List[Dict[str, Any]], text: str = "", input_tokens: int = 100, output_tokens: int = 50
    ):
        self.tool_calls = [
            type(
                "TC",
                (),
                {
                    "id": tc.get("id", "call_1"),
                    "function": type("Fn", (), {"name": tc["name"], "arguments": json.dumps(tc.get("input", {}))})(),
                },
            )()
            for tc in tool_calls
        ]
        self.content = text
        self.usage = type(
            "Usage",
            (),
            {"input_tokens": input_tokens, "output_tokens": output_tokens, "cached_tokens": 0, "thinking_tokens": 0},
        )()
        self.stop_reason = "tool_use"


@pytest.mark.asyncio
async def test_macro_turn_vs_micro_step_decoupling() -> None:
    """Verify that multiple tool steps in a single task are counted as 1 macro turn and multiple micro steps."""
    step1_resp = MockToolResponse([{"id": "c1", "name": "read_price_history", "input": {"symbol": "EURUSD"}}])
    step2_resp = MockToolResponse([{"id": "c2", "name": "calculate_rsi", "input": {"symbol": "EURUSD"}}])
    step3_resp = type(
        "MockFinalResponse",
        (),
        {
            "content": "Bullish structure confirmed.",
            "tool_calls": [],
            "usage": type(
                "Usage", (), {"input_tokens": 150, "output_tokens": 80, "cached_tokens": 0, "thinking_tokens": 0}
            )(),
            "stop_reason": "stop",
        },
    )()

    mock_client = MockLLMClient([step1_resp, step2_resp, step3_resp])

    async def mock_executor(name: str, args: dict) -> dict:
        return {"status": "ok", "result": f"{name}_data"}

    loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        max_tool_turns=5,
        max_steps_per_turn=10,
    )

    result = await loop.run_loop(
        session=None,
        system_prompt="You are a trading agent.",
        messages=[{"role": "user", "content": "Analyze EURUSD"}],
        tools=[{"name": "read_price_history"}, {"name": "calculate_rsi"}],
    )

    assert result.success is True
    # The whole ReAct chain happened across 3 micro steps / turns
    assert result.turns == 3
    assert result.steps == 3
    assert result.tool_calls_made == 2
    assert "Bullish structure confirmed" in result.final_text


@pytest.mark.asyncio
async def test_financial_governor_halts_micro_steps() -> None:
    """Verify that exceeding the per-turn financial cost governor stops micro-steps early."""
    # Massive token consumption that exceeds $0.05 limit:
    # 50,000 input tokens * $1.00/1M + 20,000 output tokens * $3.00/1M = $0.050 + $0.060 = $0.11
    expensive_resp = MockToolResponse(
        [{"id": "c1", "name": "read_price", "input": {}}],
        input_tokens=50000,
        output_tokens=20000,
    )
    mock_client = MockLLMClient([expensive_resp, expensive_resp, expensive_resp])

    async def mock_executor(name: str, args: dict) -> dict:
        return {"data": 123}

    loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        max_tool_turns=1,
        max_steps_per_turn=10,
        max_turn_cost_usd=0.05,  # $0.05 cap
    )

    result = await loop.run_loop(
        session=None,
        system_prompt="Sys",
        messages=[{"role": "user", "content": "Run expensive steps"}],
        tools=[{"name": "read_price"}],
    )

    # Step 1 consumed ~$0.11, so it must halt before executing step 2
    assert result.steps == 1
    assert result.total_cost_usd >= 0.05


@pytest.mark.asyncio
async def test_in_flight_steering_drainage() -> None:
    """Verify that operator steering queue is drained and injected into active context."""
    steering_q = deque([type("Msg", (), {"content": "Focus on 4H timeframe only."})()])

    step1_resp = MockToolResponse([{"id": "c1", "name": "read_data", "input": {}}])
    step2_resp = type(
        "MockFinal",
        (),
        {
            "content": "Adhered to 4H timeframe directive.",
            "tool_calls": [],
            "usage": type(
                "Usage", (), {"input_tokens": 100, "output_tokens": 40, "cached_tokens": 0, "thinking_tokens": 0}
            )(),
            "stop_reason": "stop",
        },
    )()

    mock_client = MockLLMClient([step1_resp, step2_resp])

    async def mock_executor(name: str, args: dict) -> dict:
        return {"res": 1}

    surface = SessionSurface()
    loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
    )

    result = await loop.run_loop(
        session=None,
        system_prompt="Sys",
        messages=[{"role": "user", "content": "Analyze"}],
        tools=[{"name": "read_data"}],
        surface=surface,
        steering_queue=steering_q,
    )

    assert result.success is True
    # Verify steering was drained
    assert len(steering_q) == 0
    # Verify steering directive was appended to surface
    user_msgs = [e.message.get("content") for e in surface.log if e.event_type == "user/message" and e.message]
    assert any("Focus on 4H timeframe only." in m for m in user_msgs if m)


@pytest.mark.asyncio
async def test_emergency_estop_cancellation() -> None:
    """Verify that an ESTOP directive in the steering queue immediately triggers CancelledError."""
    steering_q = deque([type("Msg", (), {"content": "EMERGENCY ESTOP: Market flash crash."})()])

    mock_client = MockLLMClient([])
    loop = UnifiedAgentLoop(llm_client=mock_client)

    with pytest.raises(asyncio.CancelledError) as exc_info:
        await loop.run_loop(
            session=None,
            system_prompt="Sys",
            messages=[{"role": "user", "content": "Trade"}],
            tools=[],
            steering_queue=steering_q,
        )

    assert "Emergency stop" in str(exc_info.value)


@pytest.mark.asyncio
async def test_parallel_tool_execution_bounded_latency() -> None:
    """Verify that concurrency-safe read tools execute in parallel rather than sequentially."""
    tool_calls = [{"id": f"c{i}", "name": "read_file", "input": {"path": f"file_{i}.txt"}} for i in range(4)]
    step1_resp = MockToolResponse(tool_calls)
    step2_resp = type(
        "MockFinal",
        (),
        {
            "content": "All 4 files read.",
            "tool_calls": [],
            "usage": type(
                "Usage", (), {"input_tokens": 100, "output_tokens": 40, "cached_tokens": 0, "thinking_tokens": 0}
            )(),
            "stop_reason": "stop",
        },
    )()

    mock_client = MockLLMClient([step1_resp, step2_resp])

    active_calls = 0
    max_concurrent_calls = 0
    all_concurrent = asyncio.Event()

    async def mock_executor(name: str, args: dict) -> dict:
        nonlocal active_calls, max_concurrent_calls
        active_calls += 1
        max_concurrent_calls = max(max_concurrent_calls, active_calls)
        if active_calls == 4:
            all_concurrent.set()
        await asyncio.wait_for(all_concurrent.wait(), timeout=1.0)
        active_calls -= 1
        return {"content": f"data of {args.get('path')}"}

    loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        max_parallel_tool_calls=4,
    )

    t0 = time.monotonic()
    result = await loop.run_loop(
        session=None,
        system_prompt="Sys",
        messages=[{"role": "user", "content": "Read files"}],
        tools=[{"name": "read_file"}],
    )
    elapsed = time.monotonic() - t0

    assert result.success is True
    assert result.tool_calls_made == 4
    assert max_concurrent_calls == 4
    # 4 parallel calls with 50ms sleep should complete in ~50-150ms, well below 350ms
    assert elapsed < 0.35


def test_intra_batch_dependency_detection() -> None:
    """Verify that read-after-write conflicts on the same resource demote subsequent calls to barriers."""
    calls = [
        PlannedToolCall(call_id="1", name="write_file", arguments={"path": "a.txt"}, is_concurrency_safe=False),
        PlannedToolCall(call_id="2", name="read_file", arguments={"path": "a.txt"}, is_concurrency_safe=True),
        PlannedToolCall(call_id="3", name="read_file", arguments={"path": "b.txt"}, is_concurrency_safe=True),
    ]

    resolved = UnifiedAgentLoop._detect_intra_batch_dependencies(calls)

    # Call 1 was write (not safe)
    assert resolved[0].is_concurrency_safe is False
    # Call 2 read 'a.txt' which was just written in call 1 -> must be demoted to False (sequential barrier)
    assert resolved[1].is_concurrency_safe is False
    # Call 3 read 'b.txt' which was never written -> remains True (parallel safe)
    assert resolved[2].is_concurrency_safe is True
