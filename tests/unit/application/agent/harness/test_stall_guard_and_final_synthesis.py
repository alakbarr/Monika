"""Tests for StallGuard alignment and Interactive Final Synthesis in TurnRunner / TurnResponseGuards."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.harness.harness_state import LoopRunState
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.turn_response_guards import TurnResponseGuards
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop


class _LoopClient:
    model_name = "gemini-test"
    provider_name = "google"

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def run_tool_agent(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
    ) -> Dict[str, Any]:
        call_idx = len(self.calls) + 1
        self.calls.append({"messages": list(messages), "tools": list(tools), "system_prompt": system_prompt})
        if tools:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"tc_{call_idx}",
                        "name": "get_fundamental_brief",
                        "arguments": {"check_index": call_idx},
                    }
                ],
                "usage": {"input_tokens": 20, "output_tokens": 10},
            }
        return {
            "content": "Brief fundamental terakhir update pada 2026-12-02T08:00Z.",
            "tool_calls": [],
            "usage": {"input_tokens": 50, "output_tokens": 12},
        }


class _ExecStub:
    def __init__(self) -> None:
        self.prefetch_satisfied_tools: set[str] = set()
        self.calls: List[tuple[str, Any]] = []

    async def execute(self, name: str, arguments: Any) -> Dict[str, Any]:
        self.calls.append((name, arguments))
        return {"updated_at": "2026-12-02T08:00Z", "call": len(self.calls)}


@pytest.mark.asyncio
async def test_stall_guard_aligns_with_effective_max_turns_and_synthesizes_final_answer() -> None:
    """Unconfigured StallGuard tracks effective_max_turns - 2, injects penultimate wrapup, and synthesizes cleanly."""
    client = _LoopClient()
    executor = _ExecStub()

    loop = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        domain_profile="chat",
        max_tool_turns=4,
    )

    res = await loop.run_loop(
        session=None,
        system_prompt="You are Monika.",
        messages=[{"role": "user", "content": "Kapan brief fundamental terakhir kali update?"}],
        tools=[
            {
                "name": "get_fundamental_brief",
                "description": "get brief",
                "input_schema": {"type": "object", "properties": {"check_index": {"type": "integer"}}},
            }
        ],
        stage_name="chat_medium",
        max_turns=4,
        guard_context={"interactive_chat": True},
    )

    assert loop.stall_guard.warning_threshold == 3  # min(10, max(3, 4 - 2))
    assert res.success is True
    assert res.termination_reason == "completed_via_final_synthesis"
    assert "2026-12-02T08:00Z" in res.final_text
    assert res.error is None
    # Verify penultimate wrapup reminder was injected before Turn 4
    assert any("turn-budget-final" in str(m.get("content", "")) for call in client.calls[3:] for m in call["messages"])

    # Second run with max_turn_wall_clock_seconds=0 (wall_clock_mgr is None) and explicit larger max_turns
    loop_no_wc = UnifiedAgentLoop(
        llm_client=client,
        tool_executor=executor,
        domain_profile="chat",
        max_tool_turns=10,
        max_turn_wall_clock_seconds=0,
    )
    res2 = await loop_no_wc.run_loop(
        session=None,
        system_prompt="You are Monika.",
        messages=[{"role": "user", "content": "Halo"}],
        tools=[],
        stage_name="chat_medium",
        max_turns=10,
        guard_context={"interactive_chat": True},
    )
    assert loop_no_wc.stall_guard.warning_threshold == 8  # min(10, max(3, 10 - 2))
    assert res2.success is True


def test_explicit_stall_warning_preserved_and_penultimate_wrapup_guards() -> None:
    loop = UnifiedAgentLoop(
        llm_client=MagicMock(),
        domain_profile="chat",
        settings={"stall_warning_threshold": 6},
    )
    assert loop._explicit_stall_warning is True
    assert loop.stall_guard.warning_threshold == 6

    surface = SessionSurface()
    harness = MagicMock()
    harness.get_mandatory_tool_for_stage.return_value = "submit_asset_analysis"
    ctx = LoopRunState(
        session=None,
        cycle_id=None,
        stage_name="trading",
        raw_sess_id="s1",
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=loop._steering_queue,
        called_tools=set(),
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"interactive_chat": True},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=2,
        turn_state=MagicMock(),
        interrupted_tools=[],
        target_symbol_ctx=None,
        loop_executor=None,
        max_tool_result_chars=8000,
        effective_parallel_calls=1,
        effective_approval_cb=None,
        effective_require_approval=None,
        base_max_turns=5,
        elastic_max_turns_ceiling=13,
        effective_max_turns=5,
        max_total_steps=60,
        turns=4,
    )
    assert TurnResponseGuards.maybe_inject_final_turn_wrapup(harness, ctx) is False
    harness.get_mandatory_tool_for_stage.return_value = None
    assert TurnResponseGuards.maybe_inject_final_turn_wrapup(harness, ctx) is True


@pytest.mark.asyncio
async def test_try_interactive_final_synthesis_failure_and_empty_paths() -> None:
    surface = SessionSurface()
    harness = MagicMock()
    harness.get_mandatory_tool_for_stage.return_value = None
    ctx = LoopRunState(
        session=None,
        cycle_id=None,
        stage_name="chat",
        raw_sess_id="s2",
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=UnifiedAgentLoop(MagicMock())._steering_queue,
        called_tools=set(),
        prefetch_tools=set(),
        unpersisted_validation_failures=set(),
        merged_guard_ctx={"interactive_chat": True},
        seen_signatures=set(),
        signature_counts={},
        repeat_suppress_threshold=2,
        turn_state=MagicMock(),
        interrupted_tools=[],
        target_symbol_ctx=None,
        loop_executor=None,
        max_tool_result_chars=8000,
        effective_parallel_calls=1,
        effective_approval_cb=None,
        effective_require_approval=None,
        base_max_turns=4,
        elastic_max_turns_ceiling=12,
        effective_max_turns=4,
        max_total_steps=60,
        turns=4,
    )

    # Empty whitespace synthesis returns False without marking complete
    harness._invoke_llm_step = AsyncMock(return_value={"content": "   ", "usage": {"input_tokens": 5}})
    harness._normalize_llm_response = MagicMock(return_value=([], "   ", "end_turn", 5, 1, 0, 0))
    ok, reason, s_in, *_ = await TurnResponseGuards.try_interactive_final_synthesis(
        harness, ctx, "sys", 10.0, 1e12, False, "max_turns", None
    )
    assert ok is False
    assert reason == "max_turns"
    assert s_in == 5

    # Exception in synthesis fails cleanly
    harness._invoke_llm_step = AsyncMock(side_effect=RuntimeError("timeout"))
    ok2, reason2, s_in2, *_ = await TurnResponseGuards.try_interactive_final_synthesis(
        harness, ctx, "sys", 10.0, 1e12, False, "max_turns", None
    )
    assert ok2 is False
    assert reason2 == "max_turns"
    assert s_in2 == 0
