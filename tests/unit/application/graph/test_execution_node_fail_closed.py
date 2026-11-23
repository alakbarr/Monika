"""
Unit tests proving Wave 1 P0 Financial Safety and Security Invariants:
1. execution_node fail-closed: RiskGate rejection (approved_trades = []) NEVER falls back to actionable_trades.
2. reflection_node does not emit approved_trades.
3. PTC sandbox blocks dangerous identifiers and closure isolation prevents _rpc_os access.
4. TeamCompiler single risk veto enforces hard veto.
5. ChatToolRouter Option A: Non-admin sessions cannot access dangerous OS/dev tools.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from monika.application.graph.nodes.execution_node import execution_node
from monika.application.graph.nodes.reflection_node import reflection_node
from monika.application.analysis.tools.kernel.code_execution_rpc import PTCExecutor
from monika.application.graph.team_compiler import TeamCompiler, DeskConfig, DeskRole
from monika.application.agent.chat_tool_router import ChatToolRouter


@pytest.mark.asyncio
async def test_execution_node_never_resurrects_rejected_trades():
    """Prove execution_node does not fall back to actionable_trades when approved_trades is empty."""
    mock_scheduler = MagicMock()
    mock_scheduler.settings = {
        "trading": {
            "auto_execute": True,
            "auto_execute_min_confluence": 1,
            "auto_execute_min_confidence": 0.1,
        }
    }
    mock_scheduler._mt5 = MagicMock()
    mock_scheduler._mt5.get_account_info = AsyncMock(return_value={"equity": 10000.0})

    state = {
        "summary": {},
        # RiskGate evaluated and rejected everything:
        "approved_trades": [],
        # Prior actionable signals that were rejected:
        "actionable_trades": [("EURUSD", {"decision": "buy", "confidence": 0.9, "confluence": 8, "analysis_id": 123})],
    }
    config = {"configurable": {"scheduler": mock_scheduler}}

    res = await execution_node(state, config)
    exec_summary = res["summary"].get("execution", {})
    # Should not have executed anything
    assert exec_summary == {} or exec_summary.get("executed", 0) == 0
    assert (
        "symbols_executed" not in res["summary"].get("execution_stats", {})
        or res["summary"]["execution_stats"]["symbols_executed"] == []
    )


@pytest.mark.asyncio
async def test_reflection_node_does_not_emit_approved_trades():
    """Prove reflection_node does not preempt RiskGate by emitting approved_trades."""
    state = {
        "summary": {},
        "actionable_trades": [("EURUSD", {"decision": "buy", "confidence": 0.85})],
        "asset_analyses": {"EURUSD": {"decision": "buy", "confidence": 0.85}},
    }
    config = {"configurable": {}}
    res = await reflection_node(state, config)
    assert "approved_trades" not in res
    assert "actionable_trades" in res


@pytest.mark.asyncio
async def test_ptc_sandbox_blocks_rpc_os_and_getattr():
    """Prove PTCExecutor rejects attempts to access _rpc_os, getattr, and globals."""
    mock_executor = MagicMock()
    executor = PTCExecutor(tool_executor=mock_executor)

    # Attempt 1: Direct _rpc_os usage
    code1 = "_rpc_os.system('whoami')"
    res1 = await executor.execute(code1)
    assert res1["status"] == "error"
    assert "SecurityViolation" in res1["stderr"]

    # Attempt 2: getattr bypass
    code2 = "getattr(tools, '__class__')"
    res2 = await executor.execute(code2)
    assert res2["status"] == "error"
    assert "SecurityViolation" in res2["stderr"]

    # Attempt 3: globals inspection
    code3 = "g = globals()"
    res3 = await executor.execute(code3)
    assert res3["status"] == "error"
    assert "SecurityViolation" in res3["stderr"]


@pytest.mark.asyncio
async def test_team_compiler_single_risk_veto_blocks_consensus():
    """Prove that a single risk manager veto blocks consensus (veto_flag = True)."""
    cfg = DeskConfig(
        desk_id="crypto_desk",
        desk_name="Crypto Desk",
        description="Crypto Team",
        target_universe=["BTCUSD"],
        default_execution_mode="parallel",
        consensus_protocol="veto_based",
        min_confidence_threshold=0.6,
        roles=[
            DeskRole(role_id="crypto_trend", name="Crypto Trend", system_prompt="Trend"),
            DeskRole(role_id="crypto_risk_manager", name="Crypto Risk Manager", system_prompt="Risk"),
        ],
    )
    role_results = [
        {"role_id": "crypto_trend", "stance": "bullish", "conviction": 0.85},
        {
            "role_id": "crypto_risk_manager",
            "stance": "neutral",
            "conviction": 0.1,
            "risk_veto": True,
            "veto_reason": "High liquidation risk",
        },
    ]

    with (
        patch.object(TeamCompiler, "load_desk_config", return_value=cfg),
        patch.object(TeamCompiler, "execute_role_analysis", side_effect=role_results),
    ):
        res = await TeamCompiler.execute_desk_swarm(
            desk_id="crypto_desk",
            symbol="BTCUSD",
            fact_sheet={},
            settings={},
        )
    assert res["consensus_passed"] is False
    assert res["risk_veto"] is True


def test_chat_tool_router_option_a_blocks_dangerous_dev_tools_for_non_admin():
    """Prove ChatToolRouter strips terminal/computer_use/compile_mql5_ea for non-admin queries."""
    sample_tools = [
        {"name": "get_market_quote", "description": "Quote"},
        {"name": "get_price_history", "description": "History"},
        {"name": "terminal", "description": "Terminal command execution"},
        {"name": "computer_use", "description": "CUA"},
        {"name": "compile_mql5_ea", "description": "MQL5 compiler"},
    ]
    router = ChatToolRouter(sample_tools)

    # Non-admin query explicitly asking for mt5 and terminal
    routed_non_admin = router.route_tools_for_query(
        "Tolong compile mql5 expert advisor mt5 dan buka terminal",
        is_admin=False,
    )
    names_non_admin = {t["name"] for t in routed_non_admin}
    assert "terminal" not in names_non_admin
    assert "computer_use" not in names_non_admin
    assert "compile_mql5_ea" not in names_non_admin

    # Admin query
    routed_admin = router.route_tools_for_query(
        "Tolong compile mql5 expert advisor mt5 dan buka terminal",
        is_admin=True,
    )
    names_admin = {t["name"] for t in routed_admin}
    assert "terminal" in names_admin or "compile_mql5_ea" in names_admin
