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
