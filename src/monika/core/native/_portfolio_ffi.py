# ==============================================================================
# File: core/native/_portfolio_ffi.py
# Description: FFI bindings for portfolio optimization, CSCV PBO, candle resampling,
#              timeframe alignment, performance analytics, and native ring buffer.
# ==============================================================================

from __future__ import annotations

import ctypes
import logging
import math
from typing import Any, Optional

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import CPerformanceSummaryMetrics

_F64_P = ctypes.POINTER(ctypes.c_double)
_I64_P = ctypes.POINTER(ctypes.c_int64)
_USIZE_P = ctypes.POINTER(ctypes.c_size_t)
_CPERF_P = ctypes.POINTER(CPerformanceSummaryMetrics)


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes argtypes and restype for portfolio, market data, and ring-buffer kernels."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    i64_p = ctypes.POINTER(ctypes.c_int64)
    usize_p = ctypes.POINTER(ctypes.c_size_t)
    c_sz = ctypes.c_size_t
    c_f64 = ctypes.c_double
    c_i32 = ctypes.c_int32
    c_void_p = ctypes.c_void_p

    lib.monika_cscv_pbo_from_chunks_f64.argtypes = [f64_p, f64_p, usize_p, c_sz, c_sz, usize_p, c_sz, c_sz, f64_p]
    lib.monika_cscv_pbo_from_chunks_f64.restype = ctypes.c_ssize_t

    lib.monika_solve_risk_parity_f64.argtypes = [f64_p, c_sz, c_sz, f64_p]
    lib.monika_solve_risk_parity_f64.restype = c_i32

    lib.monika_solve_turnover_aware_f64.argtypes = [
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        usize_p,
        f64_p,
        c_sz,
        c_sz,
        c_f64,
        c_f64,
        c_sz,
        f64_p,
    ]
    lib.monika_solve_turnover_aware_f64.restype = c_i32

    lib.monika_correlation_edge_density_f64.argtypes = [f64_p, c_sz, c_sz, c_f64, f64_p]
    lib.monika_correlation_edge_density_f64.restype = c_i32

    lib.monika_resample_candles_f64.argtypes = [
        i64_p,
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        c_sz,
        c_sz,
        i64_p,
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        f64_p,
        c_sz,
    ]
    lib.monika_resample_candles_f64.restype = ctypes.c_ssize_t

    if hasattr(lib, "monika_ring_buffer_create"):
        lib.monika_ring_buffer_create.argtypes = [c_sz]
        lib.monika_ring_buffer_create.restype = c_void_p

        lib.monika_ring_buffer_free.argtypes = [c_void_p]
        lib.monika_ring_buffer_free.restype = None

        lib.monika_ring_buffer_clear.argtypes = [c_void_p]
        lib.monika_ring_buffer_clear.restype = c_i32

        lib.monika_ring_buffer_size.argtypes = [c_void_p]
        lib.monika_ring_buffer_size.restype = c_sz

        lib.monika_ring_buffer_latest_timestamp.argtypes = [c_void_p, i64_p]
        lib.monika_ring_buffer_latest_timestamp.restype = c_i32

        lib.monika_ring_buffer_append_or_update.argtypes = [
            c_void_p,
            ctypes.c_int64,
            c_f64,
            c_f64,
            c_f64,
            c_f64,
            c_f64,
        ]
        lib.monika_ring_buffer_append_or_update.restype = c_i32

        lib.monika_ring_buffer_get_latest_candles.argtypes = [c_void_p, c_sz, c_void_p, c_sz]
        lib.monika_ring_buffer_get_latest_candles.restype = c_sz

        lib.monika_ring_buffer_get_latest_arrays.argtypes = [
            c_void_p,
            c_sz,
            i64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            c_sz,
        ]
        lib.monika_ring_buffer_get_latest_arrays.restype = c_sz

    if hasattr(lib, "monika_sim_align_timeframes_i64"):
        lib.monika_sim_align_timeframes_i64.argtypes = [i64_p, c_sz, i64_p, c_sz, i64_p]
        lib.monika_sim_align_timeframes_i64.restype = c_i32

    if hasattr(lib, "monika_sim_performance_summary_f64"):
        lib.monika_sim_performance_summary_f64.argtypes = [
            f64_p,
            c_sz,
            ctypes.POINTER(CPerformanceSummaryMetrics),
        ]
        lib.monika_sim_performance_summary_f64.restype = c_i32

    if hasattr(lib, "monika_sim_equity_and_drawdown_f64"):
        lib.monika_sim_equity_and_drawdown_f64.argtypes = [f64_p, c_sz, f64_p, f64_p, f64_p]
        lib.monika_sim_equity_and_drawdown_f64.restype = c_i32

    if hasattr(lib, "monika_correlation_rewiring_f64"):
        lib.monika_correlation_rewiring_f64.argtypes = [f64_p, c_sz, c_sz, c_sz, c_sz, c_f64, c_sz, f64_p]
        lib.monika_correlation_rewiring_f64.restype = c_i32


def cscv_pbo_from_chunks_f64(
    chunk_sums: np.ndarray,
    chunk_sq_sums: np.ndarray,
    chunk_counts: np.ndarray,
    selected_combos: np.ndarray,
) -> Optional[tuple[int, np.ndarray]]:
    """
    Compute CSCV Combinatorial Purged Cross-Validation PBO using Rust kernel.
    Returns (underperforming_count, oos_ranks_array).
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if chunk_sums.ndim != 2 or chunk_sq_sums.ndim != 2 or selected_combos.ndim != 2:
        return None
    if chunk_sq_sums.shape != chunk_sums.shape:
        return None

    n_partitions, n_strats = chunk_sums.shape
    if chunk_counts.ndim != 1 or chunk_counts.shape[0] != n_partitions:
        return None
    n_combos, half_s = selected_combos.shape
    if n_partitions < 2 or n_strats == 0 or n_combos == 0 or half_s == 0 or half_s >= n_partitions:
        return None

    sums_arr = np.ascontiguousarray(chunk_sums, dtype=np.float64)
    sq_sums_arr = np.ascontiguousarray(chunk_sq_sums, dtype=np.float64)
    counts_arr = np.ascontiguousarray(chunk_counts, dtype=np.uintp)
    combos_arr = np.ascontiguousarray(selected_combos, dtype=np.uintp)
    if np.any(combos_arr >= n_partitions):
        return None

    out_ranks = np.zeros(n_combos, dtype=np.float64)

    underperforming = lib.monika_cscv_pbo_from_chunks_f64(
        sums_arr.ctypes.data_as(_F64_P),
        sq_sums_arr.ctypes.data_as(_F64_P),
        counts_arr.ctypes.data_as(_USIZE_P),
        ctypes.c_size_t(n_partitions),
        ctypes.c_size_t(n_strats),
        combos_arr.ctypes.data_as(_USIZE_P),
        ctypes.c_size_t(n_combos),
        ctypes.c_size_t(half_s),
        out_ranks.ctypes.data_as(_F64_P),
    )
    if underperforming < 0:
        return None

    return int(underperforming), out_ranks


def solve_risk_parity_f64(
    cov_matrix: np.ndarray,
    max_iter: int = 100,
) -> Optional[np.ndarray]:
    """
    Solves Equal Risk Contribution (ERC) Risk Parity via Cyclical Coordinate Descent in Rust.
    Returns weights array summing to 1.0 or None.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_solve_risk_parity_f64"):
        return None

    if cov_matrix.ndim != 2 or cov_matrix.shape[0] != cov_matrix.shape[1] or cov_matrix.shape[0] == 0 or max_iter < 0:
        return None

    n = cov_matrix.shape[0]
    cov_arr = np.ascontiguousarray(cov_matrix, dtype=np.float64)
    out_weights = np.zeros(n, dtype=np.float64)

    res = lib.monika_solve_risk_parity_f64(
        cov_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(max_iter)),
        out_weights.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_weights


def solve_turnover_aware_f64(
    expected_returns: np.ndarray,
    cov_matrix: np.ndarray,
    prev_weights: np.ndarray,
    asset_bounds: np.ndarray,
    group_indices: np.ndarray,
    group_caps: np.ndarray,
    churn_penalty: float = 0.5,
    lambda_risk: float = 1.0,
    max_iter: int = 400,
) -> Optional[np.ndarray]:
    """
    Solves turnover-aware quadratic portfolio utility in Rust.
    Returns optimal weight vector or None on failure.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_solve_turnover_aware_f64"):
        return None

    n = len(expected_returns)
    if (
        n == 0
        or cov_matrix.shape != (n, n)
        or len(prev_weights) != n
        or len(asset_bounds) != n
        or len(group_indices) != n
        or len(group_caps) == 0
        or max_iter <= 0
    ):
        return None

    r_arr = np.ascontiguousarray(expected_returns, dtype=np.float64)
    cov_arr = np.ascontiguousarray(cov_matrix, dtype=np.float64)
    w_prev_arr = np.ascontiguousarray(prev_weights, dtype=np.float64)
    bounds_arr = np.ascontiguousarray(asset_bounds, dtype=np.float64)
    grp_idx_arr = np.ascontiguousarray(group_indices, dtype=np.uintp)
    grp_caps_arr = np.ascontiguousarray(group_caps, dtype=np.float64)
    out_weights = np.zeros(n, dtype=np.float64)

    res = lib.monika_solve_turnover_aware_f64(
        r_arr.ctypes.data_as(_F64_P),
        cov_arr.ctypes.data_as(_F64_P),
        w_prev_arr.ctypes.data_as(_F64_P),
        bounds_arr.ctypes.data_as(_F64_P),
        grp_idx_arr.ctypes.data_as(_USIZE_P),
        grp_caps_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(grp_caps_arr)),
        ctypes.c_size_t(n),
        ctypes.c_double(float(churn_penalty)),
        ctypes.c_double(float(lambda_risk)),
        ctypes.c_size_t(int(max_iter)),
        out_weights.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out_weights


def correlation_edge_density_f64(
    returns_matrix: np.ndarray,
    threshold: float = 0.65,
) -> Optional[float]:
    """
    Computes pairwise Pearson correlation upper-triangle and returns edge density >= threshold.
    Returns density float in [0.0, 1.0] or None on failure.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_correlation_edge_density_f64"):
        return None

    if returns_matrix.ndim != 2:
        return None
    t_rows, m_cols = returns_matrix.shape
    if t_rows < 2 or m_cols < 2:
        return None

    mat_arr = np.ascontiguousarray(returns_matrix, dtype=np.float64)
    out_density = ctypes.c_double(0.0)

    res = lib.monika_correlation_edge_density_f64(
        mat_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(t_rows),
        ctypes.c_size_t(m_cols),
        ctypes.c_double(float(threshold)),
        ctypes.byref(out_density),
    )
    if res != 0:
        return None
    return float(out_density.value)


def resample_candles_f64(
    timestamps: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    factor: int = 4,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Resamples contiguous OHLCV arrays by integer aggregation factor.
    Returns tuple of (timestamps, opens, highs, lows, closes, volumes) or None on failure.
    """
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_resample_candles_f64"):
        return None

    n = len(closes)
    if (
        n == 0
        or factor <= 0
        or len(timestamps) != n
        or len(opens) != n
        or len(highs) != n
        or len(lows) != n
        or len(volumes) != n
    ):
        return None

    max_out = n // factor
    if max_out == 0:
        return None

    ts_arr = np.ascontiguousarray(timestamps, dtype=np.int64)
    o_arr = np.ascontiguousarray(opens, dtype=np.float64)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    v_arr = np.ascontiguousarray(volumes, dtype=np.float64)

    out_ts = np.zeros(max_out, dtype=np.int64)
    out_o = np.zeros(max_out, dtype=np.float64)
    out_h = np.zeros(max_out, dtype=np.float64)
    out_l = np.zeros(max_out, dtype=np.float64)
    out_c = np.zeros(max_out, dtype=np.float64)
    out_v = np.zeros(max_out, dtype=np.float64)

    count = lib.monika_resample_candles_f64(
        ts_arr.ctypes.data_as(_I64_P),
        o_arr.ctypes.data_as(_F64_P),
        h_arr.ctypes.data_as(_F64_P),
        l_arr.ctypes.data_as(_F64_P),
        c_arr.ctypes.data_as(_F64_P),
        v_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(factor)),
        out_ts.ctypes.data_as(_I64_P),
        out_o.ctypes.data_as(_F64_P),
        out_h.ctypes.data_as(_F64_P),
        out_l.ctypes.data_as(_F64_P),
        out_c.ctypes.data_as(_F64_P),
        out_v.ctypes.data_as(_F64_P),
        ctypes.c_size_t(max_out),
    )
    if count <= 0:
        return None

    actual_cnt = int(count)
    return (
        out_ts[:actual_cnt].copy(),
        out_o[:actual_cnt].copy(),
        out_h[:actual_cnt].copy(),
        out_l[:actual_cnt].copy(),
        out_c[:actual_cnt].copy(),
        out_v[:actual_cnt].copy(),
    )


class NativeRingBufferHandle:
    """Wrapper around raw pointer to NativeCandleRingBuffer with deterministic cleanup."""

    def __init__(self, capacity: int):
        lib = _ffi_loader._load_library()
        if lib is None or not hasattr(lib, "monika_ring_buffer_create"):
            raise RuntimeError("Native ring buffer not available in loaded Rust library")
        self._lib = lib
        self._ptr = lib.monika_ring_buffer_create(ctypes.c_size_t(capacity))
        if not self._ptr:
            raise RuntimeError("Failed to allocate native ring buffer")

    def __del__(self):
        if hasattr(self, "_ptr") and self._ptr and hasattr(self, "_lib"):
            try:
                self._lib.monika_ring_buffer_free(self._ptr)
            except Exception as exc:
                logging.getLogger(__name__).debug("Rust ring buffer release skipped: %s", exc)
            self._ptr = None

    def clear(self) -> None:
        if self._ptr:
            self._lib.monika_ring_buffer_clear(self._ptr)

    def size(self) -> int:
        if not self._ptr:
            return 0
        return int(self._lib.monika_ring_buffer_size(self._ptr))

    def latest_timestamp(self) -> Optional[int]:
        if not self._ptr:
            return None
        out_ts = ctypes.c_int64(0)
        res = self._lib.monika_ring_buffer_latest_timestamp(self._ptr, ctypes.byref(out_ts))
        return int(out_ts.value) if res == 0 else None

    def append_or_update(
        self,
        timestamp: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
    ) -> bool:
        if not self._ptr:
            return False
        res = self._lib.monika_ring_buffer_append_or_update(
            self._ptr,
            ctypes.c_int64(int(timestamp)),
            ctypes.c_double(float(open_)),
            ctypes.c_double(float(high)),
            ctypes.c_double(float(low)),
            ctypes.c_double(float(close)),
            ctypes.c_double(float(volume)),
        )
        return res == 0

    def get_latest_candles(self, count: int, out_array: np.ndarray) -> int:
        """Copies directly into a NumPy structured array with CANDLE_DTYPE."""
        if not self._ptr or count <= 0 or len(out_array) == 0:
            return 0
        read_count = self._lib.monika_ring_buffer_get_latest_candles(
            self._ptr,
            ctypes.c_size_t(count),
            ctypes.c_void_p(out_array.ctypes.data),
            ctypes.c_size_t(len(out_array)),
        )
        return int(read_count)

    def get_latest_arrays(self, count: int) -> Optional[dict[str, np.ndarray]]:
        """Copies latest candles directly into contiguous 1D column arrays."""
        if not self._ptr:
            return None
        max_out = min(max(int(count), 0), self.size())
        if max_out == 0:
            return {
                "timestamp": np.empty(0, dtype=np.int64),
                "open": np.empty(0, dtype=np.float64),
                "high": np.empty(0, dtype=np.float64),
                "low": np.empty(0, dtype=np.float64),
                "close": np.empty(0, dtype=np.float64),
                "volume": np.empty(0, dtype=np.float64),
            }
        out_ts = np.empty(max_out, dtype=np.int64)
        out_o = np.empty(max_out, dtype=np.float64)
        out_h = np.empty(max_out, dtype=np.float64)
        out_l = np.empty(max_out, dtype=np.float64)
        out_c = np.empty(max_out, dtype=np.float64)
        out_v = np.empty(max_out, dtype=np.float64)
        actual = int(
            self._lib.monika_ring_buffer_get_latest_arrays(
                self._ptr,
                ctypes.c_size_t(max_out),
                out_ts.ctypes.data_as(_I64_P),
                out_o.ctypes.data_as(_F64_P),
                out_h.ctypes.data_as(_F64_P),
                out_l.ctypes.data_as(_F64_P),
                out_c.ctypes.data_as(_F64_P),
                out_v.ctypes.data_as(_F64_P),
                ctypes.c_size_t(max_out),
            )
        )
        return {
            "timestamp": out_ts[:actual],
            "open": out_o[:actual],
            "high": out_h[:actual],
            "low": out_l[:actual],
            "close": out_c[:actual],
            "volume": out_v[:actual],
        }


def create_native_ring_buffer(capacity: int) -> Optional[NativeRingBufferHandle]:
    """Factory creating an accelerated native ring buffer handle, or None if unavailable."""
    try:
        return NativeRingBufferHandle(capacity)
    except Exception:
        return None


def sim_align_timeframes_i64(
    primary_timestamps: np.ndarray,
    secondary_timestamps: np.ndarray,
) -> Optional[np.ndarray]:
    """
    Monotonic multi-timeframe timestamp alignment for zero-lookahead backtesting.
    For each timestamp in primary, finds the rightmost index in secondary where secondary[k] <= primary[i].
    Returns int64 array of indices, with -1 for times before secondary start.
    """
    n_p = len(primary_timestamps)
    n_s = len(secondary_timestamps)
    if n_p == 0 or n_s == 0:
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_align_timeframes_i64"):
        p_arr = np.ascontiguousarray(primary_timestamps, dtype=np.int64)
        s_arr = np.ascontiguousarray(secondary_timestamps, dtype=np.int64)
        out = np.full(n_p, -1, dtype=np.int64)
        res = lib.monika_sim_align_timeframes_i64(
            p_arr.ctypes.data_as(_I64_P),
            ctypes.c_size_t(n_p),
            s_arr.ctypes.data_as(_I64_P),
            ctypes.c_size_t(n_s),
            out.ctypes.data_as(_I64_P),
        )
        if res == 0:
            return out
        return None

    # Python monotonic two-pointer fallback
    p_arr = np.ascontiguousarray(primary_timestamps, dtype=np.int64)
    s_arr = np.ascontiguousarray(secondary_timestamps, dtype=np.int64)
    out = np.full(n_p, -1, dtype=np.int64)
    sec_idx = 0
    for i in range(n_p):
        p_val = p_arr[i]
        while sec_idx < n_s and s_arr[sec_idx] <= p_val:
            sec_idx += 1
        if sec_idx > 0:
            out[i] = sec_idx - 1
    return out


def sim_performance_summary_f64(returns: np.ndarray) -> Optional[dict[str, Any]]:
    """
    Computes performance summary metrics: win rate, profit factor, max drawdown,
    total pnl %, calmar ratio, mean return, std return, per-trade sharpe.
    """
    n = len(returns)
    if n == 0:
        return None
    r_arr = np.asarray(returns, dtype=np.float64)

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_performance_summary_f64"):
        c_metrics = CPerformanceSummaryMetrics()
        r_arr_c = np.ascontiguousarray(r_arr, dtype=np.float64)
        res = lib.monika_sim_performance_summary_f64(
            r_arr_c.ctypes.data_as(_F64_P),
            ctypes.c_size_t(n),
            ctypes.byref(c_metrics),
        )
        if res == 0:
            return {
                "total_trades": int(c_metrics.total_trades),
                "winning_trades": int(c_metrics.winning_trades),
                "losing_trades": int(c_metrics.losing_trades),
                "win_rate_pct": float(c_metrics.win_rate_pct),
                "profit_factor": float(c_metrics.profit_factor),
                "max_drawdown_pct": float(c_metrics.max_drawdown_pct),
                "total_pnl_pct": float(c_metrics.total_pnl_pct),
                "calmar_ratio": float(c_metrics.calmar_ratio),
                "mean_return": float(c_metrics.mean_return),
                "std_return": float(c_metrics.std_return),
                "per_trade_sharpe": float(c_metrics.per_trade_sharpe),
            }
        return None

    # Python fallback
    if not np.all(np.isfinite(r_arr)):
        return None
    r_arr = np.asarray(returns, dtype=np.float64)
    wins = r_arr[r_arr > 0.0]
    losses = r_arr[r_arr < 0.0]
    total_trades = len(r_arr)
    win_rate_pct = (len(wins) / total_trades) * 100.0
    sum_wins = float(np.sum(wins)) if len(wins) > 0 else 0.0
    sum_losses = float(np.abs(np.sum(losses))) if len(losses) > 0 else 0.0
    profit_factor = (sum_wins / sum_losses) if sum_losses > 1e-9 else (10.0 if sum_wins > 0 else 0.0)

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in r_arr:
        equity = max(0.0, equity * (1.0 + float(r)))
        if equity > peak:
            peak = equity
        dd = ((peak - equity) / peak) * 100.0 if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd

    mean_ret = float(np.mean(r_arr))
    std_ret = float(np.std(r_arr, ddof=1)) if len(r_arr) > 1 else 0.0
    per_trade_sharpe = (mean_ret / std_ret) if std_ret > 0.0 else 0.0
    total_pnl_pct = (equity - 1.0) * 100.0
    calmar_ratio = (total_pnl_pct / max_dd) if max_dd > 0.01 else (10.0 if total_pnl_pct > 0 else 0.0)

    return {
        "total_trades": total_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate_pct": win_rate_pct,
        "profit_factor": profit_factor,
        "max_drawdown_pct": max_dd,
        "total_pnl_pct": total_pnl_pct,
        "calmar_ratio": calmar_ratio,
        "mean_return": mean_ret,
        "std_return": std_ret,
        "per_trade_sharpe": per_trade_sharpe,
    }


def sim_equity_and_drawdown_f64(returns: np.ndarray) -> Optional[tuple[np.ndarray, np.ndarray, float]]:
    """
    Computes compound equity curve, drawdown percentage curve, and maximum drawdown percentage.
    Returns: (equity_array, drawdown_array, max_drawdown_pct)
    """
    n = len(returns)
    if n == 0:
        return None
    r_arr = np.asarray(returns, dtype=np.float64)

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_equity_and_drawdown_f64"):
        r_arr_c = np.ascontiguousarray(r_arr, dtype=np.float64)
        out_equity = np.zeros(n, dtype=np.float64)
        out_drawdown = np.zeros(n, dtype=np.float64)
        max_dd = ctypes.c_double(0.0)

        res = lib.monika_sim_equity_and_drawdown_f64(
            r_arr_c.ctypes.data_as(_F64_P),
            ctypes.c_size_t(n),
            out_equity.ctypes.data_as(_F64_P),
            out_drawdown.ctypes.data_as(_F64_P),
            ctypes.byref(max_dd),
        )
        if res == 0:
            return out_equity, out_drawdown, float(max_dd.value)
        return None

    # Python fallback
    if not np.all(np.isfinite(r_arr)):
        return None
    r_arr = np.asarray(returns, dtype=np.float64)
    out_equity = np.zeros(n, dtype=np.float64)
    out_drawdown = np.zeros(n, dtype=np.float64)
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for i, r in enumerate(r_arr):
        equity = max(0.0, equity * (1.0 + float(r)))
        if equity > peak:
            peak = equity
        dd = ((peak - equity) / peak) * 100.0 if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd
        out_equity[i] = equity
        out_drawdown[i] = dd

    return out_equity, out_drawdown, max_dd


def correlation_rewiring_f64(
    returns: np.ndarray,
    event_window: int,
    calm_window: int,
    min_coverage: float,
    min_peers: int,
) -> Optional[np.ndarray]:
    """Compute causal rolling correlation-rewiring scores in Rust; returns None if unavailable."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_correlation_rewiring_f64"):
        return None
    if (
        returns.ndim != 2
        or returns.shape[0] == 0
        or returns.shape[1] == 0
        or event_window < 1
        or calm_window < 1
        or not math.isfinite(min_coverage)
        or min_coverage < 0.0
        or min_coverage > 1.0
        or min_peers < 0
    ):
        return None

    n_rows, n_cols = returns.shape
    rets_c = np.ascontiguousarray(returns, dtype=np.float64)
    out = np.full((n_rows, n_cols), np.nan, dtype=np.float64)
    res = lib.monika_correlation_rewiring_f64(
        rets_c.ctypes.data_as(_F64_P),
        ctypes.c_size_t(n_rows),
        ctypes.c_size_t(n_cols),
        ctypes.c_size_t(int(event_window)),
        ctypes.c_size_t(int(calm_window)),
        ctypes.c_double(float(min_coverage)),
        ctypes.c_size_t(int(min_peers)),
        out.ctypes.data_as(_F64_P),
    )
    if res != 0:
        return None
    return out


_ffi_loader.register_signature_binder(register_signatures)
