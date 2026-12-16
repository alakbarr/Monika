"""Unit tests for pre-execution ObservedStateGate enforcement in ToolDispatchCoordinator."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.harness_state import LoopRunState, init_loop_run_state
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop


def _make_harness_and_ctx(
    executor: MagicMock,
    gate: ObservedStateGate | None = None,
) -> tuple[UnifiedAgentLoop, LoopRunState]:
    eff_gate = gate or ObservedStateGate()
    harness = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=executor,
        settings={"repeat_tool_suppress_threshold": 10, "max_tool_result_chars": 5000},
        fs_observation_gate=eff_gate,
        require_approval=False,
    )
    harness.guardrail_controller = MagicMock()
    harness.guardrail_controller.validate_tool_call.return_value = MagicMock(allowed=True)
    ctx = init_loop_run_state(
        harness,
        session=None,
        system_prompt="System",
        messages=[{"role": "user", "content": "do task"}],
        tools=[],
        max_turns=5,
        max_steps_per_turn=5,
        stage_name="CODE_EDIT",
        surface=SessionSurface(),
        max_parallel_tool_calls=2,
        cycle_id=None,
        guard_context={"autonomy_mode": "autonomous_workspace"},
        approval_callback=None,
        require_approval=False,
        response_schema=None,
        temperature=None,
        max_tokens=None,
        tool_choice=None,
        on_text_delta=None,
        cancel_event=None,
    )
    ctx.turns = 1
    return harness, ctx


def test_observed_state_gate_lifecycle(tmp_path: Path):
    """Verify ObservedStateGate read, check, and stale detection lifecycle."""
    gate = ObservedStateGate()
    test_file = tmp_path / "test_module.py"
    test_file.write_text("def hello(): pass\n", encoding="utf-8")

    # 1. Unobserved existing file -> rejected
    allowed, code, msg = gate.check_write_allowed(test_file)
    assert allowed is False
    assert code == "FS_UNREAD"
    assert "must be read in full" in msg

    # 2. Non-existent file -> allowed (fresh creation)
    new_file = tmp_path / "fresh_module.py"
    allowed_new, _, _ = gate.check_write_allowed(new_file)
    assert allowed_new is True

    # 3. Truncated read -> does not record version
    gate.record_read(test_file, truncated=True)
    allowed_after_trunc, code_trunc, _ = gate.check_write_allowed(test_file)
    assert allowed_after_trunc is False
    assert code_trunc == "FS_UNREAD"

    # 4. Full read -> allowed
    gate.record_read(test_file, truncated=False)
    allowed_full, _, _ = gate.check_write_allowed(test_file)
    assert allowed_full is True

    # 5. External disk modification -> rejected as stale
    test_file.write_text("def hello(): return 'modified'\n", encoding="utf-8")
    st = os.stat(test_file)
    os.utime(test_file, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))

    allowed_stale, code_stale, msg_stale = gate.check_write_allowed(test_file)
    assert allowed_stale is False
    assert code_stale == "FS_STALE"
    assert "changed on disk" in msg_stale


@pytest.mark.asyncio
async def test_tool_dispatch_coordinator_blocks_unobserved_write(tmp_path: Path):
    """Verify ToolDispatchCoordinator mechanically intercepts unobserved writes before execution."""
    test_file = tmp_path / "target.py"
    test_file.write_text("x = 1\n", encoding="utf-8")

    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"status": "success"})
    harness, ctx = _make_harness_and_ctx(executor)

    tool_blocks = [
        {
            "id": "call_1",
            "name": "edit_file",
            "input": {"filepath": str(test_file), "target": "x = 1", "replacement": "x = 2"},
        }
    ]

    await ToolDispatchCoordinator.dispatch_tool_batch(harness, ctx, tool_blocks, "")

    # Invariant: executor.execute must NEVER have been called!
    executor.execute.assert_not_called()

    # Result payload must report mechanical invariant rejection
    tool_events = [m for m in ctx.active_surface.derive_messages() if m.get("role") == "tool"]
    assert len(tool_events) == 1
    content_str = tool_events[0]["content"]
    assert "FS_UNREAD" in content_str

    # StopGate state must NOT be contaminated
    assert str(test_file) not in ctx.turn_state.stop_gate_context.mutated_files
    assert ctx.turn_state.stop_gate_context.has_unverified_file_edits is False


@pytest.mark.asyncio
async def test_tool_dispatch_coordinator_rejects_missing_path():
    """Verify ToolDispatchCoordinator fails closed when target file path is missing or empty."""
    executor = MagicMock()
    executor.execute = AsyncMock()
    harness, ctx = _make_harness_and_ctx(executor)

    tool_blocks = [
        {
            "id": "call_bad",
            "name": "write_file",
            "input": {"content": "print('hello')"},  # Missing path
        }
    ]

    await ToolDispatchCoordinator.dispatch_tool_batch(harness, ctx, tool_blocks, "")

    executor.execute.assert_not_called()
    tool_events = [m for m in ctx.active_surface.derive_messages() if m.get("role") == "tool"]
    assert len(tool_events) == 1
    assert "FS_INVALID_PATH" in tool_events[0]["content"]
    assert ctx.turn_state.stop_gate_context.has_unverified_file_edits is False


@pytest.mark.asyncio
async def test_tool_dispatch_coordinator_allows_observed_write(tmp_path: Path):
    """Verify ToolDispatchCoordinator allows write once target file has been recorded as read."""
    test_file = tmp_path / "valid.py"
    test_file.write_text("val = 10\n", encoding="utf-8")

    gate = ObservedStateGate()
    gate.record_read(test_file, truncated=False)

    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"status": "success", "file": str(test_file)})
    harness, ctx = _make_harness_and_ctx(executor, gate=gate)

    tool_blocks = [
        {
            "id": "call_ok",
            "name": "edit_file",
            "input": {"filepath": str(test_file), "target": "val = 10", "replacement": "val = 20"},
        }
    ]

    await ToolDispatchCoordinator.dispatch_tool_batch(harness, ctx, tool_blocks, "")

    # Allowed: executor.execute must be called
    executor.execute.assert_called_once()
    tool_events = [m for m in ctx.active_surface.derive_messages() if m.get("role") == "tool"]
    assert len(tool_events) == 1

    # StopGate state correctly updated
    assert str(test_file) in ctx.turn_state.stop_gate_context.mutated_files
    assert ctx.turn_state.stop_gate_context.has_unverified_file_edits is True
