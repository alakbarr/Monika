# ==============================================================================
# File: core/native/_calib_corr_ffi.py
# Description: FFI bindings for Wave 4 weekly bootstrap/MC, Platt/PAV calibration,
#              Pearson/EWMA correlation, and k-way multi-asset alignment.
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn

_VP = ctypes.c_void_p
_SZ = ctypes.c_size_t
_I32 = ctypes.c_int32
_U64 = ctypes.c_uint64
_F64 = ctypes.c_double


class CWeeklyRobustnessOut(ctypes.Structure):
    """C-ABI struct matching `simulation::weekly_bootstrap::CWeeklyRobustnessOut`."""

    _fields_ = [
        ("pf_lcb_95", _F64),
        ("mc_var95_dd", _F64),
        ("mc_var99_dd", _F64),
        ("risk_of_ruin_prob", _F64),
    ]


_WEEKLY_ARGS = (_VP, _SZ, _VP, _SZ, _SZ, _SZ, _F64, _U64, _VP)
_PLATT_ARGS = (_VP, _VP, _SZ, _SZ, _VP, _VP)
_PAV_ARGS = (_VP, _VP, _SZ, _VP, _VP, _VP, _SZ, _VP)
_PEARSON_ARGS = (_VP, _VP, _SZ, _VP)
_EWMA_PAIR_ARGS = (_VP, _VP, _SZ, _SZ, _SZ, _VP)
_EWMA_MAT_ARGS = (_VP, _SZ, _SZ, _SZ, _SZ, _VP, _SZ)
_ALIGN_MULTI_ARGS = (_VP, _VP, _SZ, _VP, _SZ, _VP, _VP, _SZ)


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 4 bootstrap, calibration, correlation, and align kernels."""
    if hasattr(lib, "monika_weekly_bootstrap_and_mc_f64"):
        bind_fast_fn(lib, "monika_weekly_bootstrap_and_mc_f64", _I32, _WEEKLY_ARGS)
    if hasattr(lib, "monika_fit_platt_scaling_f64"):
        bind_fast_fn(lib, "monika_fit_platt_scaling_f64", _I32, _PLATT_ARGS)
    if hasattr(lib, "monika_fit_isotonic_pav_f64"):
        bind_fast_fn(lib, "monika_fit_isotonic_pav_f64", _I32, _PAV_ARGS)
    if hasattr(lib, "monika_pearson_pair_f64"):
        bind_fast_fn(lib, "monika_pearson_pair_f64", _I32, _PEARSON_ARGS)
    if hasattr(lib, "monika_ewma_corr_pair_f64"):
        bind_fast_fn(lib, "monika_ewma_corr_pair_f64", _I32, _EWMA_PAIR_ARGS)
    if hasattr(lib, "monika_ewma_corr_matrix_f64"):
        bind_fast_fn(lib, "monika_ewma_corr_matrix_f64", _I32, _EWMA_MAT_ARGS)
    if hasattr(lib, "monika_align_multi_asset_i64"):
        bind_fast_fn(lib, "monika_align_multi_asset_i64", _I32, _ALIGN_MULTI_ARGS)


def weekly_bootstrap_and_mc_f64(
    weekly_rets: Any,
    trade_rets: Any,
    *,
    bootstrap_iters: int = 1000,
    mc_iters: int = 1000,
    ruin_dd_pct: float = 20.0,
    seed: int = 42,
) -> Optional[dict[str, float]]:
    """Run weekly block bootstrap PF LCB and permutation MC drawdown stats in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_weekly_bootstrap_and_mc_f64"):
        return None
    pw = as_contiguous_f64(weekly_rets, ndim=1)
    pt = as_contiguous_f64(trade_rets, ndim=1)
    if pw is None or pt is None:
        return None
    wa, wp = pw
    ta, tp = pt
    if wa.size == 0 or ta.size == 0:
        return None
    out = CWeeklyRobustnessOut()
    fn = bind_fast_fn(lib, "monika_weekly_bootstrap_and_mc_f64", _I32, _WEEKLY_ARGS)
    rc = int(
        fn(
            wp,
            int(wa.size),
            tp,
            int(ta.size),
            int(bootstrap_iters),
            int(mc_iters),
            float(ruin_dd_pct),
            int(seed),
            ctypes.addressof(out),
        )
    )
    if rc != 0:
        return None
    return {
        "pf_lcb_95": float(out.pf_lcb_95),
        "mc_var95_dd": float(out.mc_var95_dd),
        "mc_var99_dd": float(out.mc_var99_dd),
        "risk_of_ruin_prob": float(out.risk_of_ruin_prob),
    }


def fit_platt_scaling_f64(
    probs: Any,
    outcomes: Any,
    *,
    max_iter: int = 100,
) -> Optional[tuple[float, float]]:
    """Fit damped Newton-Raphson logit-space Platt scaling parameters (a, b) in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_fit_platt_scaling_f64"):
        return None
    pp = as_contiguous_f64(probs, ndim=1)
    if pp is None:
        return None
    pa, p_ptr = pp
    oa = np.ascontiguousarray(outcomes, dtype=np.uint8)
    n = int(pa.size)
    if oa.size != n:
        return None
    out_a = _F64(0.0)
    out_b = _F64(0.0)
    fn = bind_fast_fn(lib, "monika_fit_platt_scaling_f64", _I32, _PLATT_ARGS)
    rc = int(
        fn(p_ptr, int(oa.ctypes.data) if n else 0, n, int(max_iter), ctypes.addressof(out_a), ctypes.addressof(out_b))
    )
    if rc != 0:
        return None
    return float(out_a.value), float(out_b.value)


def fit_isotonic_pav_f64(probs: Any, outcomes: Any) -> Optional[list[dict[str, float]]]:
    """Fit O(N) stack-based Pool-Adjacent-Violators isotonic regression bins in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_fit_isotonic_pav_f64"):
        return None
    pp = as_contiguous_f64(probs, ndim=1)
    if pp is None:
        return None
    pa, p_ptr = pp
    oa = np.ascontiguousarray(outcomes, dtype=np.uint8)
    n = int(pa.size)
    if oa.size != n:
        return None
    if n == 0:
        return []
    o_min = np.empty(n, dtype=np.float64)
    o_max = np.empty(n, dtype=np.float64)
    o_pr = np.empty(n, dtype=np.float64)
    out_nb = _SZ(0)
    fn = bind_fast_fn(lib, "monika_fit_isotonic_pav_f64", _I32, _PAV_ARGS)
    rc = int(
        fn(
            p_ptr,
            int(oa.ctypes.data),
            n,
            int(o_min.ctypes.data),
            int(o_max.ctypes.data),
            int(o_pr.ctypes.data),
            n,
            ctypes.addressof(out_nb),
        )
    )
    if rc != 0:
        return None
    nb = int(out_nb.value)
    return [{"min_x": float(o_min[i]), "max_x": float(o_max[i]), "calibrated_prob": float(o_pr[i])} for i in range(nb)]


def pearson_pair_f64(a: Any, b: Any) -> Optional[float]:
    """Compute rounded Pearson correlation between two equal-length 1D series in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_pearson_pair_f64"):
        return None
    pa = as_contiguous_f64(a, ndim=1)
    pb = as_contiguous_f64(b, ndim=1)
    if pa is None or pb is None or pa[0].size != pb[0].size:
        return None
    out_c = _F64(0.0)
    fn = bind_fast_fn(lib, "monika_pearson_pair_f64", _I32, _PEARSON_ARGS)
    rc = int(fn(pa[1], pb[1], int(pa[0].size), ctypes.addressof(out_c)))
    return float(out_c.value) if rc == 0 else None


def ewma_corr_pair_f64(a: Any, b: Any, span: int, min_periods: int = 2) -> Optional[float]:
    """Exact pandas `adjust=True, ignore_na=False` pairwise EWMA correlation in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ewma_corr_pair_f64") or span <= 0:
        return None
    pa = as_contiguous_f64(a, ndim=1)
    pb = as_contiguous_f64(b, ndim=1)
    if pa is None or pb is None or pa[0].size != pb[0].size:
        return None
    out_c = _F64(0.0)
    fn = bind_fast_fn(lib, "monika_ewma_corr_pair_f64", _I32, _EWMA_PAIR_ARGS)
    rc = int(fn(pa[1], pb[1], int(pa[0].size), int(span), int(min_periods), ctypes.addressof(out_c)))
    return float(out_c.value) if rc == 0 else None


def ewma_corr_matrix_f64(returns_mat: Any, span: int, min_periods: int = 2) -> Optional[np.ndarray]:
    """Symmetric pairwise EWMA correlation matrix `(n_cols, n_cols)` in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ewma_corr_matrix_f64") or span <= 0:
        return None
    pm = as_contiguous_f64(returns_mat, ndim=2)
    if pm is None:
        return None
    mat, mat_ptr = pm
    n_rows, n_cols = int(mat.shape[0]), int(mat.shape[1])
    out_total = n_cols * n_cols
    out = np.empty((n_cols, n_cols), dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_ewma_corr_matrix_f64", _I32, _EWMA_MAT_ARGS)
    rc = int(
        fn(mat_ptr, n_rows, n_cols, int(span), int(min_periods), int(out.ctypes.data) if out_total else 0, out_total)
    )
    return out if rc == 0 else None


def align_multi_asset_i64(ts_list: Sequence[np.ndarray]) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """K-way merge sorted unique int64 timestamps into `(union_grid, idx_map)` with 1D flat reshape."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_align_multi_asset_i64") or not ts_list:
        return None
    arrays = [np.ascontiguousarray(ts, dtype=np.int64) for ts in ts_list]
    n_syms = len(arrays)
    offsets = np.zeros(n_syms + 1, dtype=np.uintp)
    for i, a in enumerate(arrays):
        offsets[i + 1] = offsets[i] + int(a.size)
    total_ts = int(offsets[n_syms])
    if total_ts == 0:
        return np.empty(0, dtype=np.int64), np.empty((n_syms, 0), dtype=np.int64)
    ts_concat = np.concatenate(arrays)
    out_grid = np.empty(total_ts, dtype=np.int64)
    # 1D flat allocation reshaped AFTER slicing exact n_syms * g_len prevents stride corruption!
    out_map_flat = np.empty(n_syms * total_ts, dtype=np.int64)
    out_gl = _SZ(0)
    fn = bind_fast_fn(lib, "monika_align_multi_asset_i64", _I32, _ALIGN_MULTI_ARGS)
    rc = int(
        fn(
            int(ts_concat.ctypes.data),
            int(offsets.ctypes.data),
            n_syms,
            int(out_grid.ctypes.data),
            total_ts,
            ctypes.addressof(out_gl),
            int(out_map_flat.ctypes.data),
            n_syms * total_ts,
        )
    )
    if rc != 0:
        return None
    g_len = int(out_gl.value)
    return out_grid[:g_len], out_map_flat[: n_syms * g_len].reshape(n_syms, g_len)


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "CWeeklyRobustnessOut",
    "align_multi_asset_i64",
    "ewma_corr_matrix_f64",
    "ewma_corr_pair_f64",
    "fit_isotonic_pav_f64",
    "fit_platt_scaling_f64",
    "pearson_pair_f64",
    "register_signatures",
    "weekly_bootstrap_and_mc_f64",
]
