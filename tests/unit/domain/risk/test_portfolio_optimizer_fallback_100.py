"""Branch-coverage tests for portfolio_optimizer pure-Python fallbacks (Rust & SciPy disabled)."""

from __future__ import annotations

import importlib

import numpy as np
import pytest

from monika.domain.risk import portfolio_optimizer as po_mod


def test_portfolio_optimizer_rust_and_scipy_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise SLSQP, pure-NumPy gradient ascent, and pure-Python HRP fallbacks when Rust is disabled."""
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    cov = np.array(
        [
            [0.04, 0.005, 0.002, 0.001],
            [0.005, 0.09, 0.004, 0.003],
            [0.002, 0.004, 0.02, 0.001],
            [0.001, 0.003, 0.001, 0.05],
        ],
        dtype=np.float64,
    )
    er = np.array([0.08, 0.12, 0.05, 0.07], dtype=np.float64)
    syms = ["EURUSD", "XAUUSD", "USDJPY", "GBPUSD"]

    opt_scipy = po_mod.PortfolioOptimizer(syms, cov, expected_returns=er)
    res_mv_scipy = opt_scipy.solve_mean_variance(max_weight=0.6)
    assert abs(sum(res_mv_scipy.weights.values()) - 1.0) < 1e-2

    res_hrp_scipy = opt_scipy.solve_hrp()
    assert abs(sum(res_hrp_scipy.weights.values()) - 1.0) < 1e-2

    # Reload with scipy unavailable to cover pure-NumPy projected gradient ascent & degenerate HRP weights
    try:
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.core.platform.is_optional_package_available",
                lambda _name: False,
            )
            reloaded = importlib.reload(po_mod)
            opt_np = reloaded.PortfolioOptimizer(syms, cov, expected_returns=er)
            res_mv_np = opt_np.solve_mean_variance(max_weight=0.6)
            assert abs(sum(res_mv_np.weights.values()) - 1.0) < 1e-2

            zero_cov = np.zeros((4, 4), dtype=np.float64)
            opt_zero = reloaded.PortfolioOptimizer(syms, zero_cov, expected_returns=er)
            res_hrp_zero = opt_zero.solve_hrp()
            assert abs(sum(res_hrp_zero.weights.values()) - 1.0) < 1e-2

            # Degenerate zero-sum weights fallback (line 541)
            nan_cov = np.full((4, 4), np.nan, dtype=np.float64)
            opt_nan = reloaded.PortfolioOptimizer(syms, nan_cov, expected_returns=er)
            res_nan = opt_nan.solve_hrp()
            assert abs(sum(res_nan.weights.values()) - 1.0) < 1e-2
    finally:
        importlib.reload(po_mod)
