"""Wave 3 tests: panic-safe FFI guards, zero-variance Sharpe parity, and Rust copula kernels."""

from __future__ import annotations

import time
import types

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from monika.application.analysis.calculators import copula_tail_risk
from monika.core.native import _stats_ffi, rust_bridge


def _require_rust_stats() -> None:
    if not rust_bridge.is_rust_accelerator_available():
        pytest.skip("Rust native library unavailable")


def test_rust_bridge_exposes_stats_symbols() -> None:
    assert hasattr(rust_bridge, "kendall_tau_f64")
    assert hasattr(rust_bridge, "average_ranks_f64")
    assert "kendall_tau_f64" in rust_bridge.__all__
    assert "average_ranks_f64" in rust_bridge.__all__


def test_stats_ffi_register_signatures_missing_and_present() -> None:
    register_fn = _stats_ffi.register_signatures
    dummy_empty = types.SimpleNamespace()
    register_fn(dummy_empty)
    assert not hasattr(dummy_empty, "monika_kendall_tau_f64")

    dummy_full = types.SimpleNamespace(
        monika_kendall_tau_f64=types.SimpleNamespace(),
        monika_average_ranks_f64=types.SimpleNamespace(),
    )
    register_fn(dummy_full)
    assert dummy_full.monika_kendall_tau_f64.argtypes is not None
    assert dummy_full.monika_average_ranks_f64.argtypes is not None


def test_stats_ffi_fail_closed_and_disable_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_stats()

    # Empty and mismatched lengths
    assert rust_bridge.kendall_tau_f64(np.array([]), np.array([])) is None
    assert rust_bridge.kendall_tau_f64(np.array([1.0, 2.0]), np.array([1.0])) is None
    assert rust_bridge.average_ranks_f64(np.array([])) is None

    # Single element edge cases
    assert rust_bridge.kendall_tau_f64(np.array([1.5]), np.array([-2.0])) == 0.0
    assert rust_bridge.kendall_tau_f64(np.array([np.nan]), np.array([1.0])) is None
    assert rust_bridge.kendall_tau_f64(np.array([1.0]), np.array([np.inf])) is None

    # Non-finite rejection in C-ABI
    assert rust_bridge.kendall_tau_f64(np.array([1.0, np.nan]), np.array([1.0, 2.0])) is None
    assert rust_bridge.kendall_tau_f64(np.array([1.0, 2.0]), np.array([1.0, np.inf])) is None
    assert rust_bridge.average_ranks_f64(np.array([1.0, np.nan, 2.0])) is None
    assert rust_bridge.average_ranks_f64(np.array([1.0, -np.inf, 2.0])) is None

    # Disable switch returns None cleanly
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    assert rust_bridge.kendall_tau_f64(np.array([1.0, 2.0, 3.0]), np.array([3.0, 2.0, 1.0])) is None
    assert rust_bridge.average_ranks_f64(np.array([3.0, 1.0, 2.0])) is None


def test_kendall_tau_exact_parity_with_ties_and_speed(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_stats()
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    rng = np.random.default_rng(12345)
    cases = [
        (np.array([1.0, 2.0, 3.0, 4.0, 5.0]), np.array([1.0, 2.0, 3.0, 4.0, 5.0])),
        (np.array([1.0, 2.0, 3.0, 4.0, 5.0]), np.array([5.0, 4.0, 3.0, 2.0, 1.0])),
        (np.array([1.0, 1.0, 2.0, 2.0, 3.0]), np.array([2.0, 1.0, 2.0, 1.0, 3.0])),
        (np.array([5.0, 5.0, 5.0, 5.0]), np.array([1.0, 2.0, 3.0, 4.0])),
        (np.array([1.0, 2.0, 3.0, 4.0]), np.array([7.0, 7.0, 7.0, 7.0])),
        (rng.integers(0, 8, size=120).astype(np.float64), rng.integers(0, 8, size=120).astype(np.float64)),
        (rng.standard_normal(150), rng.standard_normal(150)),
    ]

    for x, y in cases:
        rust_tau = rust_bridge.kendall_tau_f64(x, y)
        py_tau = copula_tail_risk._kendall_tau_numpy(x, y)
        assert rust_tau is not None
        assert rust_tau == pytest.approx(py_tau, rel=1e-12, abs=1e-12)
        if py_tau == 0.0:
            # Ensure -0.0 is normalized to +0.0
            assert str(rust_tau) == "0.0"

    # Throughput check on n=2000 (after warmup call above)
    x_big = rng.standard_normal(2000)
    y_big = 0.7 * x_big + 0.3 * rng.standard_normal(2000)
    t0 = time.perf_counter()
    tau_big = rust_bridge.kendall_tau_f64(x_big, y_big)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert tau_big is not None
    assert 0.4 < tau_big < 0.9
    assert elapsed_ms < 5.0


def test_average_ranks_parity_against_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_stats()
    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)

    rng = np.random.default_rng(77)
    samples = [
        np.array([3.0, 1.0, 4.0, 1.0, 5.0, 9.0, 2.0, 6.0, 5.0]),
        np.array([42.0]),
        np.array([2.0, 2.0, 2.0, 2.0]),
        rng.integers(-5, 5, size=250).astype(np.float64),
        rng.standard_normal(250),
    ]
    for arr in samples:
        rust_ranks = rust_bridge.average_ranks_f64(arr)
        pd_ranks = pd.Series(arr).rank(method="average").to_numpy(dtype=np.float64)
        assert rust_ranks is not None
        np.testing.assert_allclose(rust_ranks, pd_ranks, rtol=1e-12, atol=1e-12)


def test_copula_tail_risk_rust_vs_python_fallback_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_rust_stats()
    rng = np.random.default_rng(999)
    n = 300
    factor = rng.standard_normal(n)
    a = pd.Series(0.8 * factor + 0.2 * rng.standard_normal(n))
    b = pd.Series(0.8 * factor + 0.2 * rng.standard_normal(n))
    a_with_nan = pd.concat([a, pd.Series([np.nan, np.inf])])
    b_with_nan = pd.concat([b, pd.Series([1.0, np.nan])])

    monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
    cdf_rust = copula_tail_risk.empirical_cdf(a_with_nan)
    report_rust = copula_tail_risk.evaluate_joint_tail_risk(a_with_nan, b_with_nan)
    clayton_rust = copula_tail_risk.fit_clayton_copula(a.to_numpy(), b.to_numpy())

    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    cdf_py = copula_tail_risk.empirical_cdf(a_with_nan)
    report_py = copula_tail_risk.evaluate_joint_tail_risk(a_with_nan, b_with_nan)
    clayton_py = copula_tail_risk.fit_clayton_copula(a.to_numpy(), b.to_numpy())

    np.testing.assert_allclose(cdf_rust, cdf_py, rtol=1e-12, atol=1e-12, equal_nan=True)
    assert report_rust == report_py
    assert clayton_rust["theta"] == pytest.approx(clayton_py["theta"], rel=1e-12, abs=1e-12)
    assert clayton_rust["lower_tail_dependence"] == pytest.approx(
        clayton_py["lower_tail_dependence"], rel=1e-12, abs=1e-12
    )

    # Insufficient valid points returns NaNs in empirical_cdf and fail-closed report
    short = np.array([1.0, np.nan, 2.0, 3.0])
    assert np.all(np.isnan(copula_tail_risk.empirical_cdf(short)))

    # NaN return from kendall_tau_f64 is guarded to 0.0 -> (0.0, 0.0)
    monkeypatch.setattr(copula_tail_risk, "kendall_tau_f64", lambda _u, _v: float("nan"))
    assert copula_tail_risk.fit_copula_from_tau(a.to_numpy(), b.to_numpy()) == (0.0, 0.0)


def test_sim_performance_summary_zero_variance_rust_vs_fallback_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_rust_stats()
    for rets in (
        np.array([0.02, 0.02, 0.02, 0.02], dtype=np.float64),
        np.array([-0.01, -0.01, -0.01], dtype=np.float64),
        np.array([0.0, 0.0, 0.0], dtype=np.float64),
        np.array([0.02, -0.01, 0.03, -0.01, 0.02], dtype=np.float64),
    ):
        monkeypatch.delenv("MONIKA_DISABLE_RUST_ACCEL", raising=False)
        rust_summary = rust_bridge.sim_performance_summary_f64(rets)
        monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
        py_summary = rust_bridge.sim_performance_summary_f64(rets)

        assert rust_summary is not None and py_summary is not None
        assert rust_summary["total_trades"] == py_summary["total_trades"]
        assert rust_summary["winning_trades"] == py_summary["winning_trades"]
        assert rust_summary["losing_trades"] == py_summary["losing_trades"]
        assert rust_summary["per_trade_sharpe"] == pytest.approx(py_summary["per_trade_sharpe"], rel=1e-12, abs=1e-12)
        if np.all(rets == rets[0]):
            assert rust_summary["per_trade_sharpe"] == 0.0
            assert py_summary["per_trade_sharpe"] == 0.0


@settings(max_examples=40, deadline=None)
@given(
    pairs=st.lists(
        st.tuples(
            st.floats(allow_nan=True, allow_infinity=True),
            st.floats(allow_nan=True, allow_infinity=True),
        ),
        min_size=0,
        max_size=60,
    )
)
def test_stats_ffi_hypothesis_fail_closed_or_exact(pairs: list[tuple[float, float]]) -> None:
    x = np.array([p[0] for p in pairs], dtype=np.float64)
    y = np.array([p[1] for p in pairs], dtype=np.float64)

    ranks = rust_bridge.average_ranks_f64(x)
    tau = rust_bridge.kendall_tau_f64(x, y)

    if len(x) == 0 or not np.all(np.isfinite(x)):
        assert ranks is None
    elif rust_bridge.is_rust_accelerator_available():
        assert ranks is not None
        pd_ranks = pd.Series(x).rank(method="average").to_numpy(dtype=np.float64)
        np.testing.assert_allclose(ranks, pd_ranks, rtol=1e-12, atol=1e-12)

    if len(x) == 0 or not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        assert tau is None
    elif len(x) == 1:
        if rust_bridge.is_rust_accelerator_available():
            assert tau == 0.0
    elif rust_bridge.is_rust_accelerator_available():
        assert tau is not None
        assert tau == pytest.approx(copula_tail_risk._kendall_tau_numpy(x, y), rel=1e-12, abs=1e-12)
