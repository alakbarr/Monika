# ==============================================================================
# File: core/native/_bundle_ffi.py
# Description: FFI bindings for fused canonical technical indicator bundle
#              (including local-TZ DST-safe VWAP via day_codes_ptr).
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn

BUNDLE_FLAG_OBV = 1 << 0
BUNDLE_FLAG_YZ_AC1 = 1 << 1
BUNDLE_FLAG_EXTENDED = 1 << 2


class CCanonicalIndicatorConfig(ctypes.Structure):
    """C-ABI struct matching `indicators::bundle::CCanonicalIndicatorConfig`."""

    _fields_ = [
        ("rsi_period", ctypes.c_size_t),
        ("macd_fast", ctypes.c_size_t),
        ("macd_slow", ctypes.c_size_t),
        ("macd_signal", ctypes.c_size_t),
        ("bb_period", ctypes.c_size_t),
        ("bb_std", ctypes.c_double),
        ("stoch_k", ctypes.c_size_t),
        ("stoch_d", ctypes.c_size_t),
        ("atr_period", ctypes.c_size_t),
        ("adx_period", ctypes.c_size_t),
        ("yz_window", ctypes.c_size_t),
        ("ac1_window", ctypes.c_size_t),
        ("supertrend_period", ctypes.c_size_t),
        ("supertrend_mult", ctypes.c_double),
        ("donchian_window", ctypes.c_size_t),
        ("keltner_window", ctypes.c_size_t),
        ("keltner_atr", ctypes.c_size_t),
        ("keltner_mult", ctypes.c_double),
        ("ichi_tenkan", ctypes.c_size_t),
        ("ichi_kijun", ctypes.c_size_t),
        ("flags", ctypes.c_uint32),
    ]


_BUNDLE_ARGTYPES = (
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
)


def register_signatures(lib: Any) -> None:
    """Register ctypes signature for canonical indicator bundle kernel."""
    if hasattr(lib, "monika_compute_canonical_bundle_f64"):
        bind_fast_fn(lib, "monika_compute_canonical_bundle_f64", ctypes.c_int32, _BUNDLE_ARGTYPES)


def compute_canonical_bundle_f64(
    opens: Any,
    highs: Any,
    lows: Any,
    closes: Any,
    volumes: Any,
    *,
    day_codes: Optional[np.ndarray] = None,
    sma_periods: Sequence[int] = (20, 50, 200),
    ema_periods: Sequence[int] = (9, 21, 50, 200),
    n_tail: Optional[int] = None,
    flags: int = BUNDLE_FLAG_OBV | BUNDLE_FLAG_YZ_AC1 | BUNDLE_FLAG_EXTENDED,
    rsi_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
    bb_period: int = 20,
    bb_std: float = 2.0,
    stoch_k: int = 14,
    stoch_d: int = 3,
    atr_period: int = 14,
    adx_period: int = 14,
    yz_window: int = 20,
    ac1_window: int = 20,
    supertrend_period: int = 10,
    supertrend_mult: float = 3.0,
    donchian_window: int = 20,
    keltner_window: int = 20,
    keltner_atr: int = 10,
    keltner_mult: float = 2.0,
    ichi_tenkan: int = 9,
    ichi_kijun: int = 26,
) -> Optional[dict[str, np.ndarray]]:
    """Compute canonical OHLCV indicators in a single zero-copy Rust call."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_compute_canonical_bundle_f64"):
        return None
    p_o = as_contiguous_f64(opens, ndim=1)
    p_h = as_contiguous_f64(highs, ndim=1)
    p_l = as_contiguous_f64(lows, ndim=1)
    p_c = as_contiguous_f64(closes, ndim=1)
    p_v = as_contiguous_f64(volumes, ndim=1)
    if p_o is None or p_h is None or p_l is None or p_c is None or p_v is None:
        return None
    ao, po = p_o
    ah, ph = p_h
    al, pl = p_l
    ac, pc = p_c
    av, pv = p_v
    n = int(ac.size)
    if n == 0 or not (ao.size == ah.size == al.size == av.size == n):
        return None
    tail = n if n_tail is None else min(max(int(n_tail), 0), n)
    if tail == 0:
        return None

    day_arr: Optional[np.ndarray] = None
    day_ptr = 0
    if day_codes is not None:
        day_arr = np.ascontiguousarray(day_codes, dtype=np.int64)
        if day_arr.ndim != 1 or day_arr.size != n:
            return None
        day_ptr = int(day_arr.ctypes.data)

    sma_arr = np.ascontiguousarray([int(p) for p in sma_periods], dtype=np.uintp)
    ema_arr = np.ascontiguousarray([int(p) for p in ema_periods], dtype=np.uintp)
    n_sma = int(sma_arr.size)
    n_ema = int(ema_arr.size)

    rows = n_sma + n_ema + 15
    if flags & BUNDLE_FLAG_OBV:
        rows += 1
    if flags & BUNDLE_FLAG_YZ_AC1:
        rows += 2
    if flags & BUNDLE_FLAG_EXTENDED:
        rows += 9

    cfg = CCanonicalIndicatorConfig(
        rsi_period=int(rsi_period),
        macd_fast=int(macd_fast),
        macd_slow=int(macd_slow),
        macd_signal=int(macd_signal),
        bb_period=int(bb_period),
        bb_std=float(bb_std),
        stoch_k=int(stoch_k),
        stoch_d=int(stoch_d),
        atr_period=int(atr_period),
        adx_period=int(adx_period),
        yz_window=int(yz_window),
        ac1_window=int(ac1_window),
        supertrend_period=int(supertrend_period),
        supertrend_mult=float(supertrend_mult),
        donchian_window=int(donchian_window),
        keltner_window=int(keltner_window),
        keltner_atr=int(keltner_atr),
        keltner_mult=float(keltner_mult),
        ichi_tenkan=int(ichi_tenkan),
        ichi_kijun=int(ichi_kijun),
        flags=int(flags),
    )
    out = np.empty((rows, tail), dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_compute_canonical_bundle_f64", ctypes.c_int32, _BUNDLE_ARGTYPES)
    rc = int(
        fn(
            po,
            ph,
            pl,
            pc,
            pv,
            day_ptr,
            n,
            int(sma_arr.ctypes.data) if n_sma else 0,
            n_sma,
            int(ema_arr.ctypes.data) if n_ema else 0,
            n_ema,
            ctypes.addressof(cfg),
            tail,
            int(out.ctypes.data),
            rows * tail,
        )
    )
    if rc != 0:
        return None

    res: dict[str, np.ndarray] = {}
    idx = 0
    for p in sma_periods:
        res[f"sma_{int(p)}"] = out[idx]
        idx += 1
    for p in ema_periods:
        res[f"ema_{int(p)}"] = out[idx]
        idx += 1
    core_keys = (
        "rsi",
        "macd",
        "macd_signal",
        "macd_hist",
        "bb_upper",
        "bb_middle",
        "bb_lower",
        "bb_pct_b",
        "bb_width",
        "stoch_k",
        "stoch_d",
        "atr",
        "adx",
        "plus_di",
        "minus_di",
    )
    for key in core_keys:
        res[key] = out[idx]
        idx += 1
    if flags & BUNDLE_FLAG_OBV:
        res["obv"] = out[idx]
        idx += 1
    if flags & BUNDLE_FLAG_YZ_AC1:
        res["yang_zhang"] = out[idx]
        res["ac1"] = out[idx + 1]
        idx += 2
    if flags & BUNDLE_FLAG_EXTENDED:
        ext_keys = (
            "vwap",
            "supertrend",
            "supertrend_dir",
            "donchian_upper",
            "donchian_lower",
            "keltner_upper",
            "keltner_lower",
            "ichimoku_tenkan",
            "ichimoku_kijun",
        )
        for key in ext_keys:
            res[key] = out[idx]
            idx += 1
    return res


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "BUNDLE_FLAG_EXTENDED",
    "BUNDLE_FLAG_OBV",
    "BUNDLE_FLAG_YZ_AC1",
    "CCanonicalIndicatorConfig",
    "compute_canonical_bundle_f64",
    "register_signatures",
]
