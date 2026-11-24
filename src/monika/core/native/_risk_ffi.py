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
from monika.core.native._ffi_loader import CCircuitBreakerStatus, CSimulatedTradeOutcome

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

    if hasattr(lib, "monika_risk_round_lot_down_f64"):
        lib.monika_risk_round_lot_down_f64.argtypes = [c_f64, c_f64]
        lib.monika_risk_round_lot_down_f64.restype = c_f64

    if hasattr(lib, "monika_risk_calculate_lots_f64"):
        lib.monika_risk_calculate_lots_f64.argtypes = [c_f64, c_f64, c_f64, c_f64, c_f64, c_f64, c_f64, f64_p]
        lib.monika_risk_calculate_lots_f64.restype = c_i32

    if hasattr(lib, "monika_risk_validate_sl_tp_f64"):
        lib.monika_risk_validate_sl_tp_f64.argtypes = [c_i32, c_f64, c_f64, c_f64, c_f64, f64_p, f64_p, f64_p]
        lib.monika_risk_validate_sl_tp_f64.restype = c_i32

    if hasattr(lib, "monika_risk_drawdown_breaker_f64"):
        lib.monika_risk_drawdown_breaker_f64.argtypes = [
            c_f64,
            c_f64,
            c_f64,
            c_f64,
            c_f64,
            ctypes.POINTER(CCircuitBreakerStatus),
        ]
        lib.monika_risk_drawdown_breaker_f64.restype = c_i32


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
    if not np.all(np.isfinite(mat_arr)):
        return None

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)
    f64_p = ctypes.POINTER(ctypes.c_double)

    code = lib.monika_eval_equity_paths_f64(
        mat_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(num_simulations),
        ctypes.c_size_t(n_trades),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        out_max_dds.ctypes.data_as(f64_p),
        out_final_eqs.ctypes.data_as(f64_p),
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
    if not np.all(np.isfinite(ret_arr)):
        return None

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)
    f64_p = ctypes.POINTER(ctypes.c_double)

    code = lib.monika_monte_carlo_simulate_f64(
        ret_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(len(ret_arr)),
        ctypes.c_size_t(num_simulations),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        ctypes.c_uint32(mode_code),
        ctypes.c_size_t(block_size),
        ctypes.c_uint64(seed),
        out_max_dds.ctypes.data_as(f64_p),
        out_final_eqs.ctypes.data_as(f64_p),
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
    if not _valid_pos_finite_arrays(o_arr, h_arr, l_arr, c_arr):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_trade_outcome_f64"):
        f64_p = ctypes.POINTER(ctypes.c_double)
        i64_p = ctypes.POINTER(ctypes.c_int64)
        c_outcome = CSimulatedTradeOutcome()

        res = lib.monika_sim_trade_outcome_f64(
            ctypes.c_int32(int(direction)),
            ctypes.c_double(float(entry_price)),
            ctypes.c_double(float(sl)),
            ctypes.c_double(float(tp)),
            ctypes.c_double(float(slippage_cost)),
            ctypes.c_size_t(int(max_hold_bars)),
            o_arr.ctypes.data_as(f64_p),
            h_arr.ctypes.data_as(f64_p),
            l_arr.ctypes.data_as(f64_p),
            c_arr.ctypes.data_as(f64_p),
            t_arr.ctypes.data_as(i64_p),
            ctypes.c_size_t(n),
            ctypes.byref(c_outcome),
        )
        if res == 0:
            return _outcome_to_dict(c_outcome)
        return None

    # Pure Python fallback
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
    if np.any((dir_arr != 1) & (dir_arr != -1)) or not _valid_pos_finite_arrays(
        ep_arr, sl_arr, tp_arr, o_arr, h_arr, l_arr, c_arr
    ):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_sim_batch_trade_outcomes_f64"):
        i32_p = ctypes.POINTER(ctypes.c_int32)
        usize_p = ctypes.POINTER(ctypes.c_size_t)
        f64_p = ctypes.POINTER(ctypes.c_double)
        i64_p = ctypes.POINTER(ctypes.c_int64)
        out_buf = (CSimulatedTradeOutcome * m)()
        res = lib.monika_sim_batch_trade_outcomes_f64(
            dir_arr.ctypes.data_as(i32_p),
            sig_arr.ctypes.data_as(usize_p),
            ep_arr.ctypes.data_as(f64_p),
            sl_arr.ctypes.data_as(f64_p),
            tp_arr.ctypes.data_as(f64_p),
            ctypes.c_size_t(m),
            ctypes.c_double(float(slippage_cost)),
            ctypes.c_size_t(int(max_hold_bars)),
            o_arr.ctypes.data_as(f64_p),
            h_arr.ctypes.data_as(f64_p),
            l_arr.ctypes.data_as(f64_p),
            c_arr.ctypes.data_as(f64_p),
            t_arr.ctypes.data_as(i64_p),
            ctypes.c_size_t(n),
            out_buf,
        )
        if res == 0:
            return [_outcome_to_dict(out_buf[k]) for k in range(m)]
        return None

    # Pure Python fallback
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


def risk_round_lot_down_f64(raw: float, step: float) -> float:
    """
    Rounds lot size down to the nearest lot_step (fail closed, never round up).
    Returns 0.0 if raw or step is non-positive, NaN, or Inf.
    """
    if (
        raw is None
        or step is None
        or math.isnan(raw)
        or math.isinf(raw)
        or math.isnan(step)
        or math.isinf(step)
        or step <= 0.0
        or raw <= 0.0
    ):
        return 0.0

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_risk_round_lot_down_f64"):
        return float(lib.monika_risk_round_lot_down_f64(ctypes.c_double(float(raw)), ctypes.c_double(float(step))))

    # Python fallback matching Rust sizing.rs
    ratio = raw / step
    steps = math.floor(ratio + 1e-12)
    if steps <= 0:
        return 0.0
    scale = 1e8
    quantized = round((steps * step) * scale) / scale
    if quantized > raw + 1e-12 and steps >= 1:
        quantized = round(((steps - 1) * step) * scale) / scale
    return max(quantized, 0.0)


def risk_calculate_lots_f64(
    equity: float,
    risk_pct: float,
    sl_distance_pips: float,
    pip_val_per_lot: float,
    lot_step: float,
    min_lot: float,
    max_lot: float = 0.0,
) -> Optional[float]:
    """
    Calculates quantized lot size adhering to risk budget and broker lot boundaries.
    Returns quantized lot size, or None if inputs are invalid/fail closed.
    """
    if (
        equity is None
        or risk_pct is None
        or sl_distance_pips is None
        or pip_val_per_lot is None
        or lot_step is None
        or min_lot is None
        or max_lot is None
        or not math.isfinite(equity)
        or not math.isfinite(risk_pct)
        or not math.isfinite(sl_distance_pips)
        or not math.isfinite(pip_val_per_lot)
        or not math.isfinite(lot_step)
        or not math.isfinite(min_lot)
        or not math.isfinite(max_lot)
        or equity <= 0.0
        or risk_pct <= 0.0
        or sl_distance_pips <= 0.0
        or pip_val_per_lot <= 0.0
        or lot_step <= 0.0
        or min_lot < 0.0
        or max_lot < 0.0
    ):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_risk_calculate_lots_f64"):
        out_lots = ctypes.c_double(0.0)
        res = lib.monika_risk_calculate_lots_f64(
            ctypes.c_double(float(equity)),
            ctypes.c_double(float(risk_pct)),
            ctypes.c_double(float(sl_distance_pips)),
            ctypes.c_double(float(pip_val_per_lot)),
            ctypes.c_double(float(lot_step)),
            ctypes.c_double(float(min_lot)),
            ctypes.c_double(float(max_lot)),
            ctypes.byref(out_lots),
        )
        if res == 0:
            return float(out_lots.value)
        _ffi_loader.logger.warning(f"monika_risk_calculate_lots_f64 returned error code {res}; failing closed.")
        return None

    # Python fallback matching Rust sizing.rs
    risk_amount = equity * (risk_pct / 100.0)
    denom = sl_distance_pips * pip_val_per_lot
    if not math.isfinite(denom) or denom <= 0.0:
        return None
    raw = risk_amount / denom
    if not math.isfinite(raw):
        return None
    rounded = risk_round_lot_down_f64(raw, lot_step)
    if max_lot > 0.0 and rounded > max_lot:
        rounded = risk_round_lot_down_f64(max_lot, lot_step)
    if rounded < min_lot:
        return 0.0
    return rounded


def risk_validate_sl_tp_f64(
    direction: int,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    pip_size: float,
) -> Optional[tuple[float, float, float]]:
    """
    Validates SL/TP against entry price.
    Returns (sl_dist_price, sl_dist_pips, rr_ratio) or None if invalid.
    """
    if (
        not math.isfinite(entry_price)
        or not math.isfinite(stop_loss)
        or not math.isfinite(take_profit)
        or not math.isfinite(pip_size)
        or entry_price <= 0.0
        or stop_loss <= 0.0
        or take_profit < 0.0
        or pip_size <= 0.0
    ):
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_risk_validate_sl_tp_f64"):
        sl_price = ctypes.c_double(0.0)
        sl_pips = ctypes.c_double(0.0)
        rr = ctypes.c_double(0.0)
        res = lib.monika_risk_validate_sl_tp_f64(
            ctypes.c_int32(int(direction)),
            ctypes.c_double(float(entry_price)),
            ctypes.c_double(float(stop_loss)),
            ctypes.c_double(float(take_profit)),
            ctypes.c_double(float(pip_size)),
            ctypes.byref(sl_price),
            ctypes.byref(sl_pips),
            ctypes.byref(rr),
        )
        if res == 0:
            return float(sl_price.value), float(sl_pips.value), float(rr.value)
        _ffi_loader.logger.warning(f"monika_risk_validate_sl_tp_f64 returned error code {res}; failing closed.")
        return None

    # Python fallback
    if direction == 1:
        if stop_loss >= entry_price:
            return None
        if take_profit > 0.0 and take_profit <= entry_price:
            return None
    elif direction == -1:
        if stop_loss <= entry_price:
            return None
        if take_profit > 0.0 and take_profit >= entry_price:
            return None
    else:
        return None

    sl_dist_price = abs(entry_price - stop_loss)
    sl_dist_pips = sl_dist_price / pip_size
    rr_ratio = abs(take_profit - entry_price) / sl_dist_price if take_profit > 0.0 and sl_dist_price > 1e-9 else 0.0
    return sl_dist_price, sl_dist_pips, rr_ratio


def risk_drawdown_breaker_f64(
    current_equity: float,
    peak_equity: float,
    daily_start_equity: float,
    max_drawdown_pct: float,
    daily_loss_limit_pct: float,
) -> Optional[dict[str, Any]]:
    """
    Evaluates real-time drawdown against peak and daily starting equity.
    Returns status dict or fails closed if equity readings are corrupted.
    """
    if (
        current_equity is None
        or peak_equity is None
        or daily_start_equity is None
        or max_drawdown_pct is None
        or daily_loss_limit_pct is None
        or not math.isfinite(current_equity)
        or not math.isfinite(peak_equity)
        or not math.isfinite(daily_start_equity)
        or not math.isfinite(max_drawdown_pct)
        or not math.isfinite(daily_loss_limit_pct)
        or current_equity <= 0.0
        or peak_equity <= 0.0
        or daily_start_equity <= 0.0
        or max_drawdown_pct <= 0.0
        or daily_loss_limit_pct <= 0.0
    ):
        return {
            "is_breached": True,
            "breach_reason": "invalid_state",
            "current_drawdown_pct": 100.0,
            "daily_drawdown_pct": 100.0,
        }

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_risk_drawdown_breaker_f64"):
        c_status = CCircuitBreakerStatus()
        res = lib.monika_risk_drawdown_breaker_f64(
            ctypes.c_double(float(current_equity)),
            ctypes.c_double(float(peak_equity)),
            ctypes.c_double(float(daily_start_equity)),
            ctypes.c_double(float(max_drawdown_pct)),
            ctypes.c_double(float(daily_loss_limit_pct)),
            ctypes.byref(c_status),
        )
        if res == 0:
            reasons = {0: "none", 1: "max_drawdown", 2: "daily_loss_limit", 3: "both", 4: "invalid_state"}
            return {
                "is_breached": bool(c_status.is_breached != 0),
                "breach_reason": reasons.get(c_status.breach_reason, "unknown"),
                "current_drawdown_pct": float(c_status.current_drawdown_pct),
                "daily_drawdown_pct": float(c_status.daily_drawdown_pct),
            }
        return {
            "is_breached": True,
            "breach_reason": "invalid_state",
            "current_drawdown_pct": 100.0,
            "daily_drawdown_pct": 100.0,
        }

    # Python fallback
    effective_peak = max(peak_equity, current_equity)
    current_dd_pct = ((effective_peak - current_equity) / effective_peak) * 100.0
    daily_dd_pct = (
        ((daily_start_equity - current_equity) / daily_start_equity) * 100.0
        if current_equity < daily_start_equity
        else 0.0
    )

    is_breached = False
    reasons_list: list[str] = []
    if current_dd_pct >= max_drawdown_pct:
        is_breached = True
        reasons_list.append("max_drawdown")
    if daily_dd_pct >= daily_loss_limit_pct:
        is_breached = True
        reasons_list.append("daily_loss_limit")

    reason_str = "both" if len(reasons_list) == 2 else (reasons_list[0] if reasons_list else "none")
    return {
        "is_breached": is_breached,
        "breach_reason": reason_str,
        "current_drawdown_pct": current_dd_pct,
        "daily_drawdown_pct": daily_dd_pct,
    }
