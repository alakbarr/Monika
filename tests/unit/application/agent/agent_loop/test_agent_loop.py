from tests.conftest import create_mock_async_session
# ==============================================================================
# File: tests/agent/test_agent_loop.py
# ==============================================================================

import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from monika.application.agent.agent_loop import SystemAgentLoop


def test_system_agent_loop_normalize_symbol():
    loop = SystemAgentLoop()
    assert loop.normalize_symbol("xauusd") == "XAUUSD"
    assert loop.normalize_symbol("EUR/USD") == "EURUSD"
    assert loop.normalize_symbol("  btc/usd  ") == "BTCUSD"
    assert loop.normalize_symbol("") == ""


@pytest.mark.asyncio
async def test_system_agent_loop_empty_symbol():
    loop = SystemAgentLoop()
    res = await loop.execute_ad_hoc_analysis("")
    assert res["success"] is False
    assert "tidak valid" in res["error"]


@pytest.mark.asyncio
async def test_system_agent_loop_execute_ad_hoc_mock_graph():
    loop = SystemAgentLoop()

    mock_final_state = {
        "asset_analyses": {
            "XAUUSD": {
                "decision": "buy",
                "confidence": 0.85,
                "entry_price": 2050.0,
                "stop_loss": 2040.0,
                "take_profit": 2075.0,
                "confluence_score": 5,
                "rationale": "Bullish order block confirmed at H1 with strong liquidity sweep.",
            }
        },
        "debate_states": {
            "XAUUSD": {
                "bull_case": "Strong momentum and DXY weakness supporting gold push higher.",
                "bear_case": "Resistance at 2080 could stall movement.",
                "divergence_score": 0.35,
            }
        },
        "investment_verdicts": {"XAUUSD": {"action": "buy"}},
    }

    mock_graph = MagicMock()
    mock_graph.ainvoke = AsyncMock(return_value=mock_final_state)

    progress_log = []

    async def track_progress(msg: str):
        progress_log.append(msg)

    with patch("monika.application.agent.agent_loop.build_trading_graph", return_value=mock_graph) as mock_builder:
        res = await loop.execute_ad_hoc_analysis("XAUUSD", progress_callback=track_progress)

        assert res["success"] is True
        assert res["symbol"] == "XAUUSD"
        assert res["decision"] == "BUY"
        assert res["confidence"] == 0.85
        assert res["confluence_score"] == 5
        assert res["entry_price"] == 2050.0
        assert res["stop_loss"] == 2040.0
        assert res["take_profit"] == 2075.0
        assert res["risk_reward_ratio"] == 2.5  # (2075 - 2050) / (2050 - 2040) = 25 / 10 = 2.5
        assert "HASIL ANALISIS AD-HOC: XAUUSD" in res["formatted_summary"]
        assert "Bullish order block" in res["formatted_summary"]

        mock_builder.assert_called_once_with(db_url=None)
        assert mock_graph.ainvoke.called
        assert len(progress_log) >= 2


@pytest.mark.asyncio
async def test_system_agent_loop_error_handling():
    loop = SystemAgentLoop()
    mock_graph = MagicMock()
    mock_graph.ainvoke = AsyncMock(side_effect=RuntimeError("Data pipeline offline"))

    with patch("monika.application.agent.agent_loop.build_trading_graph", return_value=mock_graph):
        res = await loop.execute_ad_hoc_analysis("EURUSD")
        assert res["success"] is False
        assert res["symbol"] == "EURUSD"
        assert "Data pipeline offline" in res["error"]
        assert "mengalami kendala" in res["formatted_summary"]


@pytest.mark.asyncio
async def test_adhoc_scheduler_proxy_get_symbol_paper_stats():
    from monika.application.agent.agent_loop import AdHocSchedulerProxy

    proxy = AdHocSchedulerProxy(settings={}, symbols=["XAUUSD"])
    assert proxy.dry_run is True
    assert proxy.asset_universe == ["XAUUSD"]
    assert proxy._execution_service is not None
    assert proxy._risk_gate is not None


@pytest.mark.asyncio
async def test_paper_tracker_get_statistics_accepts_symbol():
    from monika.application.analytics.paper_tracker import PaperTracker

    tracker = PaperTracker()
    mock_session = create_mock_async_session()
    mock_session.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))

    # Calling with symbol parameter must succeed without TypeError
    stats = await tracker.get_statistics(mock_session, symbol="EURUSD")
    assert isinstance(stats, dict)
    assert stats["total_trades"] == 0
    assert stats["win_rate_pct"] == 0
