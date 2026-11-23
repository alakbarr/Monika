# ==============================================================================
# File: tests/core/test_rust_simulation_parity.py
# Description: Rigorous numerical & behavioral parity tests for native Rust simulation kernels.
# ==============================================================================

from __future__ import annotations

import numpy as np
import pytest

from monika.core.native.rust_bridge import (
    is_rust_accelerator_available,
    sim_align_timeframes_i64,
    sim_batch_trade_outcomes_f64,
    sim_trade_outcome_f64,
    sim_performance_summary_f64,
    sim_equity_and_drawdown_f64,
)


@pytest.fixture(scope="module")
def require_rust():
    assert is_rust_accelerator_available() is True, "monika_core_rs native accelerator must be built and loadable"


def test_align_timeframes_parity(require_rust):
    # Primary: H1 timestamps (every 3600 seconds)
    primary = np.array([3600, 7200, 10800, 14400, 18000], dtype=np.int64)
    # Secondary: M15 timestamps (every 900 seconds)
    secondary = np.array([1800, 2700, 3600, 4500, 5400, 6300, 7200, 8100, 9000], dtype=np.int64)

    aligned = sim_align_timeframes_i64(primary, secondary)
    assert aligned is not None
    assert len(aligned) == 5

    # At 3600: secondary[2] == 3600 -> index 2
    assert aligned[0] == 2
    # At 7200: secondary[6] == 7200 -> index 6
    assert aligned[1] == 6
    # At 10800: latest secondary is 9000 (index 8)
    assert aligned[2] == 8
    assert aligned[3] == 8
    assert aligned[4] == 8


def test_align_timeframes_before_secondary_start(require_rust):
    primary = np.array([500, 1000], dtype=np.int64)
    secondary = np.array([600, 800, 1000], dtype=np.int64)

    aligned = sim_align_timeframes_i64(primary, secondary)
    assert aligned is not None
    assert aligned[0] == -1  # 500 is before first secondary candle at 600
    assert aligned[1] == 2  # 1000 matches secondary[2]


def test_sim_trade_outcome_buy_take_profit(require_rust):
    opens = np.array([1.1000, 1.1020, 1.1040], dtype=np.float64)
    highs = np.array([1.1030, 1.1060, 1.1050], dtype=np.float64)
    lows = np.array([1.0990, 1.1010, 1.1030], dtype=np.float64)
    closes = np.array([1.1020, 1.1050, 1.1040], dtype=np.float64)
    times = np.array([1000, 1060, 1120], dtype=np.int64)

    res = sim_trade_outcome_f64(
        direction=1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1050,
        future_opens=opens,
        future_highs=highs,
        future_lows=lows,
        future_closes=closes,
        future_timestamps=times,
        slippage_cost=0.0001,
        max_hold_bars=10,
    )

    assert res is not None
    assert res["exit_reason"] == "take_profit"
    assert np.isclose(res["exit_price"], 1.1050)
    assert res["bars_held"] == 2
    assert res["exit_timestamp"] == 1060
    assert np.isclose(res["r_multiple"], 1.0, atol=1e-4)
    assert np.isclose(res["equity_return"], 0.01, atol=1e-5)


def test_sim_trade_outcome_buy_stop_loss(require_rust):
    opens = np.array([1.1000, 1.0960], dtype=np.float64)
    highs = np.array([1.1010, 1.0970], dtype=np.float64)
    lows = np.array([1.0980, 1.0930], dtype=np.float64)
    closes = np.array([1.0990, 1.0940], dtype=np.float64)
    times = np.array([1000, 1060], dtype=np.int64)

    res = sim_trade_outcome_f64(
        direction=1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        future_opens=opens,
        future_highs=highs,
        future_lows=lows,
        future_closes=closes,
        future_timestamps=times,
        slippage_cost=0.0001,
        max_hold_bars=10,
    )

    assert res is not None
    assert res["exit_reason"] == "stop_loss"
    assert np.isclose(res["exit_price"], 1.0950 - 0.0001)
    assert res["bars_held"] == 2
    assert res["r_multiple"] < 0.0


def test_sim_trade_outcome_gap_open_past_sl(require_rust):
    # Bar 0 opens already below SL (e.g. weekend gap down)
    opens = np.array([1.0920], dtype=np.float64)
    highs = np.array([1.0930], dtype=np.float64)
    lows = np.array([1.0900], dtype=np.float64)
    closes = np.array([1.0910], dtype=np.float64)
    times = np.array([1000], dtype=np.int64)

    res = sim_trade_outcome_f64(
        direction=1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        future_opens=opens,
        future_highs=highs,
        future_lows=lows,
        future_closes=closes,
        future_timestamps=times,
        slippage_cost=0.0001,
        max_hold_bars=5,
    )

    assert res is not None
    assert res["exit_reason"] == "stop_loss"
    assert np.isclose(res["exit_price"], 1.0920 - 0.0001)  # Open minus slippage


def test_sim_trade_outcome_intrabar_collision_worst_case(require_rust):
    # Single bar that touches both SL and TP (extreme volatility)
    # Conservative execution rule requires Stop Loss to take precedence
    opens = np.array([1.1000], dtype=np.float64)
    highs = np.array([1.1150], dtype=np.float64)  # Above TP
    lows = np.array([1.0900], dtype=np.float64)  # Below SL
    closes = np.array([1.1020], dtype=np.float64)
    times = np.array([1000], dtype=np.int64)

    res = sim_trade_outcome_f64(
        direction=1,
        entry_price=1.1000,
        sl=1.0950,
        tp=1.1100,
        future_opens=opens,
        future_highs=highs,
        future_lows=lows,
        future_closes=closes,
        future_timestamps=times,
        slippage_cost=0.0001,
        max_hold_bars=5,
    )

    assert res is not None
    assert res["exit_reason"] == "stop_loss"
    assert np.isclose(res["exit_price"], 1.0950 - 0.0001)


def test_sim_equity_and_drawdown_parity(require_rust):
    returns = np.array([0.10, -0.05, -0.10, 0.20], dtype=np.float64)

    native_res = sim_equity_and_drawdown_f64(returns)
    assert native_res is not None
    eq, dd, max_dd = native_res

    # Expected:
    # 0: 1.10, dd = 0.0
    # 1: 1.045, dd = 5.0%
    # 2: 0.9405, dd = 14.5%
    # 3: 1.1286, dd = 0.0
    assert np.isclose(eq[0], 1.10)
    assert np.isclose(eq[1], 1.045)
    assert np.isclose(eq[2], 0.9405)
    assert np.isclose(eq[3], 1.1286)
    assert np.isclose(max_dd, 14.5, atol=1e-3)


def test_sim_performance_summary_parity(require_rust):
    returns = np.array([0.02, -0.01, 0.03, -0.01, 0.02], dtype=np.float64)

    summary = sim_performance_summary_f64(returns)
    assert summary is not None
    assert summary["total_trades"] == 5
    assert summary["winning_trades"] == 3
    assert summary["losing_trades"] == 2
    assert np.isclose(summary["win_rate_pct"], 60.0)
    assert np.isclose(summary["profit_factor"], 0.07 / 0.02)
    assert summary["total_pnl_pct"] > 0.0
    assert summary["per_trade_sharpe"] > 0.0


def test_sim_fail_closed_on_nan(require_rust):
    nan_returns = np.array([0.02, np.nan, 0.03], dtype=np.float64)

    # Must fail closed on NaN
    assert sim_performance_summary_f64(nan_returns) is None
    assert sim_equity_and_drawdown_f64(nan_returns) is None


def test_sim_batch_trade_outcomes_rust_vs_fallback_parity(monkeypatch, require_rust):
    opens = np.array([1.1000, 1.1010, 1.1040, 1.1030, 1.0940, 1.0960], dtype=np.float64)
    highs = np.array([1.1020, 1.1120, 1.1060, 1.1050, 1.0970, 1.0980], dtype=np.float64)
    lows = np.array([1.0990, 1.1005, 1.1010, 1.0940, 1.0920, 1.0950], dtype=np.float64)
    closes = np.array([1.1010, 1.1100, 1.1030, 1.0950, 1.0930, 1.0970], dtype=np.float64)
    times = np.array([100, 200, 300, 400, 500, 600], dtype=np.int64)

    # Trade 0 (Buy at bar 0 -> bar 1 hits TP 1.1100)
    # Trade 1 (Buy at bar 2 -> bar 3 hits SL 1.0950)
    # Trade 2 (Sell at bar 5 [end of history] -> time_exit default)
    dirs = [1, 1, -1]
    sigs = [0, 2, 5]
    entries = [1.1010, 1.1030, 1.0970]
    sls = [1.0960, 1.0950, 1.1020]
    tps = [1.1100, 1.1150, 1.0900]

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    rust_out = sim_batch_trade_outcomes_f64(
        dirs, sigs, entries, sls, tps, opens, highs, lows, closes, times, slippage_cost=0.0001, max_hold_bars=3
    )
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    fb_out = sim_batch_trade_outcomes_f64(
        dirs, sigs, entries, sls, tps, opens, highs, lows, closes, times, slippage_cost=0.0001, max_hold_bars=3
    )

    assert rust_out is not None and fb_out is not None
    assert len(rust_out) == len(fb_out) == 3
    for r, f in zip(rust_out, fb_out):
        assert r["exit_reason"] == f["exit_reason"]
        assert r["bars_held"] == f["bars_held"]
        assert r["exit_timestamp"] == f["exit_timestamp"]
        assert np.isclose(r["exit_price"], f["exit_price"])
        assert np.isclose(r["r_multiple"], f["r_multiple"])

    # Invalid negative slippage or signal index must fail closed
    assert sim_batch_trade_outcomes_f64([1], [-1], [1.1], [1.09], [1.12], opens, highs, lows, closes, times) is None
    assert (
        sim_batch_trade_outcomes_f64(
            [1], [0], [1.1], [1.09], [1.12], opens, highs, lows, closes, times, slippage_cost=-1.0
        )
        is None
    )
