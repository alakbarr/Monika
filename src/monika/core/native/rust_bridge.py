# ==============================================================================
# File: core/native/rust_bridge.py
# Description: High-performance C-ABI bridge to compiled Rust kernels (monika_core_rs).
# ==============================================================================

from __future__ import annotations

import ctypes
import hashlib
import logging
import math
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

logger = logging.getLogger("TradingAgent.RustBridge")

_LIB_INSTANCE: Optional[ctypes.CDLL] = None
_LIB_INITIALIZED: bool = False
_LIB_LOAD_LOCK = threading.RLock()


def _get_shared_lib_path() -> Optional[Path]:
    """Locate the platform-specific compiled monika_core_rs shared library, building offline if needed."""
    if sys.platform.startswith("win"):
        lib_filename = "monika_core_rs.dll"
    elif sys.platform.startswith("darwin"):
        lib_filename = "libmonika_core_rs.dylib"
    else:
        lib_filename = "libmonika_core_rs.so"

    env_override = os.environ.get("MONIKA_RUST_LIB_PATH", "").strip()
    if env_override:
        override_path = Path(env_override)
        if override_path.is_file():
            return override_path
        if override_path.is_dir() and (override_path / lib_filename).is_file():
            return override_path / lib_filename

    crate_dir = Path(__file__).resolve().parent / "monika_core_rs"
    base_dir = crate_dir / "target" / "release"
    candidates = [base_dir / lib_filename]

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    # On-demand offline build if cargo is installed and binary is not yet compiled
    if (
        (crate_dir / "Cargo.toml").is_file()
        and os.environ.get("MONIKA_DISABLE_RUST_BUILD", "").strip().lower() not in ("1", "true", "yes")
        and shutil.which("cargo") is not None
    ):
        try:
            import subprocess

            subprocess.run(
                ["cargo", "build", "--release", "--offline"],
                cwd=str(crate_dir),
                timeout=30,
                capture_output=True,
                check=False,
            )
            for candidate in candidates:
                if candidate.is_file():
                    return candidate
        except Exception as build_err:
            logger.debug(f"[RustBridge] On-demand cargo build skipped: {build_err}")

    return None


class CSimulatedTradeOutcome(ctypes.Structure):
    _fields_ = [
        ("exit_price", ctypes.c_double),
        ("exit_reason", ctypes.c_int32),  # 0=SL, 1=TP, 2=TimeExit
        ("bars_held", ctypes.c_int32),
        ("exit_timestamp", ctypes.c_int64),
        ("r_multiple", ctypes.c_double),
        ("equity_return", ctypes.c_double),
        ("pnl_pct", ctypes.c_double),
    ]


class CPerformanceSummaryMetrics(ctypes.Structure):
    _fields_ = [
        ("total_trades", ctypes.c_int32),
        ("winning_trades", ctypes.c_int32),
        ("losing_trades", ctypes.c_int32),
        ("win_rate_pct", ctypes.c_double),
        ("profit_factor", ctypes.c_double),
        ("max_drawdown_pct", ctypes.c_double),
        ("total_pnl_pct", ctypes.c_double),
        ("calmar_ratio", ctypes.c_double),
        ("mean_return", ctypes.c_double),
        ("std_return", ctypes.c_double),
        ("per_trade_sharpe", ctypes.c_double),
    ]


class CCircuitBreakerStatus(ctypes.Structure):
    _fields_ = [
        ("is_breached", ctypes.c_int32),
        ("breach_reason", ctypes.c_int32),
        ("current_drawdown_pct", ctypes.c_double),
        ("daily_drawdown_pct", ctypes.c_double),
    ]


def _load_library() -> Optional[ctypes.CDLL]:
    """
    Load the native library with shadow copying on Windows to prevent file-locking.
    Returns ctypes.CDLL handle or None if unavailable or disabled.
    """
    if os.environ.get("MONIKA_DISABLE_RUST_ACCEL", "").strip().lower() in ("1", "true", "yes"):
        logger.debug("[RustBridge] Native Rust accelerator explicitly disabled via MONIKA_DISABLE_RUST_ACCEL.")
        return None

    with _LIB_LOAD_LOCK:
        if _LIB_INITIALIZED:
            return _LIB_INSTANCE
        return _load_library_unlocked()


def _load_library_unlocked() -> Optional[ctypes.CDLL]:
    """Perform shadow copy verification and bind ctypes C-ABI signatures under _LIB_LOAD_LOCK."""
    global _LIB_INSTANCE, _LIB_INITIALIZED
    lib_path = _get_shared_lib_path()
    if lib_path is None:
        logger.debug("[RustBridge] Native Rust shared library not found in target/release.")
        _LIB_INITIALIZED = True
        return None

    try:
        load_path = lib_path
        if sys.platform.startswith("win"):
            # Compute full SHA-256 digest of original binary and verify existing shadow copy
            data = lib_path.read_bytes()
            full_sha = hashlib.sha256(data).hexdigest()
            shadow_path = Path(tempfile.gettempdir()) / f"monika_core_rs_{full_sha[:24]}.dll"
            needs_copy = not shadow_path.is_file() or shadow_path.stat().st_size != len(data)
            if not needs_copy:
                existing_sha = hashlib.sha256(shadow_path.read_bytes()).hexdigest()
                needs_copy = existing_sha != full_sha
            if needs_copy:
                fd, tmp_name = tempfile.mkstemp(prefix="monika_core_rs_", suffix=".tmp")
                try:
                    os.close(fd)
                    Path(tmp_name).write_bytes(data)
                    os.replace(tmp_name, shadow_path)
                finally:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
            load_path = shadow_path

        lib = ctypes.CDLL(str(load_path))

        # Setup ctypes function signatures
        f64_p = ctypes.POINTER(ctypes.c_double)
        u8_p = ctypes.POINTER(ctypes.c_uint8)
        usize_p = ctypes.POINTER(ctypes.c_size_t)

        # 1. monika_vpin_fractional_f64
        lib.monika_vpin_fractional_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_size_t,
        ]
        lib.monika_vpin_fractional_f64.restype = ctypes.c_double

        # 2. monika_kyle_lambda_ols_f64
        lib.monika_kyle_lambda_ols_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_kyle_lambda_ols_f64.restype = ctypes.c_int32

        # 3. monika_tick_rule_cvd_f64
        lib.monika_tick_rule_cvd_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_tick_rule_cvd_f64.restype = ctypes.c_int32

        # 4. monika_find_swings_f64
        lib.monika_find_swings_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            u8_p,
            u8_p,
        ]
        lib.monika_find_swings_f64.restype = ctypes.c_int32

        # 5. monika_find_swing_pivots_f64
        lib.monika_find_swing_pivots_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            usize_p,
            u8_p,
            f64_p,
        ]
        lib.monika_find_swing_pivots_f64.restype = ctypes.c_ssize_t

        # 6. monika_eval_equity_paths_f64
        lib.monika_eval_equity_paths_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            f64_p,
            f64_p,
            usize_p,
        ]
        lib.monika_eval_equity_paths_f64.restype = ctypes.c_int32

        # 7. monika_monte_carlo_simulate_f64
        lib.monika_monte_carlo_simulate_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_uint32,
            ctypes.c_size_t,
            ctypes.c_uint64,
            f64_p,
            f64_p,
            usize_p,
        ]
        lib.monika_monte_carlo_simulate_f64.restype = ctypes.c_int32

        # 8. monika_cscv_pbo_from_chunks_f64
        lib.monika_cscv_pbo_from_chunks_f64.argtypes = [
            f64_p,
            f64_p,
            usize_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            usize_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_cscv_pbo_from_chunks_f64.restype = ctypes.c_ssize_t

        # 9. monika_ts_rank_f64
        lib.monika_ts_rank_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_ts_rank_f64.restype = ctypes.c_int32

        # 10. monika_decay_linear_f64
        lib.monika_decay_linear_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_decay_linear_f64.restype = ctypes.c_int32

        # 11. monika_rolling_corr_f64
        lib.monika_rolling_corr_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_rolling_corr_f64.restype = ctypes.c_int32

        # 12. monika_sma_f64
        lib.monika_sma_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_sma_f64.restype = ctypes.c_int32

        # 13. monika_ema_f64
        lib.monika_ema_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_ema_f64.restype = ctypes.c_int32

        # 14. monika_rsi_f64
        lib.monika_rsi_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_rsi_f64.restype = ctypes.c_int32

        # 15. monika_atr_f64
        lib.monika_atr_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_atr_f64.restype = ctypes.c_int32

        # 16. monika_bollinger_bands_f64
        lib.monika_bollinger_bands_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            f64_p,
            f64_p,
            f64_p,
        ]
        lib.monika_bollinger_bands_f64.restype = ctypes.c_int32

        # 17. monika_find_fvg_f64
        lib.monika_find_fvg_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_double,
            usize_p,
            u8_p,
            f64_p,
            f64_p,
            ctypes.POINTER(ctypes.c_ssize_t),
        ]
        lib.monika_find_fvg_f64.restype = ctypes.c_ssize_t

        # 18. monika_yang_zhang_f64
        lib.monika_yang_zhang_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_yang_zhang_f64.restype = ctypes.c_int32

        # 19. monika_stochastic_f64
        lib.monika_stochastic_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
            f64_p,
        ]
        lib.monika_stochastic_f64.restype = ctypes.c_int32

        # 20. monika_macd_f64
        lib.monika_macd_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
            f64_p,
            f64_p,
        ]
        lib.monika_macd_f64.restype = ctypes.c_int32

        # 21. monika_ts_argmax_f64
        lib.monika_ts_argmax_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_ts_argmax_f64.restype = ctypes.c_int32

        # 22. monika_ts_argmin_f64
        lib.monika_ts_argmin_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_ts_argmin_f64.restype = ctypes.c_int32

        # 23. monika_donchian_f64
        lib.monika_donchian_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
            f64_p,
            f64_p,
        ]
        lib.monika_donchian_f64.restype = ctypes.c_int32

        # 24. monika_supertrend_f64
        lib.monika_supertrend_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            f64_p,
            ctypes.POINTER(ctypes.c_int32),
        ]
        lib.monika_supertrend_f64.restype = ctypes.c_int32

        # 25. monika_find_order_blocks_f64 & monika_find_order_blocks_causal_f64
        lib.monika_find_order_blocks_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_double,
            usize_p,
            u8_p,
            f64_p,
            f64_p,
            usize_p,
            ctypes.POINTER(ctypes.c_ssize_t),
        ]
        lib.monika_find_order_blocks_f64.restype = ctypes.c_ssize_t

        lib.monika_find_order_blocks_causal_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            f64_p,
            usize_p,
            u8_p,
            f64_p,
            f64_p,
            usize_p,
            ctypes.POINTER(ctypes.c_ssize_t),
        ]
        lib.monika_find_order_blocks_causal_f64.restype = ctypes.c_ssize_t

        # 26. monika_find_sr_zones_f64
        lib.monika_find_sr_zones_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_size_t,
            f64_p,
            f64_p,
            usize_p,
            f64_p,
        ]
        lib.monika_find_sr_zones_f64.restype = ctypes.c_ssize_t

        # 27. monika_detect_structure_breaks_f64
        lib.monika_detect_structure_breaks_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            usize_p,
            f64_p,
            u8_p,
            ctypes.c_size_t,
            usize_p,
            u8_p,
            u8_p,
            f64_p,
        ]
        lib.monika_detect_structure_breaks_f64.restype = ctypes.c_ssize_t

        # 28. monika_find_wick_fvg_f64
        lib.monika_find_wick_fvg_f64.argtypes = [
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_double,
            usize_p,
            u8_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
        ]
        lib.monika_find_wick_fvg_f64.restype = ctypes.c_ssize_t

        # 29. monika_dtw_distance_f64
        lib.monika_dtw_distance_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_dtw_distance_f64.restype = ctypes.c_int32

        # 30. monika_adx_f64
        lib.monika_adx_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
            f64_p,
            f64_p,
        ]
        lib.monika_adx_f64.restype = ctypes.c_int32

        # 31. monika_solve_risk_parity_f64
        lib.monika_solve_risk_parity_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_solve_risk_parity_f64.restype = ctypes.c_int32

        # 32. monika_solve_turnover_aware_f64
        lib.monika_solve_turnover_aware_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            usize_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_size_t,
            f64_p,
        ]
        lib.monika_solve_turnover_aware_f64.restype = ctypes.c_int32

        # 33. monika_correlation_edge_density_f64
        lib.monika_correlation_edge_density_f64.argtypes = [
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            f64_p,
        ]
        lib.monika_correlation_edge_density_f64.restype = ctypes.c_int32

        # 34. monika_resample_candles_f64
        i64_p = ctypes.POINTER(ctypes.c_int64)
        lib.monika_resample_candles_f64.argtypes = [
            i64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            i64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            ctypes.c_size_t,
        ]
        lib.monika_resample_candles_f64.restype = ctypes.c_ssize_t

        # 35. Native Candle RingBuffer
        c_void_p = ctypes.c_void_p
        if hasattr(lib, "monika_ring_buffer_create"):
            lib.monika_ring_buffer_create.argtypes = [ctypes.c_size_t]
            lib.monika_ring_buffer_create.restype = c_void_p

            lib.monika_ring_buffer_free.argtypes = [c_void_p]
            lib.monika_ring_buffer_free.restype = None

            lib.monika_ring_buffer_clear.argtypes = [c_void_p]
            lib.monika_ring_buffer_clear.restype = ctypes.c_int32

            lib.monika_ring_buffer_size.argtypes = [c_void_p]
            lib.monika_ring_buffer_size.restype = ctypes.c_size_t

            lib.monika_ring_buffer_latest_timestamp.argtypes = [c_void_p, i64_p]
            lib.monika_ring_buffer_latest_timestamp.restype = ctypes.c_int32

            lib.monika_ring_buffer_append_or_update.argtypes = [
                c_void_p,
                ctypes.c_int64,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
            ]
            lib.monika_ring_buffer_append_or_update.restype = ctypes.c_int32

            lib.monika_ring_buffer_get_latest_candles.argtypes = [
                c_void_p,
                ctypes.c_size_t,
                c_void_p,
                ctypes.c_size_t,
            ]
            lib.monika_ring_buffer_get_latest_candles.restype = ctypes.c_size_t

            lib.monika_ring_buffer_get_latest_arrays.argtypes = [
                c_void_p,
                ctypes.c_size_t,
                i64_p,
                f64_p,
                f64_p,
                f64_p,
                f64_p,
                f64_p,
                ctypes.c_size_t,
            ]
            lib.monika_ring_buffer_get_latest_arrays.restype = ctypes.c_size_t

        # 36. Additional Rolling Factor Primitives
        for fn_name in (
            "monika_ts_mean_f64",
            "monika_ts_sum_f64",
            "monika_ts_std_f64",
            "monika_ts_max_f64",
            "monika_ts_min_f64",
        ):
            if hasattr(lib, fn_name):
                fn = getattr(lib, fn_name)
                fn.argtypes = [f64_p, ctypes.c_size_t, ctypes.c_size_t, f64_p]
                fn.restype = ctypes.c_int32

        # 37. Simulation: Multi-timeframe alignment
        if hasattr(lib, "monika_sim_align_timeframes_i64"):
            lib.monika_sim_align_timeframes_i64.argtypes = [
                i64_p,
                ctypes.c_size_t,
                i64_p,
                ctypes.c_size_t,
                i64_p,
            ]
            lib.monika_sim_align_timeframes_i64.restype = ctypes.c_int32

        # 38. Simulation: Single & Batch Trade Outcomes
        i32_p = ctypes.POINTER(ctypes.c_int32)
        if hasattr(lib, "monika_sim_trade_outcome_f64"):
            lib.monika_sim_trade_outcome_f64.argtypes = [
                ctypes.c_int32,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_size_t,
                f64_p,
                f64_p,
                f64_p,
                f64_p,
                i64_p,
                ctypes.c_size_t,
                ctypes.POINTER(CSimulatedTradeOutcome),
            ]
            lib.monika_sim_trade_outcome_f64.restype = ctypes.c_int32

        if hasattr(lib, "monika_sim_batch_trade_outcomes_f64"):
            lib.monika_sim_batch_trade_outcomes_f64.argtypes = [
                i32_p,
                usize_p,
                f64_p,
                f64_p,
                f64_p,
                ctypes.c_size_t,
                ctypes.c_double,
                ctypes.c_size_t,
                f64_p,
                f64_p,
                f64_p,
                f64_p,
                i64_p,
                ctypes.c_size_t,
                ctypes.POINTER(CSimulatedTradeOutcome),
            ]
            lib.monika_sim_batch_trade_outcomes_f64.restype = ctypes.c_int32

        # 39. Simulation: Performance Summary & Equity Drawdown
        if hasattr(lib, "monika_sim_performance_summary_f64"):
            lib.monika_sim_performance_summary_f64.argtypes = [
                f64_p,
                ctypes.c_size_t,
                ctypes.POINTER(CPerformanceSummaryMetrics),
            ]
            lib.monika_sim_performance_summary_f64.restype = ctypes.c_int32

        if hasattr(lib, "monika_sim_equity_and_drawdown_f64"):
            lib.monika_sim_equity_and_drawdown_f64.argtypes = [
                f64_p,
                ctypes.c_size_t,
                f64_p,
                f64_p,
                f64_p,
            ]
            lib.monika_sim_equity_and_drawdown_f64.restype = ctypes.c_int32

        # 40. Risk: Round lot, calculate lots, validate SL/TP, and drawdown circuit breaker
        if hasattr(lib, "monika_risk_round_lot_down_f64"):
            lib.monika_risk_round_lot_down_f64.argtypes = [ctypes.c_double, ctypes.c_double]
            lib.monika_risk_round_lot_down_f64.restype = ctypes.c_double

        if hasattr(lib, "monika_risk_calculate_lots_f64"):
            lib.monika_risk_calculate_lots_f64.argtypes = [
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                f64_p,
            ]
            lib.monika_risk_calculate_lots_f64.restype = ctypes.c_int32

        if hasattr(lib, "monika_risk_validate_sl_tp_f64"):
            lib.monika_risk_validate_sl_tp_f64.argtypes = [
                ctypes.c_int32,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                f64_p,
                f64_p,
                f64_p,
            ]
            lib.monika_risk_validate_sl_tp_f64.restype = ctypes.c_int32

        if hasattr(lib, "monika_risk_drawdown_breaker_f64"):
            lib.monika_risk_drawdown_breaker_f64.argtypes = [
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.POINTER(CCircuitBreakerStatus),
            ]
            lib.monika_risk_drawdown_breaker_f64.restype = ctypes.c_int32

        _LIB_INSTANCE = lib
        _LIB_INITIALIZED = True
        logger.info(f"[RustBridge] Successfully loaded native Rust accelerator from {load_path}")
        return _LIB_INSTANCE
    except Exception as e:
        logger.warning(f"[RustBridge] Failed to load native Rust accelerator: {e}. Falling back to NumPy.")
        _LIB_INSTANCE = None
        _LIB_INITIALIZED = True
        return None


def is_rust_accelerator_available() -> bool:
    """Check if the native Rust accelerator is compiled, loadable, and enabled."""
    if os.environ.get("MONIKA_DISABLE_RUST_ACCEL", "").strip().lower() in ("1", "true", "yes"):
        return False
    return _load_library() is not None


def vpin_fractional_f64(
    prices: np.ndarray,
    volumes: np.ndarray,
    bucket_volume: float,
    n_buckets: int,
) -> Optional[float]:
    """Compute VPIN using Rust fractional volume bucket slicing kernel."""
    lib = _load_library()
    if lib is None:
        return None
    if len(prices) < 2 or len(volumes) < 2 or len(prices) != len(volumes):
        return None
    if bucket_volume <= 0.0 or not math.isfinite(bucket_volume) or n_buckets <= 0:
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    v_arr = np.ascontiguousarray(volumes, dtype=np.float64)
    if not np.all(np.isfinite(p_arr)) or not np.all(np.isfinite(v_arr)):
        return None

    res = lib.monika_vpin_fractional_f64(
        p_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        v_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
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
        y_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        x_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def tick_rule_cvd_f64(
    prices: np.ndarray,
    volumes: np.ndarray,
) -> Optional[np.ndarray]:
    """Compute Tick Rule Cumulative Volume Delta (CVD) series using Rust kernel."""
    lib = _load_library()
    if lib is None:
        return None
    n = len(prices)
    if n == 0 or n != len(volumes):
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    v_arr = np.ascontiguousarray(volumes, dtype=np.float64)
    if not np.all(np.isfinite(p_arr)) or not np.all(np.isfinite(v_arr)):
        return None

    out_arr = np.zeros(n, dtype=np.float64)
    code = lib.monika_tick_rule_cvd_f64(
        p_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        v_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def find_swings_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    window: int,
) -> Optional[tuple[np.ndarray, np.ndarray]]:
    """
    Detect fractal swing highs and swing lows using Rust kernel.
    Returns (swing_high_indices, swing_low_indices) as 1D uint64 arrays.
    """
    lib = _load_library()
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

    code = lib.monika_find_swings_f64(
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(w),
        h_mask.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        l_mask.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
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
    lib = _load_library()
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

    count = lib.monika_find_swing_pivots_f64(
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(ord_val),
        out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        out_types.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        out_prices.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
    if lib is None:
        return None
    if sampled_matrix.ndim != 2:
        return None
    num_simulations, n_trades = sampled_matrix.shape
    if num_simulations == 0 or n_trades == 0:
        return None
    if initial_equity <= 0.0 or not math.isfinite(initial_equity):
        return None

    mat_arr = np.ascontiguousarray(sampled_matrix, dtype=np.float64)
    if not np.all(np.isfinite(mat_arr)):
        return None

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)

    code = lib.monika_eval_equity_paths_f64(
        mat_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(num_simulations),
        ctypes.c_size_t(n_trades),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        out_max_dds.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_final_eqs.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.byref(out_ruin_count),
    )
    if code != 0:
        return None

    return out_max_dds, out_final_eqs, int(out_ruin_count.value)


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
    lib = _load_library()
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

    if not np.all(np.isfinite(sums_arr)) or not np.all(np.isfinite(sq_sums_arr)):
        return None

    out_ranks = np.zeros(n_combos, dtype=np.float64)

    underperforming = lib.monika_cscv_pbo_from_chunks_f64(
        sums_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        sq_sums_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        counts_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        ctypes.c_size_t(n_partitions),
        ctypes.c_size_t(n_strats),
        combos_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        ctypes.c_size_t(n_combos),
        ctypes.c_size_t(half_s),
        out_ranks.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if underperforming < 0:
        return None

    return int(underperforming), out_ranks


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
    lib = _load_library()
    if lib is None:
        return None
    if returns.ndim != 1 or len(returns) == 0 or num_simulations == 0:
        return None
    if initial_equity <= 0.0 or not math.isfinite(initial_equity):
        return None

    ret_arr = np.ascontiguousarray(returns, dtype=np.float64)
    if not np.all(np.isfinite(ret_arr)):
        return None

    out_max_dds = np.zeros(num_simulations, dtype=np.float64)
    out_final_eqs = np.zeros(num_simulations, dtype=np.float64)
    out_ruin_count = ctypes.c_size_t(0)

    code = lib.monika_monte_carlo_simulate_f64(
        ret_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(ret_arr)),
        ctypes.c_size_t(num_simulations),
        ctypes.c_double(initial_equity),
        ctypes.c_double(ruin_drawdown_pct),
        ctypes.c_uint32(mode_code),
        ctypes.c_size_t(block_size),
        ctypes.c_uint64(seed),
        out_max_dds.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_final_eqs.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.byref(out_ruin_count),
    )
    if code != 0:
        return None

    return out_max_dds, out_final_eqs, int(out_ruin_count.value)


def ts_rank_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling time-series rank percentile in [0, 1] within a window.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or window < 1 or len(arr) < window:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_ts_rank_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def decay_linear_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Linear decay-weighted moving average with weights 1..window normalized.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or window < 1 or len(arr) < window:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_decay_linear_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def rolling_corr_f64(x: np.ndarray, y: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling Pearson correlation between two 1D series with min_periods=window.
    Returns 1D np.ndarray or None if Rust accelerator unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or window < 2 or len(x) < window:
        return None

    x_arr = np.ascontiguousarray(x, dtype=np.float64)
    y_arr = np.ascontiguousarray(y, dtype=np.float64)
    out_arr = np.empty_like(x_arr)

    code = lib.monika_rolling_corr_f64(
        x_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        y_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(x_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def sma_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Simple Moving Average (SMA) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or period < 1 or len(arr) < period:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_sma_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(period),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def ema_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Exponential Moving Average (EMA) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or period < 1 or len(arr) < period:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_ema_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(period),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def rsi_f64(arr: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Relative Strength Index (RSI) using compiled Rust kernel.
    Returns 1D np.ndarray in [0, 100] with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or period < 1 or len(arr) < period + 1:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_rsi_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(period),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def atr_f64(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int) -> Optional[np.ndarray]:
    """
    Average True Range (ATR) using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs during warmup, or None if unavailable.
    """
    lib = _load_library()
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
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(period),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or period < 1 or len(arr) < period:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    mid_arr = np.empty_like(inp_arr)
    upper_arr = np.empty_like(inp_arr)
    lower_arr = np.empty_like(inp_arr)

    code = lib.monika_bollinger_bands_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(period),
        ctypes.c_double(num_std),
        mid_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        upper_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        lower_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return mid_arr, upper_arr, lower_arr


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
    lib = _load_library()
    if lib is None:
        return None
    n = len(highs)
    if n < 3 or len(lows) != n or len(atr) != n:
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    atr_arr = np.ascontiguousarray(atr, dtype=np.float64)

    out_indices = np.zeros(n, dtype=np.uint64)
    out_types = np.zeros(n, dtype=np.uint8)
    out_gap_high = np.zeros(n, dtype=np.float64)
    out_gap_low = np.zeros(n, dtype=np.float64)
    out_filled_idx = np.zeros(n, dtype=np.int64)

    count = lib.monika_find_fvg_f64(
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        atr_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_double(min_atr_factor),
        out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
        out_types.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
        out_gap_high.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_gap_low.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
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
        o_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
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
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(k_period),
        ctypes.c_size_t(d_period),
        out_k.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_d.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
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
        c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(fast_period),
        ctypes.c_size_t(slow_period),
        ctypes.c_size_t(signal_period),
        out_macd.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_signal.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_hist.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_macd, out_signal, out_hist


def ts_argmax_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling argmax returning 0-based offset into window using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or window < 1 or len(arr) < window:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_ts_argmax_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def ts_argmin_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """
    Rolling argmin returning 0-based offset into window using compiled Rust kernel.
    Returns 1D np.ndarray with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
    if lib is None:
        return None
    if arr.ndim != 1 or window < 1 or len(arr) < window:
        return None

    inp_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out_arr = np.empty_like(inp_arr)

    code = lib.monika_ts_argmin_f64(
        inp_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(inp_arr)),
        ctypes.c_size_t(window),
        out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
    )
    if code != 0:
        return None
    return out_arr


def donchian_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    window: int = 20,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """
    Computes Donchian Channels (upper, middle, lower) using compiled Rust kernel.
    Returns (upper, mid, lower) tuple of 1D np.ndarrays with leading NaNs, or None if unavailable.
    """
    lib = _load_library()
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
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(len(h_arr)),
        ctypes.c_size_t(window),
        out_upper.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_lower.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_mid.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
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
    lib = _load_library()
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
        or multiplier <= 0.0
    ):
        return None

    h_arr = np.ascontiguousarray(highs, dtype=np.float64)
    l_arr = np.ascontiguousarray(lows, dtype=np.float64)
    c_arr = np.ascontiguousarray(closes, dtype=np.float64)
    out_st = np.empty_like(c_arr)
    out_dir = np.empty(n, dtype=np.int32)

    code = lib.monika_supertrend_f64(
        h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        ctypes.c_size_t(n),
        ctypes.c_size_t(period),
        ctypes.c_double(multiplier),
        out_st.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        out_dir.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
    )
    if code != 0:
        return None
    return out_st, out_dir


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

    lib = _load_library()
    if lib is not None:
        out_indices = np.empty(n, dtype=np.uintp)
        out_directions = np.empty(n, dtype=np.uint8)
        out_p_high = np.empty(n, dtype=np.float64)
        out_p_low = np.empty(n, dtype=np.float64)
        out_confirmed = np.empty(n, dtype=np.uintp)
        out_mitigated = np.empty(n, dtype=np.intp)

        if hasattr(lib, "monika_find_order_blocks_causal_f64"):
            count = lib.monika_find_order_blocks_causal_f64(
                o_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                ctypes.c_size_t(n),
                atr_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
                out_directions.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                out_p_high.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_p_low.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_confirmed.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
                out_mitigated.ctypes.data_as(ctypes.POINTER(ctypes.c_ssize_t)),
            )
        else:
            count = lib.monika_find_order_blocks_f64(
                o_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                h_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                l_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                ctypes.c_size_t(n),
                ctypes.c_double(float(atr_arr[-1])),
                out_indices.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
                out_directions.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                out_p_high.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_p_low.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                out_confirmed.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
                out_mitigated.ctypes.data_as(ctypes.POINTER(ctypes.c_ssize_t)),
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

    # Pure NumPy fallback matching causal Rust kernel
    indices_list = []
    directions_list = []
    p_high_list = []
    p_low_list = []
    confirmed_list = []
    mitigated_list = []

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
    if n == 0 or len(timestamps) != n:
        return None

    p_arr = np.ascontiguousarray(prices, dtype=np.float64)
    t_arr = np.ascontiguousarray(timestamps, dtype=np.float64)

    lib = _load_library()
    if lib is not None:
        out_p_high = np.empty(n, dtype=np.float64)
        out_p_low = np.empty(n, dtype=np.float64)
        out_touches = np.empty(n, dtype=np.uintp)
        out_last_ts = np.empty(n, dtype=np.float64)

        count = lib.monika_find_sr_zones_f64(
            p_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            t_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            ctypes.c_size_t(n),
            ctypes.c_double(tolerance),
            ctypes.c_size_t(min_touches),
            out_p_high.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            out_p_low.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            out_touches.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
            out_last_ts.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        )
        if count >= 0:
            c = int(count)
            return (
                out_p_high[:c],
                out_p_low[:c],
                out_touches[:c],
                out_last_ts[:c],
            )

    # Pure NumPy fallback
    order = np.argsort(p_arr)
    sorted_p = p_arr[order]
    sorted_t = t_arr[order]

    used = np.zeros(n, dtype=bool)
    res_high = []
    res_low = []
    res_touches = []
    res_last_ts = []

    for i in range(n):
        if used[i]:
            continue
        p_i = sorted_p[i]
        t_i = sorted_t[i]
        used[i] = True

        cluster_p = [p_i]
        cluster_t = [t_i]

        for j in range(i + 1, n):
            if used[j]:
                continue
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

    lib = _load_library()
    if lib is not None:
        out_b_idx = np.empty(n_swings, dtype=np.uintp)
        out_b_type = np.empty(n_swings, dtype=np.uint8)
        out_dir = np.empty(n_swings, dtype=np.uint8)
        out_prices = np.empty(n_swings, dtype=np.float64)

        count = lib.monika_detect_structure_breaks_f64(
            c_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            ctypes.c_size_t(n_closes),
            s_idx.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
            s_p.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
            s_t.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            ctypes.c_size_t(n_swings),
            out_b_idx.ctypes.data_as(ctypes.POINTER(ctypes.c_size_t)),
            out_b_type.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            out_dir.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            out_prices.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        )
        if count >= 0:
            c = int(count)
            return (
                out_b_idx[:c],
                out_b_type[:c],
                out_dir[:c],
                out_prices[:c],
            )

    # Pure NumPy fallback
    current_trend = 0  # 0 = ranging, 1 = bullish, 2 = bearish
    last_high = None
    last_high_idx = 0
    last_low = None
    last_low_idx = 0

    res_b_idx = []
    res_b_type = []
    res_dir = []
    res_prices = []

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


wma_f64 = decay_linear_f64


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


def find_wick_fvg_f64(
    highs: np.ndarray,
    lows: np.ndarray,
    min_atr: float = 0.0,
) -> Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """
    Finds Wick-to-Wick / Implied Fair Value Gaps using compiled Rust SIMD kernel.
    Returns tuple of (indices, types [1=bullish, 2=bearish], gap_lows, gap_highs, midpoints) or None.
    """
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_find_wick_fvg_f64"):
        return None

    if highs.ndim != 1 or lows.ndim != 1 or len(highs) != len(lows) or len(highs) < 3:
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


def dtw_distance_f64(
    series_a: np.ndarray,
    series_b: np.ndarray,
    radius: int = 5,
) -> Optional[float]:
    """
    Computes Dynamic Time Warping (DTW) distance with Sakoe-Chiba constraint band via Rust.
    Returns normalized DTW distance or None if unavailable/error.
    """
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_dtw_distance_f64"):
        return None

    if series_a.ndim != 1 or series_b.ndim != 1 or len(series_a) == 0 or len(series_b) == 0:
        return None

    a_arr = np.ascontiguousarray(series_a, dtype=np.float64)
    b_arr = np.ascontiguousarray(series_b, dtype=np.float64)

    f64_p = ctypes.POINTER(ctypes.c_double)
    out_dist = ctypes.c_double(0.0)

    res = lib.monika_dtw_distance_f64(
        a_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(len(a_arr)),
        b_arr.ctypes.data_as(f64_p),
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
    lib = _load_library()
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

    f64_p = ctypes.POINTER(ctypes.c_double)

    res = lib.monika_adx_f64(
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        c_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(period)),
        out_adx.ctypes.data_as(f64_p),
        out_plus_di.ctypes.data_as(f64_p),
        out_minus_di.ctypes.data_as(f64_p),
    )

    if res != 0:
        return None

    return out_adx, out_plus_di, out_minus_di


def solve_risk_parity_f64(
    cov_matrix: np.ndarray,
    max_iter: int = 100,
) -> Optional[np.ndarray]:
    """
    Solves Equal Risk Contribution (ERC) Risk Parity via Cyclical Coordinate Descent in Rust.
    Returns weights array summing to 1.0 or None.
    """
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_solve_risk_parity_f64"):
        return None

    if cov_matrix.ndim != 2 or cov_matrix.shape[0] != cov_matrix.shape[1] or cov_matrix.shape[0] == 0:
        return None

    n = cov_matrix.shape[0]
    cov_arr = np.ascontiguousarray(cov_matrix, dtype=np.float64)
    out_weights = np.zeros(n, dtype=np.float64)

    f64_p = ctypes.POINTER(ctypes.c_double)

    res = lib.monika_solve_risk_parity_f64(
        cov_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(max_iter)),
        out_weights.ctypes.data_as(f64_p),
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
    lib = _load_library()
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
    ):
        return None

    r_arr = np.ascontiguousarray(expected_returns, dtype=np.float64)
    cov_arr = np.ascontiguousarray(cov_matrix, dtype=np.float64)
    w_prev_arr = np.ascontiguousarray(prev_weights, dtype=np.float64)
    bounds_arr = np.ascontiguousarray(asset_bounds, dtype=np.float64)
    grp_idx_arr = np.ascontiguousarray(group_indices, dtype=np.uintp)
    grp_caps_arr = np.ascontiguousarray(group_caps, dtype=np.float64)
    out_weights = np.zeros(n, dtype=np.float64)

    f64_p = ctypes.POINTER(ctypes.c_double)
    usize_p = ctypes.POINTER(ctypes.c_size_t)

    res = lib.monika_solve_turnover_aware_f64(
        r_arr.ctypes.data_as(f64_p),
        cov_arr.ctypes.data_as(f64_p),
        w_prev_arr.ctypes.data_as(f64_p),
        bounds_arr.ctypes.data_as(f64_p),
        grp_idx_arr.ctypes.data_as(usize_p),
        grp_caps_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(len(grp_caps_arr)),
        ctypes.c_size_t(n),
        ctypes.c_double(float(churn_penalty)),
        ctypes.c_double(float(lambda_risk)),
        ctypes.c_size_t(int(max_iter)),
        out_weights.ctypes.data_as(f64_p),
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
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_correlation_edge_density_f64"):
        return None

    if returns_matrix.ndim != 2:
        return None
    t_rows, m_cols = returns_matrix.shape
    if t_rows < 2 or m_cols < 2:
        return None

    mat_arr = np.ascontiguousarray(returns_matrix, dtype=np.float64)
    out_density = ctypes.c_double(0.0)
    f64_p = ctypes.POINTER(ctypes.c_double)

    res = lib.monika_correlation_edge_density_f64(
        mat_arr.ctypes.data_as(f64_p),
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
    lib = _load_library()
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

    i64_p = ctypes.POINTER(ctypes.c_int64)
    f64_p = ctypes.POINTER(ctypes.c_double)

    count = lib.monika_resample_candles_f64(
        ts_arr.ctypes.data_as(i64_p),
        o_arr.ctypes.data_as(f64_p),
        h_arr.ctypes.data_as(f64_p),
        l_arr.ctypes.data_as(f64_p),
        c_arr.ctypes.data_as(f64_p),
        v_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(factor)),
        out_ts.ctypes.data_as(i64_p),
        out_o.ctypes.data_as(f64_p),
        out_h.ctypes.data_as(f64_p),
        out_l.ctypes.data_as(f64_p),
        out_c.ctypes.data_as(f64_p),
        out_v.ctypes.data_as(f64_p),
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
        lib = _load_library()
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
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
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
        if not self._ptr or len(out_array) == 0:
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
        i64_p = ctypes.POINTER(ctypes.c_int64)
        f64_p = ctypes.POINTER(ctypes.c_double)
        actual = int(
            self._lib.monika_ring_buffer_get_latest_arrays(
                self._ptr,
                ctypes.c_size_t(max_out),
                out_ts.ctypes.data_as(i64_p),
                out_o.ctypes.data_as(f64_p),
                out_h.ctypes.data_as(f64_p),
                out_l.ctypes.data_as(f64_p),
                out_c.ctypes.data_as(f64_p),
                out_v.ctypes.data_as(f64_p),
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


def ts_mean_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling arithmetic mean with strict warmup -> NaN."""
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_ts_mean_f64"):
        return None
    n = len(arr)
    if n < window or window < 1:
        return None
    in_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out = np.full(n, np.nan, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)
    res = lib.monika_ts_mean_f64(
        in_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(window)),
        out.ctypes.data_as(f64_p),
    )
    return out if res == 0 else None


def ts_sum_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling arithmetic sum with strict warmup -> NaN."""
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_ts_sum_f64"):
        return None
    n = len(arr)
    if n < window or window < 1:
        return None
    in_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out = np.full(n, np.nan, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)
    res = lib.monika_ts_sum_f64(
        in_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(window)),
        out.ctypes.data_as(f64_p),
    )
    return out if res == 0 else None


def ts_std_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling sample standard deviation (ddof=1) with strict warmup -> NaN."""
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_ts_std_f64"):
        return None
    n = len(arr)
    if n < window or window < 2:
        return None
    in_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out = np.full(n, np.nan, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)
    res = lib.monika_ts_std_f64(
        in_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(window)),
        out.ctypes.data_as(f64_p),
    )
    return out if res == 0 else None


def ts_max_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling maximum with strict warmup -> NaN."""
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_ts_max_f64"):
        return None
    n = len(arr)
    if n < window or window < 1:
        return None
    in_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out = np.full(n, np.nan, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)
    res = lib.monika_ts_max_f64(
        in_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(window)),
        out.ctypes.data_as(f64_p),
    )
    return out if res == 0 else None


def ts_min_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling minimum with strict warmup -> NaN."""
    lib = _load_library()
    if lib is None or not hasattr(lib, "monika_ts_min_f64"):
        return None
    n = len(arr)
    if n < window or window < 1:
        return None
    in_arr = np.ascontiguousarray(arr, dtype=np.float64)
    out = np.full(n, np.nan, dtype=np.float64)
    f64_p = ctypes.POINTER(ctypes.c_double)
    res = lib.monika_ts_min_f64(
        in_arr.ctypes.data_as(f64_p),
        ctypes.c_size_t(n),
        ctypes.c_size_t(int(window)),
        out.ctypes.data_as(f64_p),
    )
    return out if res == 0 else None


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

    lib = _load_library()
    if lib is not None and hasattr(lib, "monika_sim_align_timeframes_i64"):
        p_arr = np.ascontiguousarray(primary_timestamps, dtype=np.int64)
        s_arr = np.ascontiguousarray(secondary_timestamps, dtype=np.int64)
        out = np.full(n_p, -1, dtype=np.int64)
        i64_p = ctypes.POINTER(ctypes.c_int64)
        res = lib.monika_sim_align_timeframes_i64(
            p_arr.ctypes.data_as(i64_p),
            ctypes.c_size_t(n_p),
            s_arr.ctypes.data_as(i64_p),
            ctypes.c_size_t(n_s),
            out.ctypes.data_as(i64_p),
        )
        if res == 0:
            return out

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
    ):
        return None

    lib = _load_library()
    if lib is not None and hasattr(lib, "monika_sim_trade_outcome_f64"):
        f64_p = ctypes.POINTER(ctypes.c_double)
        i64_p = ctypes.POINTER(ctypes.c_int64)
        c_outcome = CSimulatedTradeOutcome()
        o_arr = np.ascontiguousarray(future_opens, dtype=np.float64)
        h_arr = np.ascontiguousarray(future_highs, dtype=np.float64)
        l_arr = np.ascontiguousarray(future_lows, dtype=np.float64)
        c_arr = np.ascontiguousarray(future_closes, dtype=np.float64)
        t_arr = np.ascontiguousarray(future_timestamps, dtype=np.int64)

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
            reasons = {0: "stop_loss", 1: "take_profit", 2: "time_exit"}
            return {
                "exit_price": float(c_outcome.exit_price),
                "exit_reason": reasons.get(c_outcome.exit_reason, "unknown"),
                "bars_held": int(c_outcome.bars_held),
                "exit_timestamp": int(c_outcome.exit_timestamp),
                "r_multiple": float(c_outcome.r_multiple),
                "equity_return": float(c_outcome.equity_return),
                "pnl_pct": float(c_outcome.pnl_pct),
            }

    # Pure Python fallback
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

    reasons = {0: "stop_loss", 1: "take_profit", 2: "time_exit"}
    lib = _load_library()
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
            return [
                {
                    "exit_price": float(out_buf[k].exit_price),
                    "exit_reason": reasons.get(out_buf[k].exit_reason, "unknown"),
                    "bars_held": int(out_buf[k].bars_held),
                    "exit_timestamp": int(out_buf[k].exit_timestamp),
                    "r_multiple": float(out_buf[k].r_multiple),
                    "equity_return": float(out_buf[k].equity_return),
                    "pnl_pct": float(out_buf[k].pnl_pct),
                }
                for k in range(m)
            ]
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
        single = sim_trade_outcome_f64(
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
        if single is None:
            return None
        outcomes.append(single)
    return outcomes


def sim_performance_summary_f64(returns: np.ndarray) -> Optional[dict[str, Any]]:
    """
    Computes performance summary metrics: win rate, profit factor, max drawdown,
    total pnl %, calmar ratio, mean return, std return, per-trade sharpe.
    """
    n = len(returns)
    if n == 0:
        return None
    r_arr = np.asarray(returns, dtype=np.float64)
    if np.isnan(r_arr).any():
        return None

    lib = _load_library()
    if lib is not None and hasattr(lib, "monika_sim_performance_summary_f64"):
        f64_p = ctypes.POINTER(ctypes.c_double)
        c_metrics = CPerformanceSummaryMetrics()
        r_arr_c = np.ascontiguousarray(r_arr, dtype=np.float64)
        res = lib.monika_sim_performance_summary_f64(
            r_arr_c.ctypes.data_as(f64_p),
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

    # Python fallback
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
        equity *= 1.0 + float(r)
        if equity > peak:
            peak = equity
        dd = ((peak - equity) / peak) * 100.0 if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd

    mean_ret = float(np.mean(r_arr))
    std_ret = float(np.std(r_arr, ddof=1)) if len(r_arr) > 1 else 1e-6
    per_trade_sharpe = mean_ret / std_ret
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
    if np.isnan(r_arr).any():
        return None

    lib = _load_library()
    if lib is not None and hasattr(lib, "monika_sim_equity_and_drawdown_f64"):
        f64_p = ctypes.POINTER(ctypes.c_double)
        r_arr_c = np.ascontiguousarray(r_arr, dtype=np.float64)
        out_equity = np.zeros(n, dtype=np.float64)
        out_drawdown = np.zeros(n, dtype=np.float64)
        max_dd = ctypes.c_double(0.0)

        res = lib.monika_sim_equity_and_drawdown_f64(
            r_arr_c.ctypes.data_as(f64_p),
            ctypes.c_size_t(n),
            out_equity.ctypes.data_as(f64_p),
            out_drawdown.ctypes.data_as(f64_p),
            ctypes.byref(max_dd),
        )
        if res == 0:
            return out_equity, out_drawdown, float(max_dd.value)

    # Python fallback
    r_arr = np.asarray(returns, dtype=np.float64)
    out_equity = np.zeros(n, dtype=np.float64)
    out_drawdown = np.zeros(n, dtype=np.float64)
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for i, r in enumerate(r_arr):
        equity *= 1.0 + float(r)
        if equity > peak:
            peak = equity
        dd = ((peak - equity) / peak) * 100.0 if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd
        out_equity[i] = equity
        out_drawdown[i] = dd

    return out_equity, out_drawdown, max_dd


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

    lib = _load_library()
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

    lib = _load_library()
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
        logger.warning(f"monika_risk_calculate_lots_f64 returned error code {res}; failing closed.")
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

    lib = _load_library()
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
        logger.warning(f"monika_risk_validate_sl_tp_f64 returned error code {res}; failing closed.")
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

    lib = _load_library()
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

    # Python fallback
    effective_peak = max(peak_equity, current_equity)
    current_dd_pct = ((effective_peak - current_equity) / effective_peak) * 100.0
    daily_dd_pct = (
        ((daily_start_equity - current_equity) / daily_start_equity) * 100.0
        if current_equity < daily_start_equity
        else 0.0
    )

    is_breached = False
    reasons_list = []
    if max_drawdown_pct > 0.0 and current_dd_pct >= max_drawdown_pct:
        is_breached = True
        reasons_list.append("max_drawdown")
    if daily_loss_limit_pct > 0.0 and daily_dd_pct >= daily_loss_limit_pct:
        is_breached = True
        reasons_list.append("daily_loss_limit")

    reason_str = "both" if len(reasons_list) == 2 else (reasons_list[0] if reasons_list else "none")
    return {
        "is_breached": is_breached,
        "breach_reason": reason_str,
        "current_drawdown_pct": current_dd_pct,
        "daily_drawdown_pct": daily_dd_pct,
    }
