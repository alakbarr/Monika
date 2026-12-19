# ==============================================================================
# File: core/native/_risk_ffi.py
# Description: FFI bindings and fallbacks for position sizing, SL/TP validation,
#              circuit breakers, Monte Carlo ruin stress, and trade simulation.
# ==============================================================================

from __future__ import annotations

import ctypes
import math
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import CSimulatedTradeOutcome

_F64_P = ctypes.POINTER(ctypes.c_double)
_I32_P = ctypes.POINTER(ctypes.c_int32)
_I64_P = ctypes.POINTER(ctypes.c_int64)
_USIZE_P = ctypes.POINTER(ctypes.c_size_t)

_OUTCOME_REASONS: dict[int, str] = {0: "stop_loss", 1: "take_profit", 2: "time_exit"}


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes argtypes and restype for risk and simulation outcome kernels."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    i32_p = ctypes.POINTER(ctypes.c_int32)
    i64_p = ctypes.POINTER(ctypes.c_int64)
    usize_p = ctypes.POINTER(ctypes.c_size_t)
    c_sz = ctypes.c_size_t
    c_f64 = ctypes.c_double
    c_i32 = ctypes.c_int32

    lib.monika_eval_equity_paths_f64.argtypes = [f64_p, c_sz, c_sz, c_f64, c_f64, f64_p, f64_p, usize_p]
    lib.monika_eval_equity_paths_f64.restype = c_i32

    lib.monika_monte_carlo_simulate_f64.argtypes = [
        f64_p,
        c_sz,
        c_sz,
        c_f64,
        c_f64,
        ctypes.c_uint32,
        c_sz,
        ctypes.c_uint64,
        f64_p,
        f64_p,
        usize_p,
    ]
    lib.monika_monte_carlo_simulate_f64.restype = c_i32

    if hasattr(lib, "monika_sim_trade_outcome_f64"):
        sim_out_p = ctypes.POINTER(CSimulatedTradeOutcome)
        lib.monika_sim_trade_outcome_f64.argtypes = [
            c_i32,
            c_f64,
            c_f64,
            c_f64,
            c_f64,
            c_sz,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            i64_p,
            c_sz,
            sim_out_p,
        ]
        lib.monika_sim_trade_outcome_f64.restype = c_i32

    if hasattr(lib, "monika_sim_batch_trade_outcomes_f64"):
        sim_out_p = ctypes.POINTER(CSimulatedTradeOutcome)
        lib.monika_sim_batch_trade_outcomes_f64.argtypes = [
            i32_p,
            usize_p,
            f64_p,
            f64_p,
            f64_p,
            c_sz,
            c_f64,
            c_sz,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            i64_p,
            c_sz,
            sim_out_p,
        ]
        lib.monika_sim_batch_trade_outcomes_f64.restype = c_i32


def _outcome_to_dict(c_outcome: CSimulatedTradeOutcome) -> dict[str, Any]:
    """Convert CSimulatedTradeOutcome struct into standard outcome dictionary."""
    return {
        "exit_price": float(c_outcome.exit_price),
        "exit_reason": _OUTCOME_REASONS.get(c_outcome.exit_reason, "unknown"),
        "bars_held": int(c_outcome.bars_held),
        "exit_timestamp": int(c_outcome.exit_timestamp),
        "r_multiple": float(c_outcome.r_multiple),
        "equity_return": float(c_outcome.equity_return),
        "pnl_pct": float(c_outcome.pnl_pct),
    }


def _valid_mc_bounds(initial_equity: float, ruin_drawdown_pct: float) -> bool:
    return (
        math.isfinite(initial_equity)
        and initial_equity > 0.0
        and math.isfinite(ruin_drawdown_pct)
        and 0.0 <= ruin_drawdown_pct <= 1.0
    )


def _valid_pos_finite_arrays(*arrs: np.ndarray) -> bool:
    return all(bool(np.all(np.isfinite(arr)) and np.all(arr > 0.0)) for arr in arrs)


def eval_equity_paths_f64(
    sampled_matrix: np.ndarray,
    initial_equity: float,
    ruin_drawdown_pct: float,
) -> Optional[tuple[np.ndarray, np.ndarray, int]]:
    """
    Evaluate equity paths, max drawdowns, and ruin occurrences using Rust kernel.
    sampled_matrix shape: (num_simulations, n_trades).
    Returns (max_drawdowns_pct, final_equities, ruin_count).
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if sampled_matrix.ndim != 2:
        return None
    num_simulations, n_trades = sampled_matrix.shape
    if num_simulations == 0 or n_trades == 0 or not _valid_mc_bounds(initial_equity, ruin_drawdown_pct):
        return None

    mat_arr = np.ascontiguousarray(sampled_matrix, dtype=np.float64)

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)

    code = lib.monika_eval_equity_paths_f64(
        mat_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(num_simulations),
        ctypes.c_size_t(n_trades),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        out_max_dds.ctypes.data_as(_F64_P),
        out_final_eqs.ctypes.data_as(_F64_P),
        ctypes.byref(out_ruin_count),
    )
    if code != 0:
        return None

    return out_max_dds, out_final_eqs, int(out_ruin_count.value)


def monte_carlo_simulate_f64(
    returns: np.ndarray,
    num_simulations: int,
    initial_equity: float,
    ruin_drawdown_pct: float,
    mode_code: int = 0,
    block_size: int = 5,
    seed: int = 42,
) -> Optional[tuple[np.ndarray, np.ndarray, int]]:
    """
    Run high-speed Monte Carlo simulations (IID bootstrap or stationary block bootstrap) in Rust.
    Returns (out_max_dds, out_final_eqs, ruin_count) or None if unavailable.
    """
    lib = _ffi_loader._load_library()
    if lib is None:
        return None
    if returns.ndim != 1 or len(returns) == 0 or num_simulations == 0:
        return None
    if not _valid_mc_bounds(initial_equity, ruin_drawdown_pct) or mode_code not in (0, 1, 2) or block_size < 0:
        return None

    ret_arr = np.ascontiguousarray(returns, dtype=np.float64)

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)

    code = lib.monika_monte_carlo_simulate_f64(
        ret_arr.ctypes.data_as(_F64_P),
        ctypes.c_size_t(len(ret_arr)),
        ctypes.c_size_t(num_simulations),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        ctypes.c_uint32(mode_code),
        ctypes.c_size_t(block_size),
        ctypes.c_uint64(seed),
        out_max_dds.ctypes.data_as(_F64_P),
        out_final_eqs.ctypes.data_as(_F64_P),
        ctypes.byref(out_ruin_count),
    )
    if code != 0:
        return None

    return out_max_dds, out_final_eqs, int(out_ruin_count.value)


def sim_trade_outcome_f64(
    direction: int,
    entry_price: float,
    sl: float,
    tp: float,
    future_opens: np.ndarray,
    future_highs: np.ndarray,
    future_lows: np.ndarray,
    future_closes: np.ndarray,
    future_timestamps: np.ndarray,
    slippage_cost: float = 0.0,
    max_hold_bars: int = 0,
) -> Optional[dict[str, Any]]:
    """
    Simulates zero-lookahead forward intra-bar trade outcome.
    Direction: 1 for Buy, -1 for Sell.
    Returns dict containing: exit_price, exit_reason, bars_held, exit_timestamp,
    r_multiple, equity_return, pnl_pct.
    """
    n = len(future_opens)
    if (
        n == 0
        or len(future_highs) != n
        or len(future_lows) != n
        or len(future_closes) != n
        or len(future_timestamps) != n
        or direction not in (1, -1)
        or not math.isfinite(entry_price)
        or entry_price <= 0.0
        or not math.isfinite(sl)
        or sl <= 0.0
        or not math.isfinite(tp)
        or tp <= 0.0
        or not math.isfinite(slippage_cost)
        or slippage_cost < 0.0
        or max_hold_bars < 0
    ):
        return None

    o_arr = np.ascontiguousarray(future_opens, dtype=np.float64)
    h_arr = np.ascontiguousarray(future_highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(future_lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(future_closes, dtype=np.float64)
    t_arr = np.ascontiguousarray(future_timestamps, dtype=np.int64)

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_trade_outcome_f64"):
        c_outcome = CSimulatedTradeOutcome()

        res = lib.monika_sim_trade_outcome_f64(
            ctypes.c_int32(int(direction)),
            ctypes.c_double(float(entry_price)),
            ctypes.c_double(float(sl)),
            ctypes.c_double(float(tp)),
            ctypes.c_double(float(slippage_cost)),
            ctypes.c_size_t(int(max_hold_bars)),
            o_arr.ctypes.data_as(_F64_P),
            h_arr.ctypes.data_as(_F64_P),
            l_arr.ctypes.data_as(_F64_P),
            c_arr.ctypes.data_as(_F64_P),
            t_arr.ctypes.data_as(_I64_P),
            ctypes.c_size_t(n),
            ctypes.byref(c_outcome),
        )
        if res == 0:
            return _outcome_to_dict(c_outcome)
        return None

    # Pure Python fallback
    if not _valid_pos_finite_arrays(o_arr, h_arr, l_arr, c_arr):
        return None
    return _sim_trade_outcome_py(
        direction=direction,
        entry_price=entry_price,
        sl=sl,
        tp=tp,
        future_opens=o_arr,
        future_highs=h_arr,
        future_lows=l_arr,
        future_closes=c_arr,
        future_timestamps=t_arr,
        slippage_cost=slippage_cost,
        max_hold_bars=max_hold_bars,
    )


def _sim_trade_outcome_py(
    direction: int,
    entry_price: float,
    sl: float,
    tp: float,
    future_opens: np.ndarray,
    future_highs: np.ndarray,
    future_lows: np.ndarray,
    future_closes: np.ndarray,
    future_timestamps: np.ndarray,
    slippage_cost: float,
    max_hold_bars: int,
) -> dict[str, Any]:
    """Pure Python forward intra-bar simulator matching Rust trade_outcome.rs."""
    n = len(future_opens)
    max_bars = min(max_hold_bars, n) if max_hold_bars > 0 else n
    exit_price = entry_price
    exit_reason = "time_exit"
    exit_time = int(future_timestamps[0])
    bars_held = 0

    for idx in range(max_bars):
        f_open = float(future_opens[idx])
        f_high = float(future_highs[idx])
        f_low = float(future_lows[idx])
        bars_held += 1
        exit_time = int(future_timestamps[idx])

        if direction == 1:
            if f_open <= sl:
                exit_price = f_open - slippage_cost
                exit_reason = "stop_loss"
                break
            if f_low <= sl and f_high >= tp:
                exit_price = sl - slippage_cost
                exit_reason = "stop_loss"
                break
            elif f_low <= sl:
                exit_price = sl - slippage_cost
                exit_reason = "stop_loss"
                break
            elif f_high >= tp:
                exit_price = tp
                exit_reason = "take_profit"
                break
        else:
            if f_open >= sl:
                exit_price = f_open + slippage_cost
                exit_reason = "stop_loss"
                break
            if f_high >= sl and f_low <= tp:
                exit_price = sl + slippage_cost
                exit_reason = "stop_loss"
                break
            elif f_high >= sl:
                exit_price = sl + slippage_cost
                exit_reason = "stop_loss"
                break
            elif f_low <= tp:
                exit_price = tp
                exit_reason = "take_profit"
                break

        if idx == max_bars - 1:
            exit_price = float(future_closes[idx])
            exit_reason = "time_exit"

    price_diff = (exit_price - entry_price) if direction == 1 else (entry_price - exit_price)
    risk_dist = abs(entry_price - sl)
    r_multiple = (
        (price_diff / risk_dist)
        if risk_dist > 1e-7
        else ((price_diff / entry_price) * 100.0 if entry_price > 0 else 0.0)
    )
    equity_return = r_multiple * 0.01
    pnl_pct = r_multiple * 1.0

    return {
        "exit_price": exit_price,
        "exit_reason": exit_reason,
        "bars_held": bars_held,
        "exit_timestamp": exit_time,
        "r_multiple": r_multiple,
        "equity_return": equity_return,
        "pnl_pct": pnl_pct,
    }


def sim_batch_trade_outcomes_f64(
    directions: Sequence[int] | np.ndarray,
    signal_bar_indices: Sequence[int] | np.ndarray,
    entry_prices: Sequence[float] | np.ndarray,
    sls: Sequence[float] | np.ndarray,
    tps: Sequence[float] | np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    timestamps: np.ndarray,
    slippage_cost: float = 0.0,
    max_hold_bars: int = 0,
) -> Optional[list[dict[str, Any]]]:
    """
    Batch zero-lookahead forward intra-bar trade outcome simulation across one OHLCV series.
    Returns list of outcome dicts aligned to input trade arrays, or None if inputs are invalid.
    """
    m = len(directions)
    n = len(opens)
    if (
        m == 0
        or n == 0
        or len(signal_bar_indices) != m
        or len(entry_prices) != m
        or len(sls) != m
        or len(tps) != m
        or len(highs) != n
        or len(lows) != n
        or len(closes) != n
        or len(timestamps) != n
        or not math.isfinite(slippage_cost)
        or slippage_cost < 0.0
        or max_hold_bars < 0
    ):
        return None

    sig_np = np.asarray(signal_bar_indices)
    if np.any(sig_np < 0):
        return None

    dir_arr = np.ascontiguousarray(directions, dtype=np.int32)
    sig_arr = np.ascontiguousarray(sig_np, dtype=np.uintp)
    ep_arr = np.ascontiguousarray(entry_prices, dtype=np.float64)
    sl_arr = np.ascontiguousarray(sls, dtype=np.float64)
    tp_arr = np.ascontiguousarray(tps, dtype=np.float64)
    o_arr = np.ascontiguousarray(opens, dtype=np.float64)
    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    t_arr = np.ascontiguousarray(timestamps, dtype=np.int64)

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_batch_trade_outcomes_f64"):
        out_buf = (CSimulatedTradeOutcome * m)()
        res = lib.monika_sim_batch_trade_outcomes_f64(
            dir_arr.ctypes.data_as(_I32_P),
            sig_arr.ctypes.data_as(_USIZE_P),
            ep_arr.ctypes.data_as(_F64_P),
            sl_arr.ctypes.data_as(_F64_P),
            tp_arr.ctypes.data_as(_F64_P),
            ctypes.c_size_t(m),
            ctypes.c_double(float(slippage_cost)),
            ctypes.c_size_t(int(max_hold_bars)),
            o_arr.ctypes.data_as(_F64_P),
            h_arr.ctypes.data_as(_F64_P),
            l_arr.ctypes.data_as(_F64_P),
            c_arr.ctypes.data_as(_F64_P),
            t_arr.ctypes.data_as(_I64_P),
            ctypes.c_size_t(n),
            out_buf,
        )
        if res == 0:
            return [_outcome_to_dict(out_buf[k]) for k in range(m)]
        return None

    # Pure Python fallback
    if np.any((dir_arr != 1) & (dir_arr != -1)) or not _valid_pos_finite_arrays(
        ep_arr, sl_arr, tp_arr, o_arr, h_arr, l_arr, c_arr
    ):
        return None
    outcomes: list[dict[str, Any]] = []
    for k in range(m):
        exec_start = int(sig_arr[k]) + 1
        if exec_start >= n:
            outcomes.append(
                {
                    "exit_price": 0.0,
                    "exit_reason": "time_exit",
                    "bars_held": 0,
                    "exit_timestamp": 0,
                    "r_multiple": 0.0,
                    "equity_return": 0.0,
                    "pnl_pct": 0.0,
                }
            )
            continue
        outcomes.append(
            _sim_trade_outcome_py(
                direction=int(dir_arr[k]),
                entry_price=float(ep_arr[k]),
                sl=float(sl_arr[k]),
                tp=float(tp_arr[k]),
                future_opens=o_arr[exec_start:],
                future_highs=h_arr[exec_start:],
                future_lows=l_arr[exec_start:],
                future_closes=c_arr[exec_start:],
                future_timestamps=t_arr[exec_start:],
                slippage_cost=slippage_cost,
                max_hold_bars=max_hold_bars,
            )
        )
    return outcomes


_ffi_loader.register_signature_binder(register_signatures)
