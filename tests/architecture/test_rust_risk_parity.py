# ==============================================================================
# File: tests/core/test_rust_risk_parity.py
# Description: Rigorous numerical & fail-closed parity tests for native Rust risk kernels.
# ==============================================================================

from __future__ import annotations

import numpy as np
import pytest

from monika.core.native import _ffi_loader, _risk_ffi
from monika.core.native.rust_bridge import (
    eval_equity_paths_f64,
    is_rust_accelerator_available,
    monte_carlo_simulate_f64,
)


@pytest.fixture(scope="module")
def require_rust():
    assert is_rust_accelerator_available() is True, "monika_core_rs native accelerator must be built and loadable"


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


def test_wave1_quant_rust_parity_and_guards(require_rust, monkeypatch):
    from monika.core.native import _quant_ffi
    from monika.core.native.rust_bridge import (
        adf_test_f64,
        durbin_watson_f64,
        garch11_fit_f64,
        gpd_fit_mle_f64,
        ljung_box_f64,
        solve_hrp_f64,
        solve_max_sharpe_f64,
    )

    rng = np.random.default_rng(123)
    rets = rng.normal(0.0, 1.0, 220)
    g_n = garch11_fit_f64(rets, dist="normal")
    g_t = garch11_fit_f64(rets, dist="studentst")
    assert g_n is not None and g_n["converged"] is True and g_n["vol_q25"] <= g_n["vol_q75"] <= g_n["vol_q90"]
    assert g_t is not None and g_t["converged"] is True and 2.05 <= g_t["nu"] <= 300.0
    assert garch11_fit_f64(rets, dist="laplace") is None
    assert garch11_fit_f64(rets[:10], dist="normal") is None
    assert garch11_fit_f64(np.zeros((2, 30)), dist="normal") is None

    exc = (rng.pareto(2.5, 80) + 1e-3) * 0.01
    gpd_res = gpd_fit_mle_f64(exc)
    assert gpd_res is not None and -0.8 <= gpd_res[0] <= 1.5 and gpd_res[1] > 1e-8
    assert gpd_fit_mle_f64(exc[:5]) is None
    assert gpd_fit_mle_f64(np.zeros((2, 10))) is None
    assert gpd_fit_mle_f64(np.array([-1.0] * 10)) is None

    ar = np.zeros(120)
    for i in range(1, 120):
        ar[i] = 0.4 * ar[i - 1] + rng.normal(0.0, 1.0)
    adf_res = adf_test_f64(ar, max_lag=-1, autolag="AIC")
    assert adf_res is not None and adf_res[1] < 0.05
    assert adf_test_f64(ar, max_lag=99, autolag="AIC") is None
    assert adf_test_f64(ar, max_lag=-1, autolag="BAD") is None
    assert adf_test_f64(ar[:3], max_lag=0, autolag="fixed") is None
    assert adf_test_f64(np.zeros((2, 20))) is None

    lb_res = ljung_box_f64(ar, [1, 3, 5])
    assert lb_res is not None and lb_res[0].shape == (3,) and lb_res[1].shape == (3,)
    assert ljung_box_f64(ar, []) is None
    assert ljung_box_f64(ar[:2], [1]) is None
    assert ljung_box_f64(ar, [999]) is None
    assert ljung_box_f64(np.zeros((2, 10)), [1]) is None

    dw = durbin_watson_f64(ar)
    assert dw is not None and 0.0 <= dw <= 4.0
    assert durbin_watson_f64(ar[:1]) is None
    assert durbin_watson_f64(np.zeros(10)) is None
    assert durbin_watson_f64(np.zeros((2, 10))) is None

    cov = np.array([[0.04, 0.01, 0.0], [0.01, 0.09, 0.02], [0.0, 0.02, 0.06]])
    mu = np.array([0.08, 0.12, 0.05])
    mv_res = solve_max_sharpe_f64(cov, mu, risk_free_rate=0.0, max_weight=0.6)
    assert mv_res is not None and abs(float(np.sum(mv_res[0])) - 1.0) < 1e-8
    assert solve_max_sharpe_f64(cov, mu[:2]) is None
    assert solve_max_sharpe_f64(np.zeros(3), mu) is None
    assert solve_max_sharpe_f64(cov, np.zeros((2, 3))) is None

    # All-negative excess returns MUST still maximize Sharpe vs min-variance
    neg_mv = solve_max_sharpe_f64(np.array([[0.04, 0.0], [0.0, 0.09]]), np.array([-0.02, -0.20]), max_weight=1.0)
    assert neg_mv is not None and neg_mv[0][0] > 0.90

    hrp_w = solve_hrp_f64(cov)
    assert hrp_w is not None and abs(float(np.sum(hrp_w)) - 1.0) < 1e-8
    assert solve_hrp_f64(np.zeros((2, 3))) is None
    assert solve_hrp_f64(np.zeros(3)) is None

    # Mock C-ABI error & missing library branches
    class _FailQuant:
        def __call__(self, *_a):
            return -1

    err_q = type(
        "_ErrQuant",
        (),
        {
            "monika_garch11_fit_f64": _FailQuant(),
            "monika_gpd_fit_mle_f64": _FailQuant(),
            "monika_adf_test_f64": _FailQuant(),
            "monika_ljung_box_f64": _FailQuant(),
            "monika_durbin_watson_f64": _FailQuant(),
            "monika_solve_max_sharpe_f64": _FailQuant(),
            "monika_solve_hrp_f64": _FailQuant(),
        },
    )()
    _quant_ffi.register_signatures(err_q)
    _quant_ffi.register_signatures(object())
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: err_q)
    assert garch11_fit_f64(rets) is None
    assert gpd_fit_mle_f64(exc) is None
    assert adf_test_f64(ar) is None
    assert ljung_box_f64(ar, [1]) is None
    assert durbin_watson_f64(ar) is None
    assert solve_max_sharpe_f64(cov, mu) is None
    assert solve_hrp_f64(cov) is None
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: None)
    assert garch11_fit_f64(rets) is None
    assert gpd_fit_mle_f64(exc) is None
    assert adf_test_f64(ar) is None
    assert ljung_box_f64(ar, [1]) is None
    assert durbin_watson_f64(ar) is None
    assert solve_max_sharpe_f64(cov, mu) is None
    assert solve_hrp_f64(cov) is None

    # Cover garch_volatility.py native regimes (EXTREME/HIGH/LOW/NORMAL/Student-t) & statistical_tests NaN pval
    from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine
    from monika.application.backtest.statistical_tests import TimesFMResidualValidator
    from monika.core.native import rust_bridge as rb_mod

    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: _quant_ffi._ffi_loader._LIB_INSTANCE)
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    base_fit = {
        "mu": 0.0,
        "omega": 0.05,
        "alpha": 0.10,
        "beta": 0.80,
        "nu": 6.5,
        "current_vol": 1.0,
        "forecast_vol_1step": 1.0,
        "vol_q25": 0.8,
        "vol_q75": 1.2,
        "vol_q90": 1.5,
        "log_likelihood": -10.0,
        "aic": 30.0,
        "bic": 35.0,
        "converged": True,
    }
    for fc, expected_regime in ((2.0, "EXTREME"), (1.3, "HIGH"), (0.5, "LOW"), (1.0, "NORMAL")):
        monkeypatch.setattr(
            rb_mod, "garch11_fit_f64", lambda *_a, _fc=fc, **_k: {**base_fit, "forecast_vol_1step": _fc}
        )
        res_g = GarchVolatilityEngine.estimate_garch11(rets, is_returns=True, dist="t")
        assert res_g.volatility_regime == expected_regime and "nu" in res_g.parameters
    monkeypatch.setattr(rb_mod, "ljung_box_f64", lambda *_a, **_k: (np.array([1.0]), np.array([float("nan")])))
    assert TimesFMResidualValidator.validate_residuals(ar, np.zeros_like(ar), lags=[1]).status == "ERROR"

    # Cover gpd_fit_mle_f64 post-FFI out-of-range guard
    orig_gpd = _quant_ffi.bind_fast_fn

    def _bad_gpd_bind(lib, name, restype, argtypes):
        if name == "monika_gpd_fit_mle_f64":
            import ctypes

            def _fake(_p, _n, x_addr, s_addr, c_addr):
                ctypes.c_double.from_address(x_addr).value = 9.0
                ctypes.c_double.from_address(s_addr).value = 1.0
                ctypes.c_int32.from_address(c_addr).value = 1
                return 0

            return _fake
        return orig_gpd(lib, name, restype, argtypes)

    monkeypatch.setattr(_quant_ffi, "bind_fast_fn", _bad_gpd_bind)
    monkeypatch.setattr(rb_mod, "gpd_fit_mle_f64", _quant_ffi.gpd_fit_mle_f64)
    assert _quant_ffi.gpd_fit_mle_f64(exc) is None


def test_risk_wrappers_fallback_branches_and_fail_closed_c_abi(monkeypatch):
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
        },
    )()
    _risk_ffi.register_signatures(err_lib)

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    monkeypatch.setattr(_ffi_loader, "_load_library", lambda: err_lib)
    assert eval_equity_paths_f64(np.array([[0.01]]), 10000.0, 0.5) is None
    assert monte_carlo_simulate_f64(np.array([0.01, 0.02]), 5, 10000.0, 0.5) is None
