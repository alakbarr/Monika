# ==============================================================================
# File: tests/core/test_rust_simulation_parity.py
# Description: Rigorous numerical & behavioral parity tests for native Rust simulation kernels.
# ==============================================================================

from __future__ import annotations

import numpy as np
import pytest

from monika.core.native import _ffi_loader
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


def test_sim_all_functions_fallback_parity_and_fail_closed_edges(monkeypatch, require_rust):
    o = np.array([1.100, 1.090, 1.110, 1.102, 1.103], dtype=np.float64)
    h = np.array([1.106, 1.115, 1.118, 1.110, 1.108], dtype=np.float64)
    l = np.array([1.095, 1.088, 1.092, 1.096, 1.099], dtype=np.float64)
    c = np.array([1.102, 1.101, 1.096, 1.104, 1.101], dtype=np.float64)
    t = np.array([10, 20, 30, 40, 50], dtype=np.int64)

    scenarios = [
        dict(direction=1, entry_price=1.100, sl=1.096, tp=1.112, slippage_cost=0.0001, max_hold_bars=0),  # BUY SL
        dict(direction=1, entry_price=1.100, sl=1.080, tp=1.105, slippage_cost=0.0, max_hold_bars=0),  # BUY TP
        dict(
            direction=1, entry_price=1.100, sl=1.096, tp=1.105, slippage_cost=0.0, max_hold_bars=0
        ),  # BUY SL+TP same bar
        dict(
            direction=1, entry_price=1.085, sl=1.098, tp=1.120, slippage_cost=0.0, max_hold_bars=0
        ),  # BUY gap below SL? Wait f_open=1.100 -> bar 1 f_open=1.090 <= sl=1.092
        dict(
            direction=1, entry_price=1.105, sl=1.092, tp=1.120, slippage_cost=0.0, max_hold_bars=0
        ),  # BUY SL at bar 1 open
        dict(
            direction=-1, entry_price=1.100, sl=1.095, tp=1.080, slippage_cost=0.0001, max_hold_bars=0
        ),  # SELL gap open >= SL
        dict(
            direction=-1, entry_price=1.100, sl=1.104, tp=1.096, slippage_cost=0.0, max_hold_bars=0
        ),  # SELL SL+TP same bar
        dict(direction=-1, entry_price=1.100, sl=1.104, tp=1.080, slippage_cost=0.0, max_hold_bars=0),  # SELL SL
        dict(direction=-1, entry_price=1.100, sl=1.120, tp=1.096, slippage_cost=0.0, max_hold_bars=0),  # SELL TP
        dict(direction=-1, entry_price=1.100, sl=1.120, tp=1.080, slippage_cost=0.0, max_hold_bars=2),  # time_exit
        dict(direction=1, entry_price=1.100, sl=1.100, tp=1.120, slippage_cost=0.0, max_hold_bars=1),  # risk_dist == 0
    ]
    for kw in scenarios:
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        r_res = sim_trade_outcome_f64(
            future_opens=o, future_highs=h, future_lows=l, future_closes=c, future_timestamps=t, **kw
        )
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        f_res = sim_trade_outcome_f64(
            future_opens=o, future_highs=h, future_lows=l, future_closes=c, future_timestamps=t, **kw
        )
        assert r_res is not None and f_res is not None
        assert r_res["exit_reason"] == f_res["exit_reason"]
        assert r_res["bars_held"] == f_res["bars_held"]
        assert r_res["exit_timestamp"] == f_res["exit_timestamp"]
        assert np.isclose(r_res["exit_price"], f_res["exit_price"])
        assert np.isclose(r_res["r_multiple"], f_res["r_multiple"])

    # Validation / NaN / Inf checks for sim_trade_outcome_f64 & sim_batch_trade_outcomes_f64
    assert (
        sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, np.array([]), np.array([]), np.array([]), np.array([]), np.array([]))
        is None
    )
    assert sim_trade_outcome_f64(0, 1.1, 1.09, 1.12, o, h, l, c, t) is None
    assert sim_trade_outcome_f64(1, float("nan"), 1.09, 1.12, o, h, l, c, t) is None
    assert sim_trade_outcome_f64(1, 1.1, -1.0, 1.12, o, h, l, c, t) is None
    o_bad = o.copy()
    o_bad[0] = float("inf")
    assert sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, o_bad, h, l, c, t) is None
    assert sim_batch_trade_outcomes_f64([1], [0], [1.1], [1.09], [1.12], o_bad, h, l, c, t) is None

    # Alignment, summary, equity/drawdown fallback parity (including negative Inf & wipeout)
    p = np.array([100, 200, 300, 500], dtype=np.int64)
    s = np.array([150, 250, 400], dtype=np.int64)
    for disable in (False, True):
        if disable:
            monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        else:
            monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

        assert list(sim_align_timeframes_i64(p, s)) == [-1, 0, 1, 2]
        assert sim_align_timeframes_i64(np.array([], dtype=np.int64), s) is None

        for rets in (
            np.array([0.05, -0.02, 0.04, -0.01], dtype=np.float64),
            np.array([0.05], dtype=np.float64),
            np.array([0.0, 0.0], dtype=np.float64),
            np.array([-1.2, 0.1], dtype=np.float64),
        ):
            summ = sim_performance_summary_f64(rets)
            eq_dd = sim_equity_and_drawdown_f64(rets)
            assert summ is not None and eq_dd is not None
        assert sim_performance_summary_f64(np.array([], dtype=np.float64)) is None
        assert sim_equity_and_drawdown_f64(np.array([], dtype=np.float64)) is None
        assert sim_performance_summary_f64(np.array([0.01, float("inf")])) is None
        assert sim_equity_and_drawdown_f64(np.array([0.01, float("-inf")])) is None

    # Mock C-ABI returning error (-1) -> all sim wrappers must fail closed (never silently fall back)
    class _ErrSimLib:
        def monika_sim_trade_outcome_f64(self, *_args):
            return -1

        def monika_sim_batch_trade_outcomes_f64(self, *_args):
            return -1

        def monika_sim_align_timeframes_i64(self, *_args):
            return -1

        def monika_sim_performance_summary_f64(self, *_args):
            return -1

        def monika_sim_equity_and_drawdown_f64(self, *_args):
            return -1

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: _ErrSimLib())
    assert sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, o, h, l, c, t) is None
    assert sim_batch_trade_outcomes_f64([1], [0], [1.1], [1.09], [1.12], o, h, l, c, t) is None
    assert sim_align_timeframes_i64(p, s) is None
    assert sim_performance_summary_f64(np.array([0.01, -0.01])) is None
    assert sim_equity_and_drawdown_f64(np.array([0.01, -0.01])) is None
