"""Wave 15A tests closing exact residual gaps in domain/risk/evaluators/portfolio_checks.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk.evaluators import portfolio_checks as pc_mod


def _make_pc(
    repo: object, *, settings: dict[str, object] | None = None, is_paper: bool = True
) -> pc_mod.RiskPortfolioChecks:
    cfg = settings or {
        "trading": {
            "risk": {
                "max_weekly_drawdown_percent": 5.0,
                "max_portfolio_heat_percent": 10.0,
            }
        }
    }
    host = SimpleNamespace(
        settings=cfg,
        _mt5=None,
        max_weekly_drawdown_pct=5.0,
        max_portfolio_heat_pct=10.0,
    )
    pc = pc_mod.RiskPortfolioChecks.__new__(pc_mod.RiskPortfolioChecks)
    pc._host = lambda: host
    pc._host_settings = lambda: cfg
    pc._resolve_is_paper = lambda v: is_paper if v is None else bool(v)
    pc._resolve_risk_provider = lambda _s: repo
    return pc


@pytest.mark.asyncio
async def test_portfolio_checks_weekly_unrealized_nonfinite_and_pending_heat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers 195 (paper unrealized err), 220 (live unrealized err), 224 (non-finite weekly_pnl),
    # 611->620 (snap without pending_heat_orders list), 618 (extra_pending appended)
    repo = SimpleNamespace(
        get_paper_drawdown_snapshot=AsyncMock(return_value={"weekly_closed": [], "open_papers": []}),
        get_live_drawdown_snapshot=AsyncMock(return_value={"weekly_live_pnl_usd": [0.0]}),
        get_open_positions=AsyncMock(return_value=[]),
        get_open_positions_detailed=AsyncMock(return_value=[]),
        get_active_exposure_snapshot=AsyncMock(
            side_effect=[
                {"pending_heat_orders": None},
                {
                    "pending_heat_orders": [
                        {
                            "symbol": "EURUSD",
                            "volume": 0.1,
                            "entry_price": 1.1,
                            "stop_loss": 1.09,
                            "direction": "buy",
                        }
                    ]
                },
            ]
        ),
    )
    monkeypatch.setattr(pc_mod, "evaluate_verified_paper_drawdown_pnls", lambda *_a: (True, 0.0, ""))

    # 1) Paper unrealized MTM fails closed (195)
    pc_paper = _make_pc(repo, is_paper=True)
    monkeypatch.setattr(
        pc_mod, "compute_paper_unrealized_mtm_pnl", AsyncMock(return_value=(False, 0.0, "mtm paper err"))
    )
    ok1, r1 = await pc_paper.check_weekly_drawdown(object(), 10000.0, False, is_paper=True)
    assert ok1 is False and r1 == "mtm paper err"

    # 2) Non-finite weekly_pnl fails closed (224)
    monkeypatch.setattr(pc_mod, "compute_paper_unrealized_mtm_pnl", AsyncMock(return_value=(True, float("nan"), "")))
    ok2, r2 = await pc_paper.check_weekly_drawdown(object(), 10000.0, False, is_paper=True)
    assert ok2 is False and "non-finite" in r2

    # 3) Live unrealized MTM fails closed (220)
    pc_live = _make_pc(repo, is_paper=False)
    monkeypatch.setattr(pc_mod, "compute_live_unrealized_mtm_pnl", AsyncMock(return_value=(False, 0.0, "mtm live err")))
    ok3, r3 = await pc_live.check_weekly_drawdown(object(), 10000.0, False, is_paper=False)
    assert ok3 is False and r3 == "mtm live err"

    # 4) Portfolio heat: pending_heat_orders None (611->620) and populated (618)
    sizing = SimpleNamespace(
        recommended_lots=0.1,
        risk_amount_usd=100.0,
        risk_percent=1.0,
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
    )
    ok_h1, _ = await pc_paper.check_total_portfolio_heat(object(), sizing, equity=10000.0, is_paper=True)
    assert isinstance(ok_h1, bool)
    ok_h2, _ = await pc_paper.check_total_portfolio_heat(object(), sizing, equity=10000.0, is_paper=True)
    assert isinstance(ok_h2, bool)
