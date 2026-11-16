"""
Unit tests for backtest/alpha_validation.py (directional balance, half-consistency, cost stress).
"""

import pytest
from monika.application.backtest.alpha_validation import validate_alpha, _calculate_sortino


def test_calculate_sortino():
    # Positive returns with no downside
    assert _calculate_sortino([0.01, 0.02, 0.03]) > 0.0

    # Mixed returns
    sortino = _calculate_sortino([0.02, -0.01, 0.03, -0.005])
    assert sortino > 0.0

    # Strictly negative returns
    assert _calculate_sortino([-0.01, -0.02, -0.015]) < 0.0


def test_validate_alpha_passing():
    trades = [
        {"direction": "BUY", "pnl": 100.0, "pnl_pct": 1.0, "commission": 5.0},
        {"direction": "SELL", "pnl": 50.0, "pnl_pct": 0.5, "commission": 5.0},
        {"direction": "BUY", "pnl": -20.0, "pnl_pct": -0.2, "commission": 5.0},
        {"direction": "SELL", "pnl": 80.0, "pnl_pct": 0.8, "commission": 5.0},
        {"direction": "BUY", "pnl": 40.0, "pnl_pct": 0.4, "commission": 5.0},
        {"direction": "SELL", "pnl": 60.0, "pnl_pct": 0.6, "commission": 5.0},
    ]
    res = validate_alpha(trades)
    assert res.passed is True
    assert res.directional_ok is True
    assert res.half_consistent is True
    assert res.cost_stress_ok is True


def test_validate_alpha_directional_fail():
    # 90% BUY trades -> fails directional balance
    trades = [{"direction": "BUY", "pnl": 10.0, "commission": 1.0}] * 9 + [
        {"direction": "SELL", "pnl": 10.0, "commission": 1.0}
    ]
    res = validate_alpha(trades, max_directional_threshold=0.85)
    assert res.directional_ok is False
    assert res.passed is False


def test_validate_alpha_half_inconsistent():
    # First half very positive, second half consistently negative
    trades = [
        {"direction": "BUY", "pnl": 100.0, "pnl_pct": 1.0, "commission": 1.0},
        {"direction": "SELL", "pnl": 80.0, "pnl_pct": 0.8, "commission": 1.0},
        {"direction": "BUY", "pnl": -50.0, "pnl_pct": -0.5, "commission": 1.0},
        {"direction": "SELL", "pnl": -60.0, "pnl_pct": -0.6, "commission": 1.0},
    ]
    res = validate_alpha(trades)
    assert res.half_consistent is False
    assert res.passed is False


def test_validate_alpha_cost_stress_fail():
    # Marginal profits that turn negative under 2x commissions
    trades = [
        {"direction": "BUY", "pnl": 2.0, "pnl_pct": 0.02, "commission": 3.0},
        {"direction": "SELL", "pnl": 2.0, "pnl_pct": 0.02, "commission": 3.0},
    ]
    # base pnl = 4.0, extra cost under 2x = 3.0 + 3.0 = 6.0, stress pnl = -2.0
    res = validate_alpha(trades, cost_multiplier=2.0)
    assert res.cost_stress_ok is False
    assert res.passed is False


def test_validate_alpha_backtest_trade_objects_dollar_consistency():
    """Verify BacktestTrade objects (which have pnl_pct but not pnl) convert correctly to USD."""
    from monika.infrastructure.database.models import BacktestTrade
    from datetime import datetime, timezone

    t1 = BacktestTrade(
        symbol="EURUSD",
        direction="buy",
        entry_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        pnl_pct=1.5,  # 1.5% profit on $10,000 = $150
        executed_lots=1.0,
    )
    t1.friction_usd = 5.0  # $5 commission

    t2 = BacktestTrade(
        symbol="GBPUSD",
        direction="sell",
        entry_time=datetime(2026, 1, 2, tzinfo=timezone.utc),
        entry_price=1.3000,
        stop_loss=1.3050,
        take_profit=1.2900,
        pnl_pct=1.0,  # 1.0% profit on $10,000 = $100
        executed_lots=1.0,
    )
    t2.friction_usd = 5.0

    # Under 2x cost stress:
    # t1: $150 - $5.00 extra = $145.00
    # t2: $100 - $5.00 extra = $95.00
    # Total stress PnL = $240.00 > 0 -> should PASS cost stress test
    res = validate_alpha([t1, t2], initial_equity=10000.0, cost_multiplier=2.0)
    assert res.cost_stress_ok is True
    assert res.stress_pnl == 240.0


def test_validate_alpha_directional_bias_exempt_for_connors_rsi2_equity():
    """Connors RSI2 US Equity long-only trades pass directional check while FX stays strict."""
    eq_trades = [
        {
            "symbol": "#AAPL",
            "strategy_id": "connors_rsi2_equity",
            "direction": "BUY",
            "pnl_usd": 120.0,
            "executed_lots": 1.0,
        },
        {
            "symbol": "#MSFT",
            "strategy_id": "connors_rsi2_equity",
            "direction": "BUY",
            "pnl_usd": 90.0,
            "executed_lots": 1.0,
        },
        {
            "symbol": "#NVDA",
            "strategy_id": "connors_rsi2_equity",
            "direction": "BUY",
            "pnl_usd": -40.0,
            "executed_lots": 1.0,
        },
        {
            "symbol": "#ABBV",
            "strategy_id": "connors_rsi2_equity",
            "direction": "BUY",
            "pnl_usd": 110.0,
            "executed_lots": 1.0,
        },
    ]
    res_eq = validate_alpha(eq_trades)
    assert res_eq.directional_ok is True
    assert res_eq.half_consistent is True
    assert res_eq.cost_stress_ok is True
    assert res_eq.passed is True

    # Non-equity FX remains strictly checked
    fx_trades = [{"symbol": "EURUSD", "direction": "BUY", "pnl_usd": 100.0}] * 9 + [
        {"symbol": "EURUSD", "direction": "SELL", "pnl_usd": 50.0}
    ]
    res_fx = validate_alpha(fx_trades)
    assert res_fx.directional_ok is False
    assert res_fx.passed is False


def test_validate_alpha_asset_specific_pip_value_for_xagusd_and_us500():
    """Verify stress friction uses XAGUSD ($50/pip) and US500 ($1/pip), not hardcoded FX $10."""
    # XAGUSD: 3.0 spread + 1.5 slippage = 4.5 pips * $50/pip * 0.1 lot = $22.50 per trade
    xag_trades = [
        {"symbol": "XAGUSD", "direction": "BUY", "pnl_usd": 30.0, "executed_lots": 0.1},
        {"symbol": "XAGUSD", "direction": "SELL", "pnl_usd": 10.0, "executed_lots": 0.1},
    ]
    # Total base PnL = 40.0, 2x extra friction = 2 * 22.50 = 45.0 -> stress_pnl = -5.0 (FAIL)
    res_xag = validate_alpha(xag_trades, cost_multiplier=2.0)
    assert res_xag.stress_pnl == pytest.approx(-5.0, abs=0.01)
    assert res_xag.cost_stress_ok is False

    # US500: 0.5 spread + 0.2 slippage = 0.7 pips * $1/pip * 1.0 lot = $0.70 per trade
    spx_trades = [
        {"symbol": "US500", "direction": "BUY", "pnl_usd": 10.0, "executed_lots": 1.0},
        {"symbol": "US500", "direction": "SELL", "pnl_usd": 10.0, "executed_lots": 1.0},
    ]
    res_spx = validate_alpha(spx_trades, cost_multiplier=2.0)
    assert res_spx.stress_pnl == pytest.approx(18.6, abs=0.01)
    assert res_spx.cost_stress_ok is True
