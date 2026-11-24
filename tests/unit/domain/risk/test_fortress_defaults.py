"""Regression tests for Phase P0a Fortress fail-closed defaults & precision math."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.execution.execution_service import ExecutionService
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.trade_proposal import TradeProposal
from tests.conftest import create_mock_async_session


class _DummySession:
    async def execute(self, *_args: object, **_kwargs: object) -> MagicMock:
        res = MagicMock()
        res.scalar_one_or_none.return_value = None
        res.scalars.return_value.all.return_value = []
        return res


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_equity", [None, 0.0, -500.0, math.nan, math.inf])
async def test_risk_gate_proposal_rejects_missing_or_invalid_equity(bad_equity: float | None) -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": True, "initial_balance": 10000.0}})
    if isinstance(bad_equity, float) and not math.isfinite(bad_equity):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            TradeProposal(
                proposal_id="p0a_eq_test",
                symbol="EURUSD",
                direction="buy",
                entry_price=1.1000,
                stop_loss=1.0950,
                take_profit=1.1100,
                lot_size=0.1,
                account_equity=bad_equity,
            )
    proposal = TradeProposal(
        proposal_id="p0a_eq_test",
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.1,
        account_equity=bad_equity if (isinstance(bad_equity, (int, float)) and math.isfinite(bad_equity)) else None,
    )
    verdict = await gate._evaluate_proposal_internal(
        session=_DummySession(),
        proposal=proposal,
        account_equity=bad_equity,
    )
    assert verdict.approved is False
    assert "equity_unavailable" in verdict.checks_failed


@pytest.mark.asyncio
async def test_portfolio_daily_drawdown_fails_closed_in_live_without_equity() -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": False, "initial_balance": 10000.0}})
    ok, reason = await gate._check_daily_drawdown(_DummySession(), equity=None, is_paper=False)
    assert ok is False
    assert "missing or non-positive" in reason


@pytest.mark.asyncio
async def test_vpin_toxicity_fails_closed_in_live_when_snapshot_missing() -> None:
    gate = RiskGate(settings={"paper_trading": {"enabled": False}})
    ok_live, reason_live = await gate._check_vpin_toxicity(_DummySession(), "XAUUSD", is_backtest=False, is_paper=False)
    assert ok_live is False
    assert "liquidity_unavailable" in reason_live

    ok_paper, _ = await gate._check_vpin_toxicity(_DummySession(), "XAUUSD", is_backtest=False, is_paper=True)
    assert ok_paper is True


def test_execution_service_defaults_to_paper_trading_when_omitted() -> None:
    svc = ExecutionService({}, mt5_client=AsyncMock(), dry_run=False)
    assert svc.dry_run is True


@pytest.mark.asyncio
async def test_paired_executor_rejects_missing_sl_and_never_rounds_up_below_min(
    db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    svc = ExecutionService({"paper_trading": {"enabled": True, "initial_balance": 10000.0}}, mt5_client=AsyncMock())
    svc.sizer = MagicMock()
    svc.sizer.calculate_with_session = AsyncMock(
        return_value=SimpleNamespace(
            is_valid=True,
            recommended_lots=0.01,
            entry_price=2000.0,
            stop_loss=1990.0,
            take_profit=2020.0,
            risk_reward_ratio=2.0,
            rejection_reasons=[],
        )
    )
    svc.mt5.get_symbol_info = AsyncMock(
        side_effect=[
            {"contract_size": 100, "volume_step": 0.01, "volume_min": 0.01, "volume_max": 100.0},
            {"contract_size": 1000, "volume_step": 0.01, "volume_min": 0.01, "volume_max": 100.0},
        ]
    )
    session = create_mock_async_session()
    session.execute.return_value.scalar.return_value = True
    primary = SimpleNamespace(
        id=1, symbol="XAUUSD", decision="buy", entry_zone={"price": 2000.0}, stop_loss=1990.0, take_profit=2020.0
    )
    hedge = SimpleNamespace(
        id=2, symbol="EURUSD", decision="sell", entry_zone={"price": 1.0}, stop_loss=None, take_profit=0.98
    )
    res = await svc.execute_paired_analyses(session, primary, hedge, "pair_1", account_equity=10000.0)
    assert res["success"] is False
    assert "volume_min" in res["reason"] or "stop_loss" in res["reason"]


@pytest.mark.asyncio
async def test_plan_refinement_drops_trade_when_equity_missing() -> None:
    from monika.application.graph.nodes.plan_refinement_node import plan_refinement_node

    state = {
        "session": None,
        "account_equity": None,
        "approved_trades": [
            {
                "symbol": "EURUSD",
                "decision": "buy",
                "entry_price": 1.1000,
                "stop_loss": 1.0950,
                "take_profit": 1.1100,
                "account_equity": None,
            }
        ],
    }
    mock_mt5 = AsyncMock()
    mock_mt5.get_current_price.return_value = {"ask": 1.1020, "bid": 1.1018}
    out = await plan_refinement_node(state, {"configurable": {"settings": {}, "mt5_client": mock_mt5}})
    assert out["approved_trades"] == []
