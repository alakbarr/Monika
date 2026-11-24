# ==============================================================================
# File: core/native/_smc_ffi.py
# Description: FFI bindings and NumPy fallbacks for Smart Money Concepts (SMC)
#              and market structure kernels.
# ==============================================================================

from __future__ import annotations

import ctypes
import math
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes argtypes and restype for Smart Money Concepts kernels."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    u8_p = ctypes.POINTER(ctypes.c_uint8)
    usize_p = ctypes.POINTER(ctypes.c_size_t)
    ssize_p = ctypes.POINTER(ctypes.c_ssize_t)
    c_sz = ctypes.c_size_t
    c_f64 = ctypes.c_double
    c_i32 = ctypes.c_int32
    c_ssz = ctypes.c_ssize_t

    lib.monika_find_swings_f64.argtypes = [f64_p, f64_p, c_sz, c_sz, u8_p, u8_p]
    lib.monika_find_swings_f64.restype = c_i32

    lib.monika_find_swing_pivots_f64.argtypes = [f64_p, f64_p, c_sz, c_sz, usize_p, u8_p, f64_p]
    lib.monika_find_swing_pivots_f64.restype = c_ssz

    lib.monika_find_fvg_f64.argtypes = [f64_p, f64_p, f64_p, c_sz, c_f64, usize_p, u8_p, f64_p, f64_p, ssize_p]
    lib.monika_find_fvg_f64.restype = c_ssz

    lib.monika_find_order_blocks_f64.argtypes = [
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        c_sz,
        c_f64,
        usize_p,
        u8_p,
        f64_p,
        f64_p,
        usize_p,
        ssize_p,
    ]
    lib.monika_find_order_blocks_f64.restype = c_ssz

    lib.monika_find_order_blocks_causal_f64.argtypes = [
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        c_sz,
        f64_p,
        usize_p,
        u8_p,
        f64_p,
        f64_p,
        usize_p,
        ssize_p,
    ]
    lib.monika_find_order_blocks_causal_f64.restype = c_ssz

    lib.monika_find_sr_zones_f64.argtypes = [f64_p, f64_p, c_sz, c_f64, c_sz, f64_p, f64_p, usize_p, f64_p]
    lib.monika_find_sr_zones_f64.restype = c_ssz

    lib.monika_detect_structure_breaks_f64.argtypes = [
        f64_p,
        c_sz,
        usize_p,
        f64_p,
        u8_p,
        c_sz,
        usize_p,
        u8_p,
        u8_p,
        f64_p,
    ]
    lib.monika_detect_structure_breaks_f64.restype = c_ssz

    lib.monika_find_wick_fvg_f64.argtypes = [f64_p, f64_p, c_sz, c_f64, usize_p, u8_p, f64_p, f64_p, f64_p, c_sz]
    lib.monika_find_wick_fvg_f64.restype = c_ssz


def find_swings_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    window: int,
) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """
    Detect fractal swing highs and swing lows using Rust kernel.
    Returns (swing_high_indices, swing_low_indices) as 1D uint64 arrays.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(highs)
    w = max(1, window)
    if n < 2 * w + 1 or n != len(lows):
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    if not np.all(np.isfinite(h_arr)) or not np.all(np.isfinite(l_arr)):
        return None

    h_mask = np.zeros(n, dtype=np.uint8)
    l_mask = np.zeros(n, dtype=np.uint8)
    f64_p = ctypes.POINTER(ctypes.c_double)
    u8_p = ctypes.POINTER(ctypes.c_uint8)

    code = lib.monika_find_swings_f64(
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(w),
        h_mask.ctypes.data_as(u8_p),
        l_mask.ctypes.data_as(u8_p),
    )
    if code != 0:
        return None

    sh_idx = np.flatnonzero(h_mask)
    sl_idx = np.flatnonzero(l_mask)
    return sh_idx, sl_idx


def find_swing_pivots_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    order: int,
) -> Optional[list[dict[str, Any]]]:
    """Detect alternating swing pivots using Rust kernel."""
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(highs)
    ord_val = max(1, order)
    if n <= 2 * ord_val or n != len(lows):
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    if not np.all(np.isfinite(h_arr)) or not np.all(np.isfinite(l_arr)):
        return None

    out_indices = np.zeros(n, dtype=np.uintp)
    out_types = np.zeros(n, dtype=np.uint8)
    out_prices = np.zeros(n, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)

    count = lib.monika_find_swing_pivots_f64(
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(ord_val),
        out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        out_types.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        out_prices.ctypes.data_as(f64_p),
    )
    if count < 0:
        return None

    result: list[dict[str, Any]] = []
    for k in range(int(count)):
        p_type = "high" if out_types[k] == 1 else "low"
        result.append(
            {
                "index": int(out_indices[k]),
                "type": p_type,
                "price": float(out_prices[k]),
            }
        )
    return result


def find_fvg_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    atr: np.ndarray,
    min_atr_factor: float = 0.3,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Fair Value Gap (FVG) detection using compiled Rust kernel.
    Returns (formed_indices, types, gap_highs, gap_lows, filled_indices) or None.
    types: 1=bullish, 2=bearish. filled_indices: index of fill candle or -1.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    n = len(highs)
    if n < 3 or len(lows) != n or len(atr) != n or not math.isfinite(min_atr_factor) or min_atr_factor < 0.0:
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    atr_arr = np.ascontiguousarray(atr, dtype=np.float64)

    out_indices = np.zeros(n, dtype=np.uint64)
    out_types = np.zeros(n, dtype=np.uint8)
    out_gap_high = np.zeros(n, dtype=np.float64)
    out_gap_low = np.zeros(n, dtype=np.float64)
    out_filled_idx = np.zeros(n, dtype=np.int64)
    f64_p = ctypes.POINTER(ctypes.c_double)

    count = lib.monika_find_fvg_f64(
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        atr_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_double(min_atr_factor),
        out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        out_types.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        out_gap_high.ctypes.data_as(f64_p),
        out_gap_low.ctypes.data_as(f64_p),
        out_filled_idx.ctypes.data_as(ctypes.POINTER(ctypes.c_ssize_t)),
    )
    if count < 0:
        return None

    k = int(count)
    return (
        out_indices[:k],
        out_types[:k],
        out_gap_high[:k],
        out_gap_low[:k],
        out_filled_idx[:k],
    )


def find_order_blocks_f64(
    opens: np.ndarray | Sequence[float],
    highs: np.ndarray | Sequence[float],
    lows: np.ndarray | Sequence[float],
    closes: np.ndarray | Sequence[float],
    atr: float | np.ndarray | Sequence[float],
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Detects Order Blocks via native Rust C-ABI (monika_core_rs) with 100% NumPy fallback.
    Accepts either a per-bar causal ATR array (recommended, zero look-ahead) or a scalar float.
    Returns: (indices, directions, price_high, price_low, confirmed_indices, mitigated_indices)
    where directions: 1 = bullish, 2 = bearish.
    """
    n = len(closes)
    if n < 10 or len(opens) != n or len(highs) != n or len(lows) != n:
        return None

    is_scalar_atr = isinstance(atr, (int, float, np.floating, np.integer))
    if is_scalar_atr:
        scalar_val = float(atr)
        if not math.isfinite(scalar_val) or scalar_val <= 0.0:
            return None
        atr_arr = np.full(n, scalar_val, dtype=np.float64)
    else:
        atr_arr = np.ascontiguousarray(atr, dtype=np.float64)
        if len(atr_arr) != n:
            return None

    o_arr = np.ascontiguousarray(opens, dtype=np.float64)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    if not (
        np.all(np.isfinite(o_arr))
        and np.all(np.isfinite(h_arr))
        and np.all(np.isfinite(l_arr))
        and np.all(np.isfinite(c_arr))
    ):
        return None
    if not is_scalar_atr and (np.isinf(atr_arr).any() or np.any(atr_arr < 0.0)):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None:
        out_indices = np.empty(n, dtype=np.uintp)
        out_directions = np.empty(n, dtype=np.uint8)
        out_p_high = np.empty(n, dtype=np.float64)
        out_p_low = np.empty(n, dtype=np.float64)
        out_confirmed = np.empty(n, dtype=np.uintp)
        out_mitigated = np.empty(n, dtype=np.intp)
        f64_p = ctypes.POINTER(ctypes.c_double)
        usize_p = ctypes.POINTER(ctypes.c_size_t)
        u8_p = ctypes.POINTER(ctypes.c_uint8)
        ssize_p = ctypes.POINTER(ctypes.c_ssize_t)

        if hasattr(lib, "monika_find_order_blocks_causal_f64"):
            count = lib.monika_find_order_blocks_causal_f64(
                o_arr.ctypes.data_as(f64_p),
                h_arr.ctypes.data_as(f64_p),
                l_arr.ctypes.data_as(f64_p),
                c_arr.ctypes.data_as(f64_p),
                ctypes.c_size_t(n),
                atr_arr.ctypes.data_as(f64_p),
                out_indices.ctypes.data_as(usize_p),
                out_directions.ctypes.data_as(u8_p),
                out_p_high.ctypes.data_as(f64_p),
                out_p_low.ctypes.data_as(f64_p),
                out_confirmed.ctypes.data_as(usize_p),
                out_mitigated.ctypes.data_as(ssize_p),
            )
        else:
            count = lib.monika_find_order_blocks_f64(
                o_arr.ctypes.data_as(f64_p),
                h_arr.ctypes.data_as(f64_p),
                l_arr.ctypes.data_as(f64_p),
                c_arr.ctypes.data_as(f64_p),
                ctypes.c_size_t(n),
                ctypes.c_double(float(atr_arr[-1])),
                out_indices.ctypes.data_as(usize_p),
                out_directions.ctypes.data_as(u8_p),
                out_p_high.ctypes.data_as(f64_p),
                out_p_low.ctypes.data_as(f64_p),
                out_confirmed.ctypes.data_as(usize_p),
                out_mitigated.ctypes.data_as(ssize_p),
            )
        if count >= 0:
            c = int(count)
            return (
                out_indices[:c],
                out_directions[:c],
                out_p_high[:c],
                out_p_low[:c],
                out_confirmed[:c],
                out_mitigated[:c],
            )
        return None

    # Pure NumPy fallback matching causal Rust kernel
    indices_list: list[int] = []
    directions_list: list[int] = []
    p_high_list: list[float] = []
    p_low_list: list[float] = []
    confirmed_list: list[int] = []
    mitigated_list: list[int] = []

    for i in range(2, n - 5):
        atr_i = float(atr_arr[i])
        if not math.isfinite(atr_i) or atr_i <= 0.0:
            continue
        c_open = o_arr[i]
        c_close = c_arr[i]
        c_high = h_arr[i]
        c_low = l_arr[i]
        impulse_end = min(i + 5, n - 1)

        if c_close < c_open:
            body_size = c_open - c_close
            impulse_high = np.max(h_arr[i + 1 : impulse_end + 1])
            impulse_move = impulse_high - c_high

            if impulse_move > max(body_size * 2.0, atr_i * 1.5):
                confirm_idx = min(i + 10, n - 1)
                post_impulse_low = np.min(l_arr[i + 1 : confirm_idx + 1])
                if post_impulse_low > c_low:
                    ob_mid = (c_high + c_low) / 2.0
                    sub_lows = l_arr[i + 1 :]
                    hits = np.flatnonzero(sub_lows <= ob_mid)
                    mitigated = (i + 1 + int(hits[0])) if len(hits) > 0 else -1

                    indices_list.append(i)
                    directions_list.append(1)
                    p_high_list.append(c_high)
                    p_low_list.append(c_low)
                    confirmed_list.append(confirm_idx)
                    mitigated_list.append(mitigated)
        elif c_close > c_open:
            body_size = c_close - c_open
            impulse_low = np.min(l_arr[i + 1 : impulse_end + 1])
            impulse_move = c_low - impulse_low

            if impulse_move > max(body_size * 2.0, atr_i * 1.5):
                confirm_idx = min(i + 10, n - 1)
                post_impulse_high = np.max(h_arr[i + 1 : confirm_idx + 1])
                if post_impulse_high < c_high:
                    ob_mid = (c_high + c_low) / 2.0
                    sub_highs = h_arr[i + 1 :]
                    hits = np.flatnonzero(sub_highs >= ob_mid)
                    mitigated = (i + 1 + int(hits[0])) if len(hits) > 0 else -1

                    indices_list.append(i)
                    directions_list.append(2)
                    p_high_list.append(c_high)
                    p_low_list.append(c_low)
                    confirmed_list.append(confirm_idx)
                    mitigated_list.append(mitigated)

    return (
        np.array(indices_list, dtype=np.uintp),
        np.array(directions_list, dtype=np.uint8),
        np.array(p_high_list, dtype=np.float64),
        np.array(p_low_list, dtype=np.float64),
        np.array(confirmed_list, dtype=np.uintp),
        np.array(mitigated_list, dtype=np.intp),
    )


def find_sr_zones_f64(
    prices: np.ndarray | Sequence[float],
    timestamps: np.ndarray | Sequence[float],
    tolerance: float = 0.002,
    min_touches: int = 2,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Finds S/R zones from swing points via native Rust C-ABI with 100% NumPy fallback.
    Returns: (price_high, price_low, touches, last_touched_timestamps)
    """
    n = len(prices)
    if n == 0 or len(timestamps) != n or not math.isfinite(tolerance) or tolerance < 0.0 or min_touches < 0:
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    t_arr = np.ascontiguousarray(timestamps, dtype=np.float64)
    if not np.all(np.isfinite(p_arr)) or not np.all(np.isfinite(t_arr)):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None:
        out_p_high = np.empty(n, dtype=np.float64)
        out_p_low = np.empty(n, dtype=np.float64)
        out_touches = np.empty(n, dtype=np.uintp)
        out_last_ts = np.empty(n, dtype=np.float64)
        f64_p = ctypes.POINTER(ctypes.c_double)

        count = lib.monika_find_sr_zones_f64(
            p_arr.ctypes.data_as(f64_p),
            t_arr.ctypes.data_as(f64_p),
            ctypes.c_size_t(n),
            ctypes.c_double(tolerance),
            ctypes.c_size_t(min_touches),
            out_p_high.ctypes.data_as(f64_p),
            out_p_low.ctypes.data_as(f64_p),
            out_touches.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
            out_last_ts.ctypes.data_as(f64_p),
        )
        if count >= 0:
            c = int(count)
            return out_p_high[:c], out_p_low[:c], out_touches[:c], out_last_ts[:c]
        return None

    # Pure NumPy fallback
    order = np.argsort(p_arr)
    sorted_p = p_arr[order]
    sorted_t = t_arr[order]

    used = np.zeros(n, dtype=bool)
    res_high: list[float] = []
    res_low: list[float] = []
    res_touches: list[int] = []
    res_last_ts: list[float] = []

    for i in range(n):
        if used[i]:
            continue
        p_i = sorted_p[i]
        t_i = sorted_t[i]
        used[i] = True

        cluster_p = [p_i]
        cluster_t = [t_i]

        for j in range(i + 1, n):
            p_j = sorted_p[j]
            t_j = sorted_t[j]
            denom = max(1e-8, abs(p_i))
            if abs(p_j - p_i) / denom <= tolerance:
                used[j] = True
                cluster_p.append(p_j)
                cluster_t.append(t_j)
            else:
                break

        if len(cluster_p) >= min_touches:
            res_high.append(max(cluster_p))
            res_low.append(min(cluster_p))
            res_touches.append(len(cluster_p))
            res_last_ts.append(max(cluster_t))

    return (
        np.array(res_high, dtype=np.float64),
        np.array(res_low, dtype=np.float64),
        np.array(res_touches, dtype=np.uintp),
        np.array(res_last_ts, dtype=np.float64),
    )


def detect_structure_breaks_f64(
    closes: np.ndarray | Sequence[float],
    swing_indices: np.ndarray | Sequence[int],
    swing_prices: np.ndarray | Sequence[float],
    swing_types: np.ndarray | Sequence[int],
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Detects BOS and CHoCH breaks via native Rust C-ABI with 100% NumPy fallback.
    swing_types: 1 = high, 2 = low.
    Returns: (break_indices, break_types, directions, prices)
    where break_types: 1 = BOS, 2 = CHoCH; directions: 1 = bullish, 2 = bearish.
    """
    n_closes = len(closes)
    n_swings = len(swing_indices)
    if n_closes == 0 or n_swings == 0 or len(swing_prices) != n_swings or len(swing_types) != n_swings:
        return None

    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    s_idx = np.ascontiguousarray(swing_indices, dtype=np.uintp)
    s_p = np.ascontiguousarray(swing_prices, dtype=np.float64)
    s_t = np.ascontiguousarray(swing_types, dtype=np.uint8)
    if not np.all(np.isfinite(c_arr)) or not np.all(np.isfinite(s_p)) or np.any((s_t != 1) & (s_t != 2)):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None:
        out_b_idx = np.empty(n_swings, dtype=np.uintp)
        out_b_type = np.empty(n_swings, dtype=np.uint8)
        out_dir = np.empty(n_swings, dtype=np.uint8)
        out_prices = np.empty(n_swings, dtype=np.float64)
        f64_p = ctypes.POINTER(ctypes.c_double)
        usize_p = ctypes.POINTER(ctypes.c_size_t)
        u8_p = ctypes.POINTER(ctypes.c_uint8)

        count = lib.monika_detect_structure_breaks_f64(
            c_arr.ctypes.data_as(f64_p),
            ctypes.c_size_t(n_closes),
            s_idx.ctypes.data_as(usize_p),
            s_p.ctypes.data_as(f64_p),
            s_t.ctypes.data_as(u8_p),
            ctypes.c_size_t(n_swings),
            out_b_idx.ctypes.data_as(usize_p),
            out_b_type.ctypes.data_as(u8_p),
            out_dir.ctypes.data_as(u8_p),
            out_prices.ctypes.data_as(f64_p),
        )
        if count >= 0:
            c = int(count)
            return out_b_idx[:c], out_b_type[:c], out_dir[:c], out_prices[:c]
        return None

    # Pure NumPy fallback
    current_trend = 0  # 0 = ranging, 1 = bullish, 2 = bearish
    last_high = None
    last_high_idx = 0
    last_low = None
    last_low_idx = 0

    res_b_idx: list[int] = []
    res_b_type: list[int] = []
    res_dir: list[int] = []
    res_prices: list[float] = []

    for s in range(n_swings):
        idx = s_idx[s]
        price = s_p[s]
        typ = s_t[s]

        if typ == 1:
            if last_high is not None and price > last_high:
                start_i = last_high_idx
                end_i = min(idx + 1, n_closes)
                hits = np.flatnonzero(c_arr[start_i:end_i] > last_high)
                break_idx = (start_i + int(hits[0])) if len(hits) > 0 else None

                if break_idx is not None and break_idx < n_closes:
                    b_type = 2 if current_trend == 2 else 1
                    res_b_idx.append(break_idx)
                    res_b_type.append(b_type)
                    res_dir.append(1)
                    res_prices.append(last_high)
                    current_trend = 1
            elif last_high is not None and price < last_high:
                current_trend = 2
            last_high = price
            last_high_idx = idx
        else:
            if last_low is not None and price < last_low:
                start_i = last_low_idx
                end_i = min(idx + 1, n_closes)
                hits = np.flatnonzero(c_arr[start_i:end_i] < last_low)
                break_idx = (start_i + int(hits[0])) if len(hits) > 0 else None

                if break_idx is not None and break_idx < n_closes:
                    b_type = 2 if current_trend == 1 else 1
                    res_b_idx.append(break_idx)
                    res_b_type.append(b_type)
                    res_dir.append(2)
                    res_prices.append(last_low)
                    current_trend = 2
            elif last_low is not None and price > last_low:
                current_trend = 1
            last_low = price
            last_low_idx = idx

    return (
        np.array(res_b_idx, dtype=np.uintp),
        np.array(res_b_type, dtype=np.uint8),
        np.array(res_dir, dtype=np.uint8),
        np.array(res_prices, dtype=np.float64),
    )


def find_wick_fvg_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    min_atr: float = 0.0,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Finds Wick-to-Wick / Implied Fair Value Gaps using compiled Rust SIMD kernel.
    Returns tuple of (indices, types [1=bullish, 2=bearish], gap_lows, gap_highs, midpoints) or None.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_find_wick_fvg_f64"):
        return None

    if (
        highs.ndim != 1
        or lows.ndim != 1
        or len(highs) != len(lows)
        or len(highs) < 3
        or not math.isfinite(min_atr)
        or min_atr < 0.0
    ):
        return None

    n = len(highs)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)

    out_indices = np.zeros(n, dtype=np.uintp)
    out_types = np.zeros(n, dtype=np.uint8)
    out_gap_lows = np.zeros(n, dtype=np.float64)
    out_gap_highs = np.zeros(n, dtype=np.float64)
    out_midpoints = np.zeros(n, dtype=np.float64)

    f64_p = ctypes.POINTER(ctypes.c_double)
    usize_p = ctypes.POINTER(ctypes.c_size_t)
    u8_p = ctypes.POINTER(ctypes.c_uint8)

    cnt = lib.monika_find_wick_fvg_f64(
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_double(float(min_atr)),
        out_indices.ctypes.data_as(usize_p),
        out_types.ctypes.data_as(u8_p),
        out_gap_lows.ctypes.data_as(f64_p),
        out_gap_highs.ctypes.data_as(f64_p),
        out_midpoints.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
    )
    if cnt < 0:
        return None

    count = int(cnt)
    return (
        out_indices[:count].copy(),
        out_types[:count].copy(),
        out_gap_lows[:count].copy(),
        out_gap_highs[:count].copy(),
        out_midpoints[:count].copy(),
    )
