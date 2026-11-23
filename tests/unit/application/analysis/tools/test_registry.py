from tests.conftest import create_mock_async_session
# ==============================================================================
# File: tests/analysis/tools/test_registry.py
# ==============================================================================

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from monika.application.analysis.tools.registry import (
    default_tool_registry,
    ToolRegistry,
    register_tool,
    ToolDefinition,
)
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.executor import ToolExecutor


def test_registry_registration_and_aliases():
    """Verify tool registration, alias resolution, and category grouping."""
    registry = ToolRegistry()

    @registry.register
    class SampleHandler(ToolHandler):
        name = "sample_read_tool"
        aliases = ["sample_read", "read_sample"]
        category = "TECHNICAL"
        parallel_safe = True

        async def execute(self, args, session, executor=None, **kwargs):
            return {"status": "ok", "value": args.get("val", 0) * 2}

    assert "sample_read_tool" in registry.list_tools()
    assert registry.resolve_name("sample_read") == "sample_read_tool"
    assert registry.resolve_name("read_sample") == "sample_read_tool"
    assert registry.is_parallel_safe("sample_read_tool") is True
    assert "sample_read_tool" in registry.get_by_category("TECHNICAL")


def test_default_registry_has_core_handlers():
    """Verify default registry auto-discovery contains domain handlers."""
    tools = default_tool_registry.list_tools()
    expected_tools = [
        "get_price_data",
        "get_technical_analysis",
        "get_bond_yield_spreads",
        "get_fedwatch_probabilities",
        "get_open_positions",
        "calculate_position_size",
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "get_verified_market_snapshot",
    ]
    for tool in expected_tools:
        assert tool in tools or default_tool_registry.resolve_name(tool) in tools, f"Missing tool {tool}"


def test_parallel_safety_flag():
    """Verify barriers are marked parallel_safe=False and read tools parallel_safe=True."""
    assert default_tool_registry.is_parallel_safe("submit_asset_analysis") is False
    assert default_tool_registry.is_parallel_safe("propose_action") is False
    assert default_tool_registry.is_parallel_safe("get_price_data") is True
    assert default_tool_registry.is_parallel_safe("get_technical_analysis") is True
    assert default_tool_registry.is_parallel_safe("get_verified_market_snapshot") is True


@pytest.mark.asyncio
async def test_tool_executor_verified_snapshot():
    """Verify ToolExecutor handles get_verified_market_snapshot."""
    mock_session = create_mock_async_session()
    mock_session.execute = AsyncMock()
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = None
    mock_res.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_res

    executor = ToolExecutor(mock_session, settings={}, symbol="EURUSD")
    res = await executor.execute("get_verified_market_snapshot", {"symbol": "EURUSD"})

    assert isinstance(res, dict)
    assert res.get("symbol") == "EURUSD"
    assert res.get("status") == "VERIFIED_GROUND_TRUTH"
    assert "warning" in res
    assert "THIS IS DETERMINISTIC GROUND TRUTH" in res["warning"]


@pytest.mark.asyncio
async def test_legacy_tool_executor_dispatches_via_registry():
    """Verify analysis.tools.tool_executor.ToolExecutor dispatches seamlessly to default_tool_registry handlers."""
    from monika.application.analysis.tools.tool_executor import ToolExecutor as LegacyToolExecutor

    @default_tool_registry.register
    class CustomDynamicHandler(ToolHandler):
        name = "custom_dynamic_test_tool"
        category = "TECHNICAL"
        parallel_safe = True

        async def execute(self, args, session, executor=None, **kwargs):
            return {"status": "custom_ok", "param": args.get("val", 0) + 42}

    mock_session = create_mock_async_session()
    legacy_exec = LegacyToolExecutor(mock_session, settings={}, symbol="EURUSD")
    res = await legacy_exec.execute("custom_dynamic_test_tool", {"val": 8})

    assert isinstance(res, dict)
    assert res.get("status") == "custom_ok"
    assert res.get("param") == 50


def test_scoped_tool_registry_hierarchy_and_shadowing():
    """Verify child ToolRegistry inherits parent tools and allows local shadowing."""
    parent = ToolRegistry()
    parent.register(
        ToolDefinition(
            name="global_echo",
            description="Global echo tool",
            parameters={"type": "object"},
            handler=lambda args, **kw: {"echo": args.get("msg")},
        )
    )
    parent.register(
        ToolDefinition(
            name="shared_calc",
            description="Global calc",
            parameters={"type": "object"},
            handler=lambda args, **kw: {"val": 10},
        )
    )

    child = parent.derive_child()

    # Child inherits parent tools
    assert child.has_tool("global_echo")
    assert child.get("global_echo").name == "global_echo"

    # Child shadows shared_calc with local implementation
    child.register(
        ToolDefinition(
            name="shared_calc",
            description="Child calc",
            parameters={"type": "object"},
            handler=lambda args, **kw: {"val": 99},
        ),
        allow_override=True,
    )

    # Parent retains original value
    assert parent.get("shared_calc").handler({}) == {"val": 10}
    # Child accesses shadowed value
    assert child.get("shared_calc").handler({}) == {"val": 99}


@pytest.mark.asyncio
async def test_tool_batch_planner_and_scheduler_3_stage_execution():
    """Verify canonical ToolBatchPlanner + OrderedToolScheduler partitions parallel reads & sequential barriers."""
    from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner
    from monika.application.agent.harness.tool_scheduler import OrderedToolScheduler, PlannedToolCall, ToolCallOutcome

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="read_quote",
            description="Read market quote",
            parameters={"type": "object"},
            handler=lambda args, **kw: {"quote": 1.0850},
            is_concurrency_safe=True,
        )
    )
    registry.register(
        ToolDefinition(
            name="mutate_position",
            description="Mutate open position",
            parameters={"type": "object"},
            handler=lambda args, **kw: {"mutated": True},
            is_concurrency_safe=False,
        )
    )

    planner = ToolBatchPlanner(registry=registry)
    segments = planner.plan_segments(
        [
            {"id": "call_1", "name": "read_quote", "arguments": {"symbol": "EURUSD"}},
            {"id": "call_2", "name": "mutate_position", "arguments": {"order_id": "ord_123"}},
        ]
    )
    assert segments[0][0] == "parallel"
    assert segments[1][0] == "sequential"

    scheduler = OrderedToolScheduler(max_parallel_tool_calls=4)
    planned = [
        PlannedToolCall(
            "call_1", "read_quote", {"symbol": "EURUSD"}, is_concurrency_safe=planner.is_parallel_safe("read_quote")
        ),
        PlannedToolCall(
            "call_2",
            "mutate_position",
            {"order_id": "ord_123"},
            is_concurrency_safe=planner.is_parallel_safe("mutate_position"),
        ),
    ]

    async def _exec(c: PlannedToolCall) -> ToolCallOutcome:
        tdef = registry.get(c.name)
        out = tdef.handler(c.arguments)
        return ToolCallOutcome(call_id=c.call_id, name=c.name, content=str(out), is_error=False)

    outcomes = await scheduler.execute_batch(planned, execute_fn=_exec)
    assert len(outcomes) == 2
    assert outcomes[0].call_id == "call_1"
    assert "1.085" in outcomes[0].content
    assert outcomes[1].call_id == "call_2"
    assert "True" in outcomes[1].content
