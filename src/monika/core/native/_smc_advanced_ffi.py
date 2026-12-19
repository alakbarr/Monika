# ==============================================================================
# File: core/native/_smc_advanced_ffi.py
# Description: FFI bindings for pure-Rust SMC equal-levels clustering, breaker
#              blocks, and O((N+M) log N) multi-mode active-mask rasterizer.
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Any, Optional

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn

_EQ_ARGTYPES = (
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
)

_RAST_ARGTYPES = (
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_size_t,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
)

_BRK_ARGTYPES = (
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
)


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 2C advanced SMC kernels."""
    if hasattr(lib, "monika_detect_equal_levels_f64"):
        bind_fast_fn(lib, "monika_detect_equal_levels_f64", ctypes.c_int32, _EQ_ARGTYPES)
    if hasattr(lib, "monika_detect_breaker_blocks_f64"):
        bind_fast_fn(lib, "monika_detect_breaker_blocks_f64", ctypes.c_int32, _BRK_ARGTYPES)
    if hasattr(lib, "monika_smc_rasterize_active_masks_i64"):
        bind_fast_fn(lib, "monika_smc_rasterize_active_masks_i64", ctypes.c_int32, _RAST_ARGTYPES)


def detect_equal_levels_f64(
    prices: Any,
    tolerances: Any,
    *,
    min_touches: int = 2,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Cluster equal-high/equal-low pools in Rust; returns (group_ids, avg_prices, last_tols, counts)."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_detect_equal_levels_f64"):
        return None
    p_pr = as_contiguous_f64(prices, ndim=1)
    p_tl = as_contiguous_f64(tolerances, ndim=1)
    if p_pr is None or p_tl is None or min_touches < 2:
        return None
    pr_arr, pr_ptr = p_pr
    tl_arr, tl_ptr = p_tl
    n = int(pr_arr.size)
    if tl_arr.size != n:
        return None
    out_gids = np.full(n, -1, dtype=np.int32)
    cap = max(n // int(min_touches), 1)
    out_avg = np.empty(cap, dtype=np.float64)
    out_tol = np.empty(cap, dtype=np.float64)
    out_cnt = np.empty(cap, dtype=np.uint32)
    out_ng = ctypes.c_size_t(0)
    fn = bind_fast_fn(lib, "monika_detect_equal_levels_f64", ctypes.c_int32, _EQ_ARGTYPES)
    rc = int(
        fn(
            pr_ptr,
            tl_ptr,
            n,
            int(min_touches),
            int(out_gids.ctypes.data) if n else 0,
            int(out_avg.ctypes.data),
            int(out_tol.ctypes.data),
            int(out_cnt.ctypes.data),
            cap,
            ctypes.addressof(out_ng),
        )
    )
    if rc == -2:
        cap = int(out_ng.value)
        out_avg = np.empty(cap, dtype=np.float64)
        out_tol = np.empty(cap, dtype=np.float64)
        out_cnt = np.empty(cap, dtype=np.uint32)
        rc = int(
            fn(
                pr_ptr,
                tl_ptr,
                n,
                int(min_touches),
                int(out_gids.ctypes.data) if n else 0,
                int(out_avg.ctypes.data),
                int(out_tol.ctypes.data),
                int(out_cnt.ctypes.data),
                cap,
                ctypes.addressof(out_ng),
            )
        )
    if rc != 0:
        return None
    ng = int(out_ng.value)
    return out_gids, out_avg[:ng], out_tol[:ng], out_cnt[:ng]


def detect_breaker_blocks_f64(
    highs: Any,
    lows: Any,
    closes: Any,
    bar_ts_ns: np.ndarray,
    ob_start_pos: np.ndarray,
    ob_dirs: np.ndarray,
    ob_highs: Any,
    ob_lows: Any,
    *,
    low_swing_ts_ns: Optional[np.ndarray] = None,
    low_swing_prices: Optional[np.ndarray] = None,
    high_swing_ts_ns: Optional[np.ndarray] = None,
    high_swing_prices: Optional[np.ndarray] = None,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """Detect broken order blocks distinguishing BREAKER_BLOCK (swept=1) vs MITIGATION_BLOCK (swept=0)."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_detect_breaker_blocks_f64"):
        return None
    ph_p = as_contiguous_f64(highs, ndim=1)
    pl_p = as_contiguous_f64(lows, ndim=1)
    pc_p = as_contiguous_f64(closes, ndim=1)
    p_oh = as_contiguous_f64(ob_highs, ndim=1)
    p_ol = as_contiguous_f64(ob_lows, ndim=1)
    if ph_p is None or pl_p is None or pc_p is None or p_oh is None or p_ol is None:
        return None
    h_arr, h_ptr = ph_p
    l_arr, l_ptr = pl_p
    c_arr, c_ptr = pc_p
    oh_arr, oh_ptr = p_oh
    ol_arr, ol_ptr = p_ol
    n_bars = int(c_arr.size)
    n_obs = int(oh_arr.size)
    bt_arr = np.ascontiguousarray(bar_ts_ns, dtype=np.int64)
    sp_arr = np.ascontiguousarray(ob_start_pos, dtype=np.uintp)
    dr_arr = np.ascontiguousarray(ob_dirs, dtype=np.uint8)
    if not (h_arr.size == l_arr.size == bt_arr.size == n_bars and ol_arr.size == sp_arr.size == dr_arr.size == n_obs):
        return None

    ls_ts = np.ascontiguousarray(
        [] if low_swing_ts_ns is None else low_swing_ts_ns,
        dtype=np.int64,
    )
    ls_pr = np.ascontiguousarray(
        [] if low_swing_prices is None else low_swing_prices,
        dtype=np.float64,
    )
    hs_ts = np.ascontiguousarray(
        [] if high_swing_ts_ns is None else high_swing_ts_ns,
        dtype=np.int64,
    )
    hs_pr = np.ascontiguousarray(
        [] if high_swing_prices is None else high_swing_prices,
        dtype=np.float64,
    )
    if ls_ts.size != ls_pr.size or hs_ts.size != hs_pr.size:
        return None

    cap = max(n_obs, 1)
    o_idx = np.empty(cap, dtype=np.uintp)
    o_brk = np.empty(cap, dtype=np.uintp)
    o_dir = np.empty(cap, dtype=np.uint8)
    o_ret = np.empty(cap, dtype=np.uint8)
    o_swp = np.empty(cap, dtype=np.uint8)
    out_cnt = ctypes.c_size_t(0)
    fn = bind_fast_fn(lib, "monika_detect_breaker_blocks_f64", ctypes.c_int32, _BRK_ARGTYPES)
    rc = int(
        fn(
            h_ptr,
            l_ptr,
            c_ptr,
            int(bt_arr.ctypes.data) if n_bars else 0,
            n_bars,
            int(ls_ts.ctypes.data) if ls_ts.size else 0,
            int(ls_pr.ctypes.data) if ls_pr.size else 0,
            int(ls_ts.size),
            int(hs_ts.ctypes.data) if hs_ts.size else 0,
            int(hs_pr.ctypes.data) if hs_pr.size else 0,
            int(hs_ts.size),
            int(sp_arr.ctypes.data) if n_obs else 0,
            int(dr_arr.ctypes.data) if n_obs else 0,
            oh_ptr,
            ol_ptr,
            n_obs,
            int(o_idx.ctypes.data),
            int(o_brk.ctypes.data),
            int(o_dir.ctypes.data),
            int(o_ret.ctypes.data),
            int(o_swp.ctypes.data),
            cap,
            ctypes.addressof(out_cnt),
        )
    )
    if rc != 0:
        return None
    cnt = int(out_cnt.value)
    return o_idx[:cnt], o_brk[:cnt], o_dir[:cnt], o_ret[:cnt], o_swp[:cnt]


def smc_rasterize_active_masks_i64(
    bar_ts_ns: np.ndarray,
    start_ts_ns: np.ndarray,
    dirs: np.ndarray,
    *,
    end_ts_ns: Optional[np.ndarray] = None,
    start_bar_lag: int = 0,
    fixed_pulse_bars: int = 0,
) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """Rasterize SMC active zones/pulses into (bull_mask, bear_mask) float64 arrays in O((N+M) log N)."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_smc_rasterize_active_masks_i64"):
        return None
    bt_arr = np.ascontiguousarray(bar_ts_ns, dtype=np.int64)
    st_arr = np.ascontiguousarray(start_ts_ns, dtype=np.int64)
    dr_arr = np.ascontiguousarray(dirs, dtype=np.uint8)
    n_bars = int(bt_arr.size)
    n_zones = int(st_arr.size)
    if dr_arr.size != n_zones:
        return None
    en_ptr = 0
    if fixed_pulse_bars == 0:
        if end_ts_ns is None:
            return None
        en_arr = np.ascontiguousarray(end_ts_ns, dtype=np.int64)
        if en_arr.size != n_zones:
            return None
        en_ptr = int(en_arr.ctypes.data) if n_zones else 0
    out_bull = np.zeros(n_bars, dtype=np.float64)
    out_bear = np.zeros(n_bars, dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_smc_rasterize_active_masks_i64", ctypes.c_int32, _RAST_ARGTYPES)
    rc = int(
        fn(
            int(bt_arr.ctypes.data) if n_bars else 0,
            n_bars,
            int(st_arr.ctypes.data) if n_zones else 0,
            en_ptr,
            int(dr_arr.ctypes.data) if n_zones else 0,
            n_zones,
            int(start_bar_lag),
            int(fixed_pulse_bars),
            int(out_bull.ctypes.data) if n_bars else 0,
            int(out_bear.ctypes.data) if n_bars else 0,
            n_bars,
        )
    )
    if rc != 0:
        return None
    return out_bull, out_bear


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "detect_breaker_blocks_f64",
    "detect_equal_levels_f64",
    "register_signatures",
    "smc_rasterize_active_masks_i64",
]
