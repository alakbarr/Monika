# ==============================================================================
# File: core/native/_quant_ffi.py
# Description: FFI bindings for pure-Rust GARCH(1,1), EVT-GPD, ADF, Ljung-Box,
#              Durbin-Watson, Max-Sharpe Mean-Variance, and HRP kernels.
# ==============================================================================

from __future__ import annotations

import ctypes
import math
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn


class CGarch11Result(ctypes.Structure):
    """C-ABI struct matching `statistics::garch::CGarch11Result`."""

    _fields_ = [
        ("mu", ctypes.c_double),
        ("omega", ctypes.c_double),
        ("alpha", ctypes.c_double),
        ("beta", ctypes.c_double),
        ("nu", ctypes.c_double),
        ("current_vol", ctypes.c_double),
        ("forecast_vol_1step", ctypes.c_double),
        ("vol_q25", ctypes.c_double),
        ("vol_q75", ctypes.c_double),
        ("vol_q90", ctypes.c_double),
        ("log_likelihood", ctypes.c_double),
        ("aic", ctypes.c_double),
        ("bic", ctypes.c_double),
        ("converged", ctypes.c_int32),
    ]


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 1 quantitative statistics and portfolio kernels."""
    c_vp = ctypes.c_void_p
    c_sz = ctypes.c_size_t
    c_f64 = ctypes.c_double
    c_i32 = ctypes.c_int32
    c_u32 = ctypes.c_uint32

    if hasattr(lib, "monika_garch11_fit_f64"):
        bind_fast_fn(lib, "monika_garch11_fit_f64", c_i32, (c_vp, c_sz, c_u32, c_vp))
    if hasattr(lib, "monika_gpd_fit_mle_f64"):
        bind_fast_fn(lib, "monika_gpd_fit_mle_f64", c_i32, (c_vp, c_sz, c_vp, c_vp, c_vp))
    if hasattr(lib, "monika_adf_test_f64"):
        bind_fast_fn(lib, "monika_adf_test_f64", c_i32, (c_vp, c_sz, c_i32, c_u32, c_vp, c_vp, c_vp))
    if hasattr(lib, "monika_ljung_box_f64"):
        bind_fast_fn(lib, "monika_ljung_box_f64", c_i32, (c_vp, c_sz, c_vp, c_sz, c_vp, c_vp, c_sz))
    if hasattr(lib, "monika_durbin_watson_f64"):
        bind_fast_fn(lib, "monika_durbin_watson_f64", c_i32, (c_vp, c_sz, c_vp))
    if hasattr(lib, "monika_solve_max_sharpe_f64"):
        bind_fast_fn(
            lib,
            "monika_solve_max_sharpe_f64",
            c_i32,
            (c_vp, c_vp, c_sz, c_f64, c_f64, c_sz, c_vp, c_sz, c_vp),
        )
    if hasattr(lib, "monika_solve_hrp_f64"):
        bind_fast_fn(lib, "monika_solve_hrp_f64", c_i32, (c_vp, c_sz, c_vp, c_sz))


def garch11_fit_f64(returns: Any, *, dist: str = "normal") -> Optional[dict[str, float | bool]]:
    """Fit GARCH(1,1) with analytical-gradient BFGS in pure Rust (zero `arch` RSS)."""
    dist_low = dist.strip().lower()
    if dist_low in ("normal", "gaussian"):
        dist_code = 0
    elif dist_low in ("t", "studentst"):
        dist_code = 1
    else:
        return None
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_garch11_fit_f64"):
        return None
    packed = as_contiguous_f64(returns, ndim=1)
    if packed is None:
        return None
    arr, ptr = packed
    if arr.size < 25:
        return None
    fn = bind_fast_fn(
        lib,
        "monika_garch11_fit_f64",
        ctypes.c_int32,
        (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_void_p),
    )
    out = CGarch11Result()
    rc = int(fn(ptr, arr.size, dist_code, ctypes.addressof(out)))
    if rc != 0 or out.converged == 0:
        return None
    return {
        "mu": float(out.mu),
        "omega": float(out.omega),
        "alpha": float(out.alpha),
        "beta": float(out.beta),
        "nu": float(out.nu),
        "current_vol": float(out.current_vol),
        "forecast_vol_1step": float(out.forecast_vol_1step),
        "vol_q25": float(out.vol_q25),
        "vol_q75": float(out.vol_q75),
        "vol_q90": float(out.vol_q90),
        "log_likelihood": float(out.log_likelihood),
        "aic": float(out.aic),
        "bic": float(out.bic),
        "converged": True,
    }


def gpd_fit_mle_f64(exceedances: Any) -> Optional[tuple[float, float]]:
    """Fit Generalized Pareto Distribution MLE via scale-normalized Grimshaw (1993) in pure Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_gpd_fit_mle_f64"):
        return None
    packed = as_contiguous_f64(exceedances, ndim=1)
    if packed is None:
        return None
    arr, ptr = packed
    if arr.size < 8:
        return None
    fn = bind_fast_fn(
        lib,
        "monika_gpd_fit_mle_f64",
        ctypes.c_int32,
        (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
    )
    out_xi = ctypes.c_double(0.0)
    out_sigma = ctypes.c_double(0.0)
    out_conv = ctypes.c_int32(0)
    rc = int(fn(ptr, arr.size, ctypes.addressof(out_xi), ctypes.addressof(out_sigma), ctypes.addressof(out_conv)))
    if rc != 0 or out_conv.value == 0:
        return None
    xi = float(out_xi.value)
    sigma = float(out_sigma.value)
    if not (math.isfinite(xi) and -0.8 <= xi <= 1.5 and math.isfinite(sigma) and sigma > 1e-8):
        return None
    return xi, sigma


def adf_test_f64(
    series: Any,
    *,
    max_lag: int = -1,
    autolag: str = "AIC",
) -> Optional[tuple[float, float, int]]:
    """Run Augmented Dickey-Fuller test (constant regression) matching `statsmodels.adfuller`."""
    mode_map = {"fixed": 0, "none": 0, "aic": 1, "bic": 2}
    mode = mode_map.get(autolag.strip().lower())
    if mode is None:
        return None
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_adf_test_f64"):
        return None
    packed = as_contiguous_f64(series, ndim=1)
    if packed is None:
        return None
    arr, ptr = packed
    if arr.size < 5:
        return None
    fn = bind_fast_fn(
        lib,
        "monika_adf_test_f64",
        ctypes.c_int32,
        (
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_int32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ),
    )
    out_stat = ctypes.c_double(0.0)
    out_p = ctypes.c_double(0.0)
    out_lag = ctypes.c_int32(0)
    rc = int(
        fn(
            ptr,
            arr.size,
            int(max_lag),
            mode,
            ctypes.addressof(out_stat),
            ctypes.addressof(out_p),
            ctypes.addressof(out_lag),
        )
    )
    if rc != 0:
        return None
    return float(out_stat.value), float(out_p.value), int(out_lag.value)


def ljung_box_f64(residuals: Any, lags: Sequence[int]) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """Compute Ljung-Box Q statistics and chi-squared p-values in pure Rust."""
    lag_list = [int(x) for x in lags]
    if not lag_list:
        return None
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ljung_box_f64"):
        return None
    packed = as_contiguous_f64(residuals, ndim=1)
    if packed is None:
        return None
    arr, ptr = packed
    if arr.size < 3:
        return None
    lag_arr = np.ascontiguousarray(lag_list, dtype=np.uintp)
    out_q = np.empty(len(lag_list), dtype=np.float64)
    out_p = np.empty(len(lag_list), dtype=np.float64)
    fn = bind_fast_fn(
        lib,
        "monika_ljung_box_f64",
        ctypes.c_int32,
        (
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ),
    )
    rc = int(
        fn(
            ptr,
            arr.size,
            int(lag_arr.ctypes.data),
            lag_arr.size,
            int(out_q.ctypes.data),
            int(out_p.ctypes.data),
            out_q.size,
        )
    )
    if rc != 0:
        return None
    return out_q, out_p


def durbin_watson_f64(residuals: Any) -> Optional[float]:
    """Compute Durbin-Watson autocorrelation statistic in pure Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_durbin_watson_f64"):
        return None
    packed = as_contiguous_f64(residuals, ndim=1)
    if packed is None:
        return None
    arr, ptr = packed
    if arr.size < 2:
        return None
    fn = bind_fast_fn(
        lib,
        "monika_durbin_watson_f64",
        ctypes.c_int32,
        (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p),
    )
    out_dw = ctypes.c_double(0.0)
    rc = int(fn(ptr, arr.size, ctypes.addressof(out_dw)))
    if rc != 0 or not math.isfinite(out_dw.value):
        return None
    return float(out_dw.value)


def solve_max_sharpe_f64(
    cov_matrix: Any,
    expected_returns: Any,
    *,
    risk_free_rate: float = 0.0,
    max_weight: float = 0.40,
    max_iter: int = 250,
) -> Optional[tuple[np.ndarray, bool]]:
    """Solve bounded-simplex max-Sharpe portfolio using pure-Rust Barzilai-Borwein PGD."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_solve_max_sharpe_f64"):
        return None
    cov_packed = as_contiguous_f64(cov_matrix, ndim=2)
    mu_packed = as_contiguous_f64(expected_returns, ndim=1)
    if cov_packed is None or mu_packed is None:
        return None
    cov, cov_ptr = cov_packed
    mu, mu_ptr = mu_packed
    n = int(mu.size)
    if n == 0 or cov.shape != (n, n):
        return None
    out_w = np.empty(n, dtype=np.float64)
    out_conv = ctypes.c_int32(0)
    fn = bind_fast_fn(
        lib,
        "monika_solve_max_sharpe_f64",
        ctypes.c_int32,
        (
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
        ),
    )
    rc = int(
        fn(
            cov_ptr,
            mu_ptr,
            n,
            float(risk_free_rate),
            float(max_weight),
            int(max_iter),
            int(out_w.ctypes.data),
            n,
            ctypes.addressof(out_conv),
        )
    )
    if rc != 0:
        return None
    return out_w, bool(out_conv.value != 0)


def solve_hrp_f64(cov_matrix: Any) -> Optional[np.ndarray]:
    """Compute Hierarchical Risk Parity weights using pure-Rust WPGMA + bisection."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_solve_hrp_f64"):
        return None
    cov_packed = as_contiguous_f64(cov_matrix, ndim=2)
    if cov_packed is None:
        return None
    cov, cov_ptr = cov_packed
    if cov.shape[0] == 0 or cov.shape[0] != cov.shape[1]:
        return None
    n = int(cov.shape[0])
    out_w = np.empty(n, dtype=np.float64)
    fn = bind_fast_fn(
        lib,
        "monika_solve_hrp_f64",
        ctypes.c_int32,
        (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t),
    )
    rc = int(fn(cov_ptr, n, int(out_w.ctypes.data), n))
    if rc != 0:
        return None
    return out_w


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "CGarch11Result",
    "adf_test_f64",
    "durbin_watson_f64",
    "garch11_fit_f64",
    "gpd_fit_mle_f64",
    "ljung_box_f64",
    "register_signatures",
    "solve_hrp_f64",
    "solve_max_sharpe_f64",
]
