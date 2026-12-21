from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from monika.application.graph.nodes.risk_gate_node import risk_gate_node
from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler
from monika.domain.risk.risk_gate import RiskVerdict


@pytest.fixture
def real_db(db_session, monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)
    return db_session


@pytest.mark.asyncio
async def test_live_trading_mt5_equity_success(real_db):
    """Live trading with connected MT5 should fetch equity and evaluate proposals without false rejections."""
    mock_mt5 = MagicMock()
    mock_mt5.get_account_info = AsyncMock(
        return_value={
            "login": 123456,
            "equity": 75000.0,
            "balance": 75000.0,
            "is_cent_account": False,
        }
    )
    sym_info_payload = {
        "digits": 5,
        "point": 0.00001,
        "tick_size": 0.00001,
        "tick_value": 1.0,
        "contract_size": 100000.0,
        "volume_min": 0.01,
        "volume_max": 100.0,
        "volume_step": 0.01,
        "stops_level": 0,
    }
    mock_mt5.get_symbol_info = AsyncMock(return_value=sym_info_payload)

    settings = {
        "trading": {
            "paper_trading": {"enabled": False},
            "auto_execute": True,
        },
        "paper_trading": {"enabled": False},
    }

    scheduler = GraphCycleScheduler(
        settings=settings,
        mt5_client=mock_mt5,
        dry_run=False,
    )

    # Verify property access on scheduler
    assert scheduler.mt5 is mock_mt5
    assert hasattr(scheduler, "mt5")

    trade_candidate = {
        "decision": "SELL",
        "entry_price": 1.0500,
        "stop_loss": 1.0550,
        "take_profit": 1.0400,
        "confidence": 0.8,
        "confluence_score": 8.0,
    }
    state = {
        "actionable_trades": [("EURUSD", trade_candidate)],
        "summary": {},
        "asset_analyses": {},
    }
    config = {"configurable": {"scheduler": scheduler}}

    with (
        patch(
            "monika.application.graph.nodes.risk_gate_node.run_quant_arbitration",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.filter_correlated_proposals",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.application.graph.nodes.risk_gate_node.apply_portfolio_synthesis_reduction",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.risk_gate.RiskGate.evaluate_proposal",
            new=AsyncMock(
                return_value=RiskVerdict(
                    approved=True,
                    symbol="EURUSD",
                    proposed_lots=0.05,
                    checks_passed=["all"],
                    checks_failed=[],
                )
            ),
        ),
    ):
        result = await risk_gate_node(state, config=config)

    # Proves equity was resolved and the proposal was evaluated through the gate
    assert result["summary"].get("execution", {}).get("status") != "rejected_unverified_live_equity"
    assert len(result["approved_trades"]) == 1
    assert result["approved_trades"][0][0] == "EURUSD"
    mock_mt5.get_account_info.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_trading_cent_account_normalized_equity(real_db):
    """Cent accounts should use normalized_equity for capital calculations."""
    mock_mt5 = MagicMock()
    mock_mt5.get_account_info = AsyncMock(
        return_value={
            "login": 987654,
            "equity": 5000000.0,  # 5,000,000 cents
            "balance": 5000000.0,
            "is_cent_account": True,
            "normalized_equity": 50000.0,  # $50,000 USD
        }
    )
    sym_info_payload = {
        "digits": 5,
        "point": 0.00001,
        "tick_size": 0.00001,
        "tick_value": 1.0,
        "contract_size": 100000.0,
        "volume_min": 0.01,
        "volume_max": 100.0,
        "volume_step": 0.01,
        "stops_level": 0,
    }
    mock_mt5.get_symbol_info = AsyncMock(return_value=sym_info_payload)

    settings = {
        "trading": {
            "paper_trading": {"enabled": False},
        },
        "paper_trading": {"enabled": False},
    }

    scheduler = CycleScheduler(
        settings=settings,
        mt5_client=mock_mt5,
    )

    captured_equity = []

    async def mock_eval(*args, **kwargs):
        captured_equity.append(kwargs.get("account_equity"))
        return RiskVerdict(
            approved=True,
            symbol="EURUSD",
            proposed_lots=0.1,
            checks_passed=["all"],
            checks_failed=[],
        )

    trade_candidate = {
        "decision": "BUY",
        "entry_price": 1.0800,
        "stop_loss": 1.0750,
        "take_profit": 1.0900,
        "confidence": 0.85,
        "confluence_score": 9.0,
    }
    state = {
        "actionable_trades": [("EURUSD", trade_candidate)],
        "summary": {},
        "asset_analyses": {},
    }
    config = {"configurable": {"scheduler": scheduler}}

    with (
        patch(
            "monika.application.graph.nodes.risk_gate_node.run_quant_arbitration",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.filter_correlated_proposals",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.application.graph.nodes.risk_gate_node.apply_portfolio_synthesis_reduction",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.risk_gate.RiskGate.evaluate_proposal",
            new=mock_eval,
        ),
    ):
        result = await risk_gate_node(state, config=config)

    assert len(captured_equity) == 1
    # Must use normalized equity ($50,000.0), NOT raw cents (5,000,000.0)
    assert captured_equity[0] == 50000.0
    assert len(result["approved_trades"]) == 1


@pytest.mark.asyncio
async def test_live_trading_mt5_unavailable_enforces_fail_closed():
    """When MT5 is disconnected/unavailable in live mode, Fail-Closed MUST drop all trades."""
    mock_mt5 = MagicMock()
    mock_mt5.get_account_info = AsyncMock(return_value=None)  # Disconnected/None

    settings = {
        "trading": {
            "paper_trading": {"enabled": False},
        },
        "paper_trading": {"enabled": False},
    }

    scheduler = GraphCycleScheduler(
        settings=settings,
        mt5_client=mock_mt5,
    )

    trade_candidate = {
        "decision": "SELL",
        "entry_price": 1.0500,
        "stop_loss": 1.0550,
        "take_profit": 1.0400,
        "confidence": 0.8,
        "confluence_score": 8.0,
    }
    state = {
        "actionable_trades": [("EURUSD", trade_candidate)],
        "summary": {},
        "asset_analyses": {},
    }
    config = {"configurable": {"scheduler": scheduler}}

    with (
        patch(
            "monika.application.graph.nodes.risk_gate_node.run_quant_arbitration",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.filter_correlated_proposals",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.application.graph.nodes.risk_gate_node.apply_portfolio_synthesis_reduction",
            new=AsyncMock(return_value=([("EURUSD", trade_candidate)], [])),
        ),
    ):
        result = await risk_gate_node(state, config=config)

    # Invariant: FAIL-CLOSED dropping all trade proposals
    assert result["summary"].get("execution", {}).get("status") == "rejected_unverified_live_equity"
    assert result["actionable_trades"] == []
    assert result["approved_trades"] == []


@pytest.mark.asyncio
async def test_paper_trading_fallback_retained(real_db):
    """In paper mode, missing MT5 should safely fall back to paper initial balance without failing closed."""
    settings = {
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 25000.0},
        },
        "paper_trading": {"enabled": True, "initial_balance": 25000.0},
    }

    scheduler = CycleScheduler(
        settings=settings,
        mt5_client=None,
    )

    captured_equity = []

    async def mock_eval(*args, **kwargs):
        captured_equity.append(kwargs.get("account_equity"))
        return RiskVerdict(
            approved=True,
            symbol="GBPUSD",
            proposed_lots=0.2,
            checks_passed=["all"],
            checks_failed=[],
        )

    trade_candidate = {
        "decision": "BUY",
        "entry_price": 1.2500,
        "stop_loss": 1.2450,
        "take_profit": 1.2600,
        "confidence": 0.75,
        "confluence_score": 7.5,
    }
    state = {
        "actionable_trades": [("GBPUSD", trade_candidate)],
        "summary": {},
        "asset_analyses": {},
    }
    config = {"configurable": {"scheduler": scheduler}}

    with (
        patch(
            "monika.application.graph.nodes.risk_gate_node.run_quant_arbitration",
            new=AsyncMock(return_value=([("GBPUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.filter_correlated_proposals",
            new=AsyncMock(return_value=([("GBPUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.application.graph.nodes.risk_gate_node.apply_portfolio_synthesis_reduction",
            new=AsyncMock(return_value=([("GBPUSD", trade_candidate)], [])),
        ),
        patch(
            "monika.domain.risk.risk_gate.RiskGate.evaluate_proposal",
            new=mock_eval,
        ),
    ):
        result = await risk_gate_node(state, config=config)

    assert len(captured_equity) == 1
    assert captured_equity[0] == 25000.0
    assert len(result["approved_trades"]) == 1
    assert result["approved_trades"][0][0] == "GBPUSD"
