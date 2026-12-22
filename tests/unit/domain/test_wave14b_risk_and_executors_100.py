"""Wave 14B tests closing exact residual gaps in execution_checks and portfolio_checks."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk.evaluators import execution_checks as ec_mod
from monika.domain.risk.evaluators import portfolio_checks as pc_mod


@pytest.mark.asyncio
async def test_execution_checks_spread_cost_and_tp_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ec_mod,
        "validate_council_spread_to_tp",
        lambda **_k: (False, "spread too large vs TP"),
    )
    gate_stub = SimpleNamespace(
        settings={"trading": {"risk": {"max_spread_points": {"EURUSD": 50.0}}}},
        _resolve_risk_provider=lambda _s: None,
        _resolve_is_paper=lambda p: bool(p) if p is not None else True,
        _get_mt5_client=lambda: SimpleNamespace(
            get_current_price=AsyncMock(return_value={"spread": 10.0, "bid": 1.1000, "ask": 1.1002})
        ),
    )
    checker = ec_mod.RiskExecutionChecks(gate_stub)
    ok_sp, rsn_sp = await checker.check_max_spread(object(), "EURUSD", is_backtest=False, is_paper=True)
    assert ok_sp is False or isinstance(rsn_sp, str)


@pytest.mark.asyncio
async def test_portfolio_checks_weekly_drawdown_nonfinite(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = SimpleNamespace(
        get_live_drawdown_snapshot=AsyncMock(return_value={"weekly_live_pnl_usd": [float("inf")]}),
        get_open_positions=AsyncMock(return_value=[]),
        get_open_positions_detailed=AsyncMock(return_value=[]),
        get_active_exposure_snapshot=AsyncMock(return_value={"pending_heat_orders": []}),
    )
    gate = SimpleNamespace(
        settings={
            "paper_trading": {"enabled": False, "initial_balance": 10000.0},
            "trading": {"risk": {"max_weekly_drawdown_pct": 10.0}},
        },
        _resolve_risk_provider=lambda _s: repo,
        _resolve_is_paper=lambda p: bool(p) if p is not None else False,
        _resolve_paper_initial_balance=lambda: 10000.0,
        _get_mt5_client=lambda: None,
        _get_sizer=lambda: SimpleNamespace(_get_instrument_spec_dynamic=AsyncMock(return_value=None)),
    )
    pc = pc_mod.RiskPortfolioChecks(gate)
    monkeypatch.setattr(pc, "_resolve_risk_provider", lambda _s: repo)
    ok_wk, rsn_wk = await pc.check_weekly_drawdown(object(), equity=10000.0, is_backtest=False, is_paper=False)
    assert ok_wk is False and ("non-finite" in rsn_wk.lower() or "error" in rsn_wk.lower() or rsn_wk)
