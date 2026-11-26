# ==============================================================================
# File: core/native/_indicators_ffi.py
# Description: FFI bindings for technical indicators, rolling factor primitives,
#              statistics, and market microstructure kernels.
# ==============================================================================

from __future__ import annotations

import ctypes
import math
from typing import Optional

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader

_F64_P = ctypes.POINTER(ctypes.c_double)
_I32_P = ctypes.POINTER(ctypes.c_int32)

_ROLLING_1D_KERNELS: tuple[str, ...] = (
    "monika_ts_rank_f64",
    "monika_decay_linear_f64",
    "monika_sma_f64",
    "monika_ema_f64",
    "monika_rsi_f64",
    "monika_ts_argmax_f64",
    "monika_ts_argmin_f64",
)

_OPTIONAL_ROLLING_1D_KERNELS: tuple[str, ...] = (
    "monika_ts_mean_f64",
    "monika_ts_sum_f64",
    "monika_ts_std_f64",
    "monika_ts_max_f64",
    "monika_ts_min_f64",
)


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes argtypes and restype for indicator and microstructure kernels."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    c_sz = ctypes.c_size_t
    c_f64 = ctypes.c_double
    c_i32 = ctypes.c_int32

    lib.monika_vpin_fractional_f64.argtypes = [f64_p, f64_p, c_sz, c_f64, c_sz]
    lib.monika_vpin_fractional_f64.restype = c_f64

    lib.monika_kyle_lambda_ols_f64.argtypes = [f64_p, f64_p, c_sz, c_sz, f64_p]
    lib.monika_kyle_lambda_ols_f64.restype = c_i32

    lib.monika_tick_rule_cvd_f64.argtypes = [f64_p, f64_p, c_sz, f64_p]
    lib.monika_tick_rule_cvd_f64.restype = c_i32

    for fn_name in _ROLLING_1D_KERNELS:
        fn = getattr(lib, fn_name)
        fn.argtypes = [f64_p, c_sz, c_sz, f64_p]
        fn.restype = c_i32

    lib.monika_rolling_corr_f64.argtypes = [f64_p, f64_p, c_sz, c_sz, f64_p]
    lib.monika_rolling_corr_f64.restype = c_i32

    lib.monika_atr_f64.argtypes = [f64_p, f64_p, f64_p, c_sz, c_sz, f64_p]
    lib.monika_atr_f64.restype = c_i32

    lib.monika_bollinger_bands_f64.argtypes = [f64_p, c_sz, c_sz, c_f64, f64_p, f64_p, f64_p]
    lib.monika_bollinger_bands_f64.restype = c_i32

    lib.monika_yang_zhang_f64.argtypes = [f64_p, f64_p, f64_p, f64_p, c_sz, c_sz, f64_p]
    lib.monika_yang_zhang_f64.restype = c_i32

    lib.monika_stochastic_f64.argtypes = [f64_p, f64_p, f64_p, c_sz, c_sz, c_sz, f64_p, f64_p]
    lib.monika_stochastic_f64.restype = c_i32

    lib.monika_macd_f64.argtypes = [f64_p, c_sz, c_sz, c_sz, c_sz, f64_p, f64_p, f64_p]
    lib.monika_macd_f64.restype = c_i32

    lib.monika_donchian_f64.argtypes = [f64_p, f64_p, c_sz, c_sz, f64_p, f64_p, f64_p]
    lib.monika_donchian_f64.restype = c_i32

    lib.monika_supertrend_f64.argtypes = [f64_p, f64_p, f64_p, c_sz, c_sz, c_f64, f64_p, ctypes.POINTER(c_i32)]
    lib.monika_supertrend_f64.restype = c_i32

    lib.monika_dtw_distance_f64.argtypes = [f64_p, c_sz, f64_p, c_sz, c_sz, f64_p]
    lib.monika_dtw_distance_f64.restype = c_i32

    lib.monika_adx_f64.argtypes = [f64_p, f64_p, f64_p, c_sz, c_sz, f64_p, f64_p, f64_p]
    lib.monika_adx_f64.restype = c_i32

    for fn_name in _OPTIONAL_ROLLING_1D_KERNELS:
        if hasattr(lib, fn_name):
            fn = getattr(lib, fn_name)
            fn.argtypes = [f64_p, c_sz, c_sz, f64_p]
            fn.restype = c_i32

    c_u32 = ctypes.c_uint32
    optional_2d = (
        ("monika_ts_op_2d_f64", [f64_p, c_sz, c_sz, c_sz, c_u32, f64_p]),
        ("monika_ts_pair_2d_f64", [f64_p, f64_p, c_sz, c_sz, c_sz, c_u32, f64_p]),
        ("monika_ts_resi_rsqr_f64", [f64_p, c_sz, c_sz, c_sz, f64_p, f64_p]),
    )
    for fn_name, argtypes in optional_2d:
        if hasattr(lib, fn_name):
            fn = getattr(lib, fn_name)
            fn.argtypes = argtypes
            fn.restype = c_i32


def _run_1d_window_kernel(
    fn_name: str,
    arr: np.ndarray,
    window: int,
    *,
    min_window: int = 1,
    extra_len: int = 0,
    check_ndim: bool = True,
    fill_nan: bool = False,
    require_attr: bool = False,
) -> Optional[np.ndarray]:
    """Execute a standard 1D rolling/window f64 kernel accepting (ptr, len, window, out_ptr)."""
    lib = _ffi_loader._load_library()
    if lib is None or (require_attr and not hasattr(lib, fn_name)):
        return None
    n = len(arr)
    if (check_ndim and arr.ndim != 1) or window < min_window or n < window + extra_len:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.full(n, np.nan, dtype=np.float64) if fill_nan else np.empty_like(inp_arr)
    fn = getattr(lib, fn_name)
    code = fn(
        inp_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(int(window) if fill_nan else window),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def vpin_fractional_f64(
    prices: np.ndarray,
    volumes: np.ndarray,
    bucket_volume: float,
    n_buckets: int,
) -> Optional[float]:
    """Compute VPIN using Rust fractional volume bucket slicing kernel."""
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if len(prices) < 2 or len(volumes) < 2 or len(prices) != len(volumes):
        return None
    if bucket_volume <= 0.0 or not math.isfinite(bucket_volume) or n_buckets <= 0:
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    v_arr = np.ascontiguousarray(volumes, dtype=np.float64)

    res = lib.monika_vpin_fractional_f64(
        p_arr.ctypes.data_as(_F64_P),
        v_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(p_arr)),
        ctypes.c_double(bucket_volume),
        ctypes.c_size_t(n_buckets),
    )
    if math.isnan(res):
        return None
    return float(res)


def kyle_lambda_ols_f64(
    y_vals: np.ndarray,
    x_vals: np.ndarray,
    window: int,
) -> Optional[np.ndarray]:
    """Compute rolling Kyle's Lambda OLS slope using Rust kernel."""
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(y_vals)
    if n < window or window < 3 or n != len(x_vals):
        return None

    y_arr = np.ascontiguousarray(y_vals, dtype=np.float64)
    x_arr = np.ascontiguousarray(x_vals, dtype=np.float64)
    if not np.all(np.isfinite(y_arr)) or not np.all(np.isfinite(x_arr)):
        return None

    out_arr = np.zeros(n, dtype=np.float64)
    code = lib.monika_kyle_lambda_ols_f64(
        y_arr.ctypes.data_as(_F64_P),
        x_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def tick_rule_cvd_f64(
    prices: np.ndarray,
    volumes: np.ndarray,
) -> Optional[np.ndarray]:
    """Compute Tick Rule Cumulative Volume Delta (CVD) series using Rust kernel."""
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(prices)
    if n == 0 or n != len(volumes):
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    v_arr = np.ascontiguousarray(volumes, dtype=np.float64)

    out_arr = np.zeros(n, dtype=np.float64)
    code = lib.monika_tick_rule_cvd_f64(
        p_arr.ctypes.data_as(_F64_P),
        v_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def ts_rank_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling time-series rank percentile in [0, 1] within a window.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    return _run_1d_window_kernel("monika_ts_rank_f64", arr, window)


def decay_linear_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Linear decay-weighted moving average with weights 1..window normalized.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    return _run_1d_window_kernel("monika_decay_linear_f64", arr, window)


wma_f64 = decay_linear_f64


def rolling_corr_f64(x: np.ndarray, y: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling Pearson correlation between two 1D series with min_periods=window.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or window < 2 or len(x) < window:
        return None

    x_arr = np.ascontiguousarray(x, dtype=np.float64)
    y_arr = np.ascontiguousarray(y, dtype=np.float64)
    out_arr = np.empty_like(x_arr)

    code = lib.monika_rolling_corr_f64(
        x_arr.ctypes.data_as(_F64_P),
        y_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(x_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def sma_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Simple Moving Average (SMA) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    return _run_1d_window_kernel("monika_sma_f64", arr, period)


def ema_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Exponential Moving Average (EMA) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    return _run_1d_window_kernel("monika_ema_f64", arr, period)


def rsi_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Relative Strength Index (RSI) using compiled Rust kernel.
    Returns 1D np.ndarray in [0, 100] with leading NaNs, or None if unavailable.
    """
    return _run_1d_window_kernel("monika_rsi_f64", arr, period, extra_len=1)


def atr_f64(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Average True Range (ATR) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs during warmup, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(highs)
    if n < period or period < 1 or len(lows) != n or len(closes) != n:
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_arr = np.empty_like(h_arr)

    code = lib.monika_atr_f64(
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(period),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def bollinger_bands_f64(
    arr: np.ndarray,
    period: int,
    num_std: float = 2.0,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Bollinger Bands (middle, upper, lower) using compiled Rust kernel.
    Returns tuple of 3 1D np.ndarrays with leading NaNs, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or period < 1 or len(arr) < period:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    mid_arr = np.empty_like(inp_arr)
    upper_arr = np.empty_like(inp_arr)
    lower_arr = np.empty_like(inp_arr)

    code = lib.monika_bollinger_bands_f64(
        inp_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(period),
        ctypes.c_double(num_std),
        mid_arr.ctypes.data_as(_F64_P),
        upper_arr.ctypes.data_as(_F64_P),
        lower_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return mid_arr, upper_arr, lower_arr


def yang_zhang_f64(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    window: int = 14,
) -> Optional[np.ndarray]:
    """
    Yang-Zhang historical volatility estimator using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(opens)
    if n < window + 1 or window < 2 or len(highs) != n or len(lows) != n or len(closes) != n:
        return None

    o_arr = np.ascontiguousarray(opens, dtype=np.float64)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_arr = np.empty_like(o_arr)

    code = lib.monika_yang_zhang_f64(
        o_arr.ctypes.data_as(_F64_P),
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_arr


def stochastic_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    k_period: int = 14,
    d_period: int = 3,
) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """
    Stochastic %K and %D using compiled Rust kernel.
    Returns (out_k, out_d) with leading NaNs, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(highs)
    if n < k_period or k_period < 1 or d_period < 1 or len(lows) != n or len(closes) != n:
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_k = np.empty_like(h_arr)
    out_d = np.empty_like(h_arr)

    code = lib.monika_stochastic_f64(
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(k_period),
        ctypes.c_size_t(d_period),
        out_k.ctypes.data_as(_F64_P),
        out_d.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_k, out_d


def macd_f64(
    closes: np.ndarray,
    fast_period: int = 12,
    slow_period: int = 26,
    signal_period: int = 9,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Moving Average Convergence Divergence (MACD, signal, diff) using compiled Rust kernel.
    Returns (out_macd, out_signal, out_hist) with leading NaNs, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(closes)
    if n < slow_period or fast_period < 1 or slow_period <= fast_period or signal_period < 1:
        return None

    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_macd = np.empty_like(c_arr)
    out_signal = np.empty_like(c_arr)
    out_hist = np.empty_like(c_arr)

    code = lib.monika_macd_f64(
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(fast_period),
        ctypes.c_size_t(slow_period),
        ctypes.c_size_t(signal_period),
        out_macd.ctypes.data_as(_F64_P),
        out_signal.ctypes.data_as(_F64_P),
        out_hist.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_macd, out_signal, out_hist


def ts_argmax_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling argmax returning 0-based offset into window using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    return _run_1d_window_kernel("monika_ts_argmax_f64", arr, window)


def ts_argmin_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling argmin returning 0-based offset into window using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    return _run_1d_window_kernel("monika_ts_argmin_f64", arr, window)


def donchian_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    window: int = 20,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Computes Donchian Channels (upper, middle, lower) using compiled Rust kernel.
    Returns (upper, mid, lower) tuple of 1D np.ndarrays with leading NaNs, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if highs.ndim != 1 or lows.ndim != 1 or len(highs) != len(lows) or window < 2 or len(highs) < window:
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    out_upper = np.empty_like(h_arr)
    out_lower = np.empty_like(l_arr)
    out_mid = np.empty_like(h_arr)

    code = lib.monika_donchian_f64(
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(h_arr)),
        ctypes.c_size_t(window),
        out_upper.ctypes.data_as(_F64_P),
        out_lower.ctypes.data_as(_F64_P),
        out_mid.ctypes.data_as(_F64_P),
    )
    if code != 0:
        return None
    return out_upper, out_mid, out_lower


def supertrend_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 10,
    multiplier: float = 3.0,
) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """
    Computes Supertrend indicator and direction using compiled Rust kernel.
    Returns (supertrend, direction) tuple of 1D np.ndarrays, or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(closes)
    if (
        highs.ndim != 1
        or lows.ndim != 1
        or closes.ndim != 1
        or len(highs) != n
        or len(lows) != n
        or period < 2
        or n < period
        or not math.isfinite(multiplier)
        or multiplier <= 0.0
    ):
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_st = np.empty_like(c_arr)
    out_dir = np.empty(n, dtype=np.int32)

    code = lib.monika_supertrend_f64(
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(period),
        ctypes.c_double(multiplier),
        out_st.ctypes.data_as(_F64_P),
        out_dir.ctypes.data_as(_I32_P),
    )
    if code != 0:
        return None
    return out_st, out_dir


def keltner_channels_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    window: int = 20,
    window_atr: int = 10,
    multiplier: float = 2.0,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Computes Keltner Channels: (upper, mid, lower).
    Uses compiled ema_f64 for middle line and atr_f64 for ATR bands.
    100% vectorized NumPy/Rust implementation with high performance.
    """
    if (
        highs.ndim != 1
        or lows.ndim != 1
        or closes.ndim != 1
        or len(highs) != len(lows)
        or len(highs) != len(closes)
        or window < 1
        or window_atr < 1
        or not math.isfinite(multiplier)
        or multiplier <= 0.0
        or len(closes) < max(window, window_atr)
    ):
        return None

    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    mid = ema_f64(c_arr, window)
    atr = atr_f64(highs, lows, closes, window_atr)
    if mid is None or atr is None:
        return None

    mult = float(multiplier)
    upper = mid + (mult * atr)
    lower = mid - (mult * atr)
    return upper, mid, lower


def dtw_distance_f64(
    series_a: np.ndarray,
    series_b: np.ndarray,
    radius: int = 5,
) -> Optional[float]:
    """
    Computes Dynamic Time Warping (DTW) distance with Sakoe-Chiba constraint band via Rust.
    Returns normalized DTW distance or None if unavailable/error.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_dtw_distance_f64"):
        return None

    if series_a.ndim != 1 or series_b.ndim != 1 or len(series_a) == 0 or len(series_b) == 0 or radius < 0:
        return None

    a_arr = np.ascontiguousarray(series_a, dtype=np.float64)
    b_arr = np.ascontiguousarray(series_b, dtype=np.float64)
    out_dist = ctypes.c_double(0.0)

    res = lib.monika_dtw_distance_f64(
        a_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(a_arr)),
        b_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(b_arr)),
        ctypes.c_size_t(int(radius)),
        ctypes.byref(out_dist),
    )
    if res != 0:
        return None
    return float(out_dist.value)


def adx_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 14,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Computes Wilder's ADX, +DI, and -DI using compiled Rust kernel.
    Returns (adx, plus_di, minus_di) or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_adx_f64"):
        return None

    if (
        highs.ndim != 1
        or lows.ndim != 1
        or closes.ndim != 1
        or len(highs) != len(lows)
        or len(highs) != len(closes)
        or len(closes) < period * 2
        or period < 2
    ):
        return None

    n = len(closes)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)

    out_adx = np.full(n, np.nan, dtype=np.float64)
    out_plus_di = np.full(n, np.nan, dtype=np.float64)
    out_minus_di = np.full(n, np.nan, dtype=np.float64)

    res = lib.monika_adx_f64(
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(period)),
        out_adx.ctypes.data_as(_F64_P),
        out_plus_di.ctypes.data_as(_F64_P),
        out_minus_di.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_adx, out_plus_di, out_minus_di


def ts_mean_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling arithmetic mean with strict warmup -> NaN."""
    return _run_1d_window_kernel("monika_ts_mean_f64", arr, window, check_ndim=False, fill_nan=True, require_attr=True)


def ts_sum_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling arithmetic sum with strict warmup -> NaN."""
    return _run_1d_window_kernel("monika_ts_sum_f64", arr, window, check_ndim=False, fill_nan=True, require_attr=True)


def ts_std_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling sample standard deviation (ddof=1) with strict warmup -> NaN."""
    return _run_1d_window_kernel(
        "monika_ts_std_f64", arr, window, min_window=2, check_ndim=False, fill_nan=True, require_attr=True
    )


def ts_max_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling maximum with strict warmup -> NaN."""
    return _run_1d_window_kernel("monika_ts_max_f64", arr, window, check_ndim=False, fill_nan=True, require_attr=True)


def ts_min_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling minimum with strict warmup -> NaN."""
    return _run_1d_window_kernel("monika_ts_min_f64", arr, window, check_ndim=False, fill_nan=True, require_attr=True)


_TS_OP_CODES: dict[str, int] = {
    "rank": 0,
    "decay_linear": 1,
    "argmax": 2,
    "argmin": 3,
    "mean": 4,
    "sum": 5,
    "std": 6,
    "max": 7,
    "min": 8,
    "prod": 9,
}

_TS_PAIR_OP_CODES: dict[str, int] = {
    "corr": 0,
    "cov": 1,
}


def ts_op_2d_f64(arr: np.ndarray, window: int, op: str) -> Optional[np.ndarray]:
    """Execute a unary rolling factor kernel over a 2D array in a single FFI call."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ts_op_2d_f64"):
        return None
    op_code = _TS_OP_CODES.get(op)
    if op_code is None:
        return None
    min_w = 2 if op_code == 6 else 1
    if arr.ndim != 2 or arr.shape[1] == 0 or window < min_w or arr.shape[0] < window:
        return None

    n_rows, n_cols = arr.shape
    arr_f = np.asfortranarray(arr, dtype=np.float64)
    out_arr = np.empty((n_rows, n_cols), dtype=np.float64, order="F")
    res = lib.monika_ts_op_2d_f64(
        arr_f.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n_rows),
        ctypes.c_size_t(n_cols),
        ctypes.c_size_t(int(window)),
        ctypes.c_uint32(op_code),
        out_arr.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_arr


def ts_pair_2d_f64(x: np.ndarray, y: np.ndarray, window: int, op: str = "corr") -> Optional[np.ndarray]:
    """Execute a pairwise rolling correlation/covariance kernel over aligned 2D arrays."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ts_pair_2d_f64"):
        return None
    op_code = _TS_PAIR_OP_CODES.get(op)
    if (
        op_code is None
        or x.ndim != 2
        or y.ndim != 2
        or x.shape != y.shape
        or x.shape[1] == 0
        or window < 2
        or x.shape[0] < window
    ):
        return None

    n_rows, n_cols = x.shape
    x_f = np.asfortranarray(x, dtype=np.float64)
    y_f = np.asfortranarray(y, dtype=np.float64)
    out_arr = np.empty((n_rows, n_cols), dtype=np.float64, order="F")
    res = lib.monika_ts_pair_2d_f64(
        x_f.ctypes.data_as(_F64_P),
        y_f.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n_rows),
        ctypes.c_size_t(n_cols),
        ctypes.c_size_t(int(window)),
        ctypes.c_uint32(op_code),
        out_arr.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_arr


def ts_resi_rsqr_2d_f64(arr: np.ndarray, window: int) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """Compute rolling OLS residual and R-squared over a 2D array in Rust."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ts_resi_rsqr_f64"):
        return None
    if arr.ndim != 2 or arr.shape[1] == 0 or window < 2 or arr.shape[0] < window:
        return None

    n_rows, n_cols = arr.shape
    arr_f = np.asfortranarray(arr, dtype=np.float64)
    out_resi = np.empty((n_rows, n_cols), dtype=np.float64, order="F")
    out_rsqr = np.empty((n_rows, n_cols), dtype=np.float64, order="F")
    res = lib.monika_ts_resi_rsqr_f64(
        arr_f.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n_rows),
        ctypes.c_size_t(n_cols),
        ctypes.c_size_t(int(window)),
        out_resi.ctypes.data_as(_F64_P),
        out_rsqr.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_resi, out_rsqr
