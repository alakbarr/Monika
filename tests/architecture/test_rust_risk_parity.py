# ==============================================================================
# File: tests/core/test_rust_risk_parity.py
# Description: Rigorous numerical & fail-closed parity tests for native Rust risk kernels.
# ==============================================================================

from __future__ import annotations

import math
import numpy as np
import pytest

from monika.core.native import _ffi_loader, _risk_ffi
from monika.core.native.rust_bridge import (
    eval_equity_paths_f64,
    is_rust_accelerator_available,
    monte_carlo_simulate_f64,
    risk_calculate_lots_f64,
    risk_drawdown_breaker_f64,
    risk_round_lot_down_f64,
    risk_validate_sl_tp_f64,
)


@pytest.fixture(scope="module")
def require_rust():
    assert is_rust_accelerator_available() is True, "monika_core_rs native accelerator must be built and loadable"


def test_risk_round_lot_down_parity(require_rust):
    # Strict floor rounding down to lot step
    assert risk_round_lot_down_f64(0.158, 0.01) == 0.15
    assert risk_round_lot_down_f64(0.150, 0.01) == 0.15
    assert risk_round_lot_down_f64(0.009, 0.01) == 0.0
    assert risk_round_lot_down_f64(1.79, 0.1) == 1.7
    assert risk_round_lot_down_f64(5.99, 1.0) == 5.0

    # Fail closed on negative or non-positive
    assert risk_round_lot_down_f64(-0.5, 0.01) == 0.0
    assert risk_round_lot_down_f64(0.0, 0.01) == 0.0
    assert risk_round_lot_down_f64(1.5, -0.01) == 0.0

    # Fail closed on NaN and Inf
    assert risk_round_lot_down_f64(float("nan"), 0.01) == 0.0
    assert risk_round_lot_down_f64(1.5, float("nan")) == 0.0
    assert risk_round_lot_down_f64(float("inf"), 0.01) == 0.0


def test_risk_calculate_lots_parity(require_rust):
    # Equity $10,000, 1% risk ($100), SL 20 pips, pip value $10/lot
    # Raw lots = 100 / (20 * 10) = 0.50 lots
    lots = risk_calculate_lots_f64(
        equity=10000.0,
        risk_pct=1.0,
        sl_distance_pips=20.0,
        pip_val_per_lot=10.0,
        lot_step=0.01,
        min_lot=0.01,
        max_lot=5.0,
    )
    assert lots is not None
    assert np.isclose(lots, 0.50)

    # Max lot cap enforcement
    capped = risk_calculate_lots_f64(
        equity=1000000.0,
        risk_pct=2.0,
        sl_distance_pips=10.0,
        pip_val_per_lot=10.0,
        lot_step=0.01,
        min_lot=0.01,
        max_lot=10.0,
    )
    assert capped == 10.0

    # Under min lot -> fail closed to 0.0
    tiny = risk_calculate_lots_f64(
        equity=100.0,
        risk_pct=0.1,  # $0.10 risk
        sl_distance_pips=50.0,
        pip_val_per_lot=10.0,
        lot_step=0.01,
        min_lot=0.01,
        max_lot=5.0,
    )
    assert tiny == 0.0


def test_risk_calculate_lots_fail_closed_on_invalid(require_rust):
    # Zero / negative equity or distance must return None
    assert risk_calculate_lots_f64(0.0, 1.0, 20.0, 10.0, 0.01, 0.01) is None
    assert risk_calculate_lots_f64(10000.0, 0.0, 20.0, 10.0, 0.01, 0.01) is None
    assert risk_calculate_lots_f64(10000.0, 1.0, -5.0, 10.0, 0.01, 0.01) is None
    assert risk_calculate_lots_f64(float("nan"), 1.0, 20.0, 10.0, 0.01, 0.01) is None


def test_risk_validate_sl_tp_parity(require_rust):
    # Valid BUY
    res_buy = risk_validate_sl_tp_f64(
        direction=1,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        pip_size=0.0001,
    )
    assert res_buy is not None
    sl_dist_price, sl_dist_pips, rr = res_buy
    assert np.isclose(sl_dist_price, 0.0050)
    assert np.isclose(sl_dist_pips, 50.0)
    assert np.isclose(rr, 2.0)

    # Inverted BUY (SL >= Entry) -> must return None
    assert risk_validate_sl_tp_f64(1, 1.1000, 1.1050, 1.1100, 0.0001) is None

    # Valid SELL
    res_sell = risk_validate_sl_tp_f64(
        direction=-1,
        entry_price=1.1000,
        stop_loss=1.1050,
        take_profit=1.0900,
        pip_size=0.0001,
    )
    assert res_sell is not None
    sl_dist_price, sl_dist_pips, rr = res_sell
    assert np.isclose(sl_dist_price, 0.0050)
    assert np.isclose(sl_dist_pips, 50.0)
    assert np.isclose(rr, 2.0)

    # Inverted SELL (SL <= Entry) -> must return None
    assert risk_validate_sl_tp_f64(-1, 1.1000, 1.0950, 1.0900, 0.0001) is None


def test_risk_drawdown_breaker_parity(require_rust):
    # Normal safe state
    safe = risk_drawdown_breaker_f64(
        current_equity=9700.0,
        peak_equity=10000.0,
        daily_start_equity=9800.0,
        max_drawdown_pct=5.0,
        daily_loss_limit_pct=3.0,
    )
    assert safe is not None
    assert safe["is_breached"] is False
    assert safe["breach_reason"] == "none"
    assert np.isclose(safe["current_drawdown_pct"], 3.0)

    # Breached max drawdown
    breached = risk_drawdown_breaker_f64(
        current_equity=9400.0,
        peak_equity=10000.0,
        daily_start_equity=9800.0,
        max_drawdown_pct=5.0,
        daily_loss_limit_pct=5.0,
    )
    assert breached is not None
    assert breached["is_breached"] is True
    assert breached["breach_reason"] == "max_drawdown"

    # Fail closed on NaN
    nan_guard = risk_drawdown_breaker_f64(
        current_equity=float("nan"),
        peak_equity=10000.0,
        daily_start_equity=9800.0,
        max_drawdown_pct=5.0,
        daily_loss_limit_pct=3.0,
    )
    assert nan_guard is not None
    assert nan_guard["is_breached"] is True
    assert nan_guard["breach_reason"] == "invalid_state"


def test_risk_parity_non_decimal_steps_and_negative_limits(monkeypatch, require_rust):
    for disable in (False, True):
        if disable:
            monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        else:
            monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

        assert risk_round_lot_down_f64(0.49, 0.25) == 0.25
        assert risk_round_lot_down_f64(0.50, 0.25) == 0.50

        # Conflicting min_lot > max_lot -> fail closed to 0.0
        assert risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.50, 0.25) == 0.0
        assert risk_validate_sl_tp_f64(1, 1.1000, 1.0950, float("inf"), 0.0001) is None

        # Negative / zero drawdown limit must fail closed (never treated as infinite threshold)
        neg_limit = risk_drawdown_breaker_f64(9900.0, 10000.0, 9900.0, -5.0, 3.0)
        assert neg_limit is not None
        assert neg_limit["is_breached"] is True
        assert neg_limit["breach_reason"] == "invalid_state"

        zero_daily = risk_drawdown_breaker_f64(9900.0, 10000.0, 9900.0, 5.0, 0.0)
        assert zero_daily is not None
        assert zero_daily["is_breached"] is True
        assert zero_daily["breach_reason"] == "invalid_state"


def test_monte_carlo_and_eval_equity_fail_closed_and_fallback(monkeypatch, require_rust):
    rets = np.array([0.02, -0.01, 0.03, -0.02, 0.015, 0.01], dtype=np.float64)
    mat = np.vstack([rets, rets[::-1]])

    # Valid Rust simulation across modes (0=bootstrap, 1=permutation, 2=cbb)
    for mode_code in (0, 1, 2):
        res = monte_carlo_simulate_f64(rets, 20, 10000.0, 0.25, mode_code=mode_code, block_size=2, seed=7)
        assert res is not None
        dds, eqs, ruin = res
        assert dds.shape == (20,) and eqs.shape == (20,) and 0 <= ruin <= 20

    # Invalid inputs and non-finite guards fail closed
    assert eval_equity_paths_f64(rets, 10000.0, 0.5) is None  # wrong ndim
    assert eval_equity_paths_f64(np.empty((0, 3)), 10000.0, 0.5) is None
    assert eval_equity_paths_f64(mat, 0.0, 0.5) is None
    for bad in (-0.01, 1.01, float("nan"), float("inf"), float("-inf")):
        assert eval_equity_paths_f64(mat, 10000.0, bad) is None
        assert monte_carlo_simulate_f64(rets, 10, 10000.0, bad) is None
    assert eval_equity_paths_f64(np.array([[0.01, float("nan")]]), 10000.0, 0.5) is None

    assert monte_carlo_simulate_f64(mat, 10, 10000.0, 0.5) is None  # wrong ndim
    assert monte_carlo_simulate_f64(rets, 0, 10000.0, 0.5) is None
    assert monte_carlo_simulate_f64(rets, 10, 10000.0, 0.5, mode_code=9) is None
    assert monte_carlo_simulate_f64(rets, 10, 10000.0, 0.5, block_size=-1) is None
    assert monte_carlo_simulate_f64(np.array([0.01, float("inf")]), 10, 10000.0, 0.5) is None

    # Disabled Rust -> returns None
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert eval_equity_paths_f64(mat, 10000.0, 0.5) is None
    assert monte_carlo_simulate_f64(rets, 10, 10000.0, 0.5) is None


def test_risk_wrappers_fallback_branches_and_fail_closed_c_abi(monkeypatch):
    # Python fallback coverage (max_lot clamp, denom overflow, SL/TP sell & invalid, drawdown all reasons)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert risk_calculate_lots_f64(10000.0, 1.0, 1e308, 1e308, 0.01, 0.01, 10.0) is None
    assert risk_calculate_lots_f64(10000.0, 1e308, 1.0, 1e-308, 0.01, 0.01, 10.0) is None
    assert risk_calculate_lots_f64(10000.0, 5.0, 10.0, 10.0, 0.01, 0.01, 0.25) == 0.25
    assert risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0) == 0.50
    assert risk_round_lot_down_f64(0.005, 0.01) == 0.0
    assert risk_round_lot_down_f64(6e-9, 6e-9) == 0.0

    assert risk_validate_sl_tp_f64(1, 1.1000, 1.1050, 1.1100, 0.0001) is None
    assert risk_validate_sl_tp_f64(1, 1.1000, 1.0900, 1.0950, 0.0001) is None
    buy_zero_tp = risk_validate_sl_tp_f64(1, 1.1000, 1.0900, 0.0, 0.0001)
    assert buy_zero_tp is not None and buy_zero_tp[2] == 0.0
    buy_valid = risk_validate_sl_tp_f64(1, 1.1000, 1.0900, 1.1200, 0.0001)
    assert buy_valid is not None and abs(buy_valid[2] - 2.0) < 1e-6
    assert risk_validate_sl_tp_f64(-1, 1.1000, 1.0900, 1.0800, 0.0001) is None
    assert risk_validate_sl_tp_f64(-1, 1.1000, 1.1100, 1.1200, 0.0001) is None
    assert risk_validate_sl_tp_f64(0, 1.1000, 1.0900, 1.1200, 0.0001) is None
    sell_res = risk_validate_sl_tp_f64(-1, 1.1000, 1.1100, 0.0, 0.0001)
    assert sell_res is not None and sell_res[2] == 0.0

    assert risk_drawdown_breaker_f64(9800.0, 10000.0, 10000.0, 5.0, 5.0)["breach_reason"] == "none"
    assert risk_drawdown_breaker_f64(9400.0, 10000.0, 9500.0, 5.0, 5.0)["breach_reason"] == "max_drawdown"
    assert risk_drawdown_breaker_f64(9400.0, 9500.0, 10000.0, 5.0, 5.0)["breach_reason"] == "daily_loss_limit"
    assert risk_drawdown_breaker_f64(9000.0, 10000.0, 10000.0, 5.0, 5.0)["breach_reason"] == "both"
    assert risk_drawdown_breaker_f64(10500.0, 10000.0, 10000.0, 5.0, 5.0)["daily_drawdown_pct"] == 0.0

    # Mock C-ABI error returns -> wrappers must fail closed (never fall back to Python)
    class _SymCallable:
        def __call__(self, *_args):
            return -1

    err_lib = type(
        "_ErrRiskLib",
        (),
        {
            "monika_eval_equity_paths_f64": _SymCallable(),
            "monika_monte_carlo_simulate_f64": _SymCallable(),
            "monika_risk_calculate_lots_f64": _SymCallable(),
            "monika_risk_validate_sl_tp_f64": _SymCallable(),
            "monika_risk_drawdown_breaker_f64": _SymCallable(),
        },
    )()
    min_lib = type(
        "_MinLib",
        (),
        {
            "monika_eval_equity_paths_f64": _SymCallable(),
            "monika_monte_carlo_simulate_f64": _SymCallable(),
        },
    )()
    _risk_ffi.register_signatures(min_lib)
    _risk_ffi.register_signatures(err_lib)

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: err_lib)
    assert eval_equity_paths_f64(np.array([[0.01]]), 10000.0, 0.5) is None
    assert monte_carlo_simulate_f64(np.array([0.01, 0.02]), 5, 10000.0, 0.5) is None
    assert risk_calculate_lots_f64(10000.0, 1.0, 10.0, 10.0, 0.01, 0.01, 10.0) is None
    assert risk_validate_sl_tp_f64(1, 1.10, 1.09, 1.12, 0.0001) is None
    failed_breaker = risk_drawdown_breaker_f64(9900.0, 10000.0, 9900.0, 5.0, 5.0)
    assert failed_breaker == {
        "is_breached": True,
        "breach_reason": "invalid_state",
        "current_drawdown_pct": 100.0,
        "daily_drawdown_pct": 100.0,
    }
