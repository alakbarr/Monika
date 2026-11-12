"""Unit tests for pre-execution ObservedStateGate enforcement in TurnToolPipeline."""

from __future__ import annotations

import collections
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.turn_tool_pipeline import (
    ToolExecutionTracking,
    TurnToolPipeline,
)
from monika.application.agent.turn_phase_machine import TurnState


def make_mock_harness(gate: ObservedStateGate | None = None) -> MagicMock:
    harness = MagicMock()
    harness.settings = {
        "repeat_tool_suppress_threshold": 10,
        "general_tool_max_chars": 5000,
    }
    harness.fs_observation_gate = gate or ObservedStateGate()
    harness.replay_cache = MagicMock()
    harness.replay_cache.get.return_value = None
    harness.guardrail_controller = MagicMock()
    harness.guardrail_controller.validate_tool_call.return_value = MagicMock(allowed=True)
    harness.compute_tool_signature.side_effect = lambda *args, **kw: f"{args[0] if args else 'sig'}_{id(args)}"
    harness.compactor = MagicMock()
    harness.compactor.check_tool_family_quota.return_value = (True, None)
    harness.compactor.micro_prune.side_effect = lambda text, *args, **kw: text
    harness.data_dedup = MagicMock()
    harness.data_dedup.check_and_record.return_value = None
    harness.general_tool_pruner = MagicMock()
    harness.general_tool_pruner.prune_text.side_effect = lambda text, *args, **kw: text
    harness.general_tool_pruner.prune_json.side_effect = lambda obj, *args, **kw: json.dumps(obj)
    harness._log_tool_call = AsyncMock()
    return harness


def make_tracking() -> ToolExecutionTracking:
    return ToolExecutionTracking(
        tool_calls_made=0,
        consecutive_tool_sig=None,
        repeated_tool_count=0,
        total_sig_counts={},
        sliding_window_sigs=collections.deque(),
        called_tools=set(),
        persisted_mandatory_tools=set(),
        unpersisted_validation_failures=set(),
    )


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
async def test_turn_tool_pipeline_blocks_unobserved_write(tmp_path: Path):
    """Verify TurnToolPipeline mechanically intercepts unobserved writes before execution."""
    test_file = tmp_path / "target.py"
    test_file.write_text("x = 1\n", encoding="utf-8")

    harness = make_mock_harness()
    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"status": "success"})
    turn_state = TurnState(turn_id="turn_1", session_id="sess_1", user_prompt="do task")
    tracking = make_tracking()

    tool_blocks = [
        {
            "id": "call_1",
            "name": "edit_file",
            "input": {"filepath": str(test_file), "target": "x = 1", "replacement": "x = 2"},
        }
    ]

    res = await TurnToolPipeline.execute_tools(
        harness=harness,
        session=MagicMock(),
        executor=executor,
        tool_use_blocks=tool_blocks,
        final_text="",
        stage_name="CODE_EDIT",
        stage_symbol=None,
        turns=1,
        effective_max_turns=5,
        tracking=tracking,
        turn_state=turn_state,
        active_tools=[],
        prefetch_satisfied_tools=None,
        kwargs={},
    )

    # Invariant: executor.execute must NEVER have been called!
    executor.execute.assert_not_called()

    # Result payload must report mechanical invariant rejection
    result_item = res.tool_results[0]
    assert result_item["is_error"] is True

    content_str = result_item["content"]
    assert "Mechanical Invariant Rejection" in content_str
    assert "FS_UNREAD" in content_str

    # StopGate state must NOT be contaminated
    assert str(test_file) not in turn_state.stop_gate_context.mutated_files
    assert turn_state.stop_gate_context.has_unverified_file_edits is False


@pytest.mark.asyncio
async def test_turn_tool_pipeline_rejects_missing_path():
    """Verify TurnToolPipeline fails closed when target file path is missing or empty."""
    harness = make_mock_harness()
    executor = MagicMock()
    executor.execute = AsyncMock()
    turn_state = TurnState(turn_id="turn_1", session_id="sess_1", user_prompt="do task")
    tracking = make_tracking()

    tool_blocks = [
        {
            "id": "call_bad",
            "name": "write_file",
            "input": {"content": "print('hello')"},  # Missing path
        }
    ]

    res = await TurnToolPipeline.execute_tools(
        harness=harness,
        session=MagicMock(),
        executor=executor,
        tool_use_blocks=tool_blocks,
        final_text="",
        stage_name="CODE_EDIT",
        stage_symbol=None,
        turns=1,
        effective_max_turns=5,
        tracking=tracking,
        turn_state=turn_state,
        active_tools=[],
        prefetch_satisfied_tools=None,
        kwargs={},
    )

    executor.execute.assert_not_called()
    result_item = res.tool_results[0]
    assert result_item["is_error"] is True

    content_str = result_item["content"]
    assert "FS_INVALID_PATH" in content_str
    assert turn_state.stop_gate_context.has_unverified_file_edits is False


@pytest.mark.asyncio
async def test_turn_tool_pipeline_allows_observed_write(tmp_path: Path):
    """Verify TurnToolPipeline allows write once target file has been recorded as read."""
    test_file = tmp_path / "valid.py"
    test_file.write_text("val = 10\n", encoding="utf-8")

    gate = ObservedStateGate()
    gate.record_read(test_file, truncated=False)

    harness = make_mock_harness(gate=gate)
    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"status": "success", "file": str(test_file)})
    turn_state = TurnState(turn_id="turn_1", session_id="sess_1", user_prompt="do task")
    tracking = make_tracking()

    tool_blocks = [
        {
            "id": "call_ok",
            "name": "edit_file",
            "input": {"filepath": str(test_file), "target": "val = 10", "replacement": "val = 20"},
        }
    ]

    res = await TurnToolPipeline.execute_tools(
        harness=harness,
        session=MagicMock(),
        executor=executor,
        tool_use_blocks=tool_blocks,
        final_text="",
        stage_name="CODE_EDIT",
        stage_symbol=None,
        turns=1,
        effective_max_turns=5,
        tracking=tracking,
        turn_state=turn_state,
        active_tools=[],
        prefetch_satisfied_tools=None,
        kwargs={},
    )

    # Allowed: executor.execute must be called
    executor.execute.assert_called_once()
    result_item = res.tool_results[0]
    assert result_item["is_error"] is False

    # StopGate state correctly updated
    assert str(test_file) in turn_state.stop_gate_context.mutated_files
    assert turn_state.stop_gate_context.has_unverified_file_edits is True
