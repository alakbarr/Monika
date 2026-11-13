"""Unit tests verifying ToolBatchPlanner serializes file mutation tools as barriers."""

from __future__ import annotations

from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner


def test_file_mutation_tools_are_barriers():
    """Verify all file mutation tools are registered as barriers and not parallel-safe."""
    planner = ToolBatchPlanner()

    mutation_tools = [
        "patch_source_file",
        "write_source_file",
        "edit_file",
        "apply_file_patch",
        "create_file",
        "write_file",
        "patch",
        "save_script",
    ]

    for tool in mutation_tools:
        assert tool in planner.BARRIER_TOOLS, f"Tool '{tool}' must be in BARRIER_TOOLS"
        assert planner.is_parallel_safe(tool) is False, f"Tool '{tool}' must not be parallel safe"


def test_plan_segments_separates_read_and_mutation():
    """Verify plan_segments flushes parallel reads before executing sequential file mutations."""
    planner = ToolBatchPlanner()

    tool_calls = [
        {"id": "call_1", "name": "read_file", "input": {"path": "module.py"}},
        {"id": "call_2", "name": "get_market_quote", "input": {"symbol": "EURUSD"}},
        {"id": "call_3", "name": "edit_file", "input": {"path": "module.py", "target": "a", "replacement": "b"}},
        {"id": "call_4", "name": "get_account_info", "input": {}},
    ]

    segments = planner.plan_segments(tool_calls)

    # Expected:
    # Segment 0: Parallel [read_file, get_market_quote]
    # Segment 1: Sequential [edit_file] (Barrier)
    # Segment 2: Parallel [get_account_info]
    assert len(segments) == 3

    assert segments[0][0] == "parallel"
    assert [c["name"] for c in segments[0][1]] == ["read_file", "get_market_quote"]

    assert segments[1][0] == "sequential"
    assert [c["name"] for c in segments[1][1]] == ["edit_file"]

    assert segments[2][0] == "parallel"
    assert [c["name"] for c in segments[2][1]] == ["get_account_info"]


def test_plan_segments_serializes_multiple_mutations():
    """Verify multiple file mutations are each isolated into sequential barriers."""
    planner = ToolBatchPlanner()

    tool_calls = [
        {"id": "c1", "name": "edit_file", "input": {"path": "a.py"}},
        {"id": "c2", "name": "patch", "input": {"path": "b.py"}},
        {"id": "c3", "name": "write_file", "input": {"path": "c.py"}},
    ]

    segments = planner.plan_segments(tool_calls)

    assert len(segments) == 3
    for seg_type, batch in segments:
        assert seg_type == "sequential"
        assert len(batch) == 1


def test_unknown_and_invalid_tools_fail_closed_as_sequential():
    """Verify unknown, empty, or unregistered tools fail closed as serial barriers."""
    planner = ToolBatchPlanner()
    assert planner.is_parallel_safe("totally_unknown_tool_xyz") is False
    assert planner.is_parallel_safe("") is False

    segments = planner.plan_segments([{"id": "u1", "name": "unknown_tool", "input": {}}])
    assert segments == [("sequential", [{"id": "u1", "name": "unknown_tool", "input": {}}])]
