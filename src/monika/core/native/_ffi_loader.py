# ==============================================================================
# File: core/native/_ffi_loader.py
# Description: Shared-library locator, shadow-copy loader, and C-ABI struct definitions.
# ==============================================================================

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("TradingAgent.RustBridge")

_LIB_INSTANCE: Optional[ctypes.CDLL] = None
_LIB_INITIALIZED: bool = False
_LIB_LOAD_LOCK = threading.RLock()


class CSimulatedTradeOutcome(ctypes.Structure):
    """C-ABI structure for simulated trade outcome results."""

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
    """C-ABI structure for backtest performance summary metrics."""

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
    """C-ABI structure for drawdown circuit breaker evaluation."""

    _fields_ = [
        ("is_breached", ctypes.c_int32),
        ("breach_reason", ctypes.c_int32),
        ("current_drawdown_pct", ctypes.c_double),
        ("daily_drawdown_pct", ctypes.c_double),
    ]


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

    from monika.core.paths import is_packaged_runtime

    crate_dir = Path(__file__).resolve().parent / "monika_core_rs"
    base_dir = crate_dir / "target" / "release"
    candidates = [
        Path(__file__).resolve().parent / lib_filename,
        base_dir / lib_filename,
    ]

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    # On-demand offline build if cargo is installed and binary is not yet compiled
    if (
        not is_packaged_runtime()
        and (crate_dir / "Cargo.toml").is_file()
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


def _load_library() -> Optional[ctypes.CDLL]:
    """
    Load the native library with shadow copying on Windows to prevent file-locking.
    Returns ctypes.CDLL handle or None if unavailable or disabled.
    """
    disabled = os.environ.get("MONIKA_DISABLE_RUST_ACCEL")
    if disabled is not None and disabled.strip().lower() in ("1", "true", "yes"):
        logger.debug("[RustBridge] Native Rust accelerator explicitly disabled via MONIKA_DISABLE_RUST_ACCEL.")
        return None

    if _LIB_INITIALIZED:
        return _LIB_INSTANCE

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

        from monika.core.native import (
            _indicators_ffi,
            _portfolio_ffi,
            _qlib_ffi,
            _risk_ffi,
            _smc_ffi,
            _stats_ffi,
            _text_ffi,
        )

        _indicators_ffi.register_signatures(lib)
        _smc_ffi.register_signatures(lib)
        _risk_ffi.register_signatures(lib)
        _portfolio_ffi.register_signatures(lib)
        _stats_ffi.register_signatures(lib)
        _qlib_ffi.register_signatures(lib)
        _text_ffi.register_signatures(lib)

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
    disabled = os.environ.get("MONIKA_DISABLE_RUST_ACCEL")
    if disabled is not None and disabled.strip().lower() in ("1", "true", "yes"):
        return False
    return _load_library() is not None
