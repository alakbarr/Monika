# ==============================================================================
# File: application/services/custom_indicator_sandbox.py
# ==============================================================================

"""Confined subprocess executor for untrusted custom indicator evaluation (timeout + memory cap)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import numpy as np
import pandas as pd

from monika.application.bootstrap import resolve_port
from monika.domain.indicators.custom_indicator_validator import (
    QuantFortressReport,
    validate_custom_indicator_ast,
)
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

_WORKER_PATH = Path(__file__).resolve().with_name("_custom_indicator_worker.py")
_SRC_ROOT_DIR = str(Path(__file__).resolve().parents[2])
_DEFAULT_MEMORY_LIMIT_BYTES = 1024 * 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 15.0
_FORTRESS_TIMEOUT_SECONDS = 20.0


def _sterile_env() -> dict[str, str]:
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": _SRC_ROOT_DIR,
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    else:
        for key in ("PATH", "TMPDIR", "LANG", "LC_ALL"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    return env


def _df_to_worker_rows(df: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    has_dt = isinstance(df.index, pd.DatetimeIndex)
    for idx_val, (_, row) in zip(df.index, df.iterrows()):
        item: dict[str, Any] = {
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]),
        }
        if has_dt:
            item["timestamp"] = idx_val.isoformat() if hasattr(idx_val, "isoformat") else str(idx_val)
        rows.append(item)
    return rows


def _invoke_worker_payload(
    code_str: str,
    payload_dict: dict[str, Any],
    *,
    timeout_seconds: float,
    memory_limit_bytes: int,
) -> dict[str, Any]:
    ok, err = validate_custom_indicator_ast(code_str)
    if not ok:
        raise ValueError(f"Indicator AST/security check failed: {err}")

    payload = json.dumps(payload_dict)
    rt = resolve_port("tool_runtime_port", ToolRuntimePort)
    proc_limit = 2 if os.name == "nt" else 1
    proc, h_job = rt.spawn_in_win32_confined_job(
        [sys.executable, "-I", str(_WORKER_PATH)],
        cwd=str(_WORKER_PATH.parent),
        env=_sterile_env(),
        memory_limit_bytes=memory_limit_bytes,
        active_process_limit=proc_limit,
    )
    try:
        stdout_data, stderr_data = proc.communicate(input=payload, timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise TimeoutError(f"Custom indicator execution exceeded {timeout_seconds:.1f}s timeout.") from exc
    finally:
        rt.terminate_win32_job(h_job)

    if not stdout_data.strip():
        err_tail = (stderr_data or "").strip().splitlines()[-1:] or ["empty worker output"]
        raise RuntimeError(f"Indicator sandbox worker failed (rc={proc.returncode}): {err_tail[0]}")

    parsed = json.loads(stdout_data)
    if not parsed.get("ok"):
        raise ValueError(str(parsed.get("error") or "Custom indicator execution rejected."))
    return dict(parsed)


def run_custom_indicator_confined_sync(
    code_str: str,
    df: pd.DataFrame,
    *,
    require_unit_bounds: bool = False,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> dict[str, np.ndarray]:
    """Validate AST and evaluate custom indicator inside a Win32-Job confined `-I` subprocess."""
    parsed = _invoke_worker_payload(
        code_str,
        {
            "mode": "eval",
            "code": code_str,
            "bars": _df_to_worker_rows(df),
            "require_unit_bounds": bool(require_unit_bounds),
        },
        timeout_seconds=timeout_seconds,
        memory_limit_bytes=memory_limit_bytes,
    )
    raw_series = parsed.get("series") or {}
    return {
        str(k): np.asarray([np.nan if x is None else float(x) for x in vals], dtype=np.float64)
        for k, vals in raw_series.items()
    }


def run_quant_fortress_confined_sync(
    code_str: str,
    df: pd.DataFrame,
    *,
    horizon_bars: int = 5,
    target_accuracy: float = 0.80,
    min_signals: int = 20,
    require_unit_bounds: bool = False,
    timeout_seconds: float = _FORTRESS_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> QuantFortressReport:
    """Run full Dual Invariance & Quant Fortress suite in a single confined `-I` subprocess."""
    parsed = _invoke_worker_payload(
        code_str,
        {
            "mode": "quant_fortress",
            "code": code_str,
            "bars": _df_to_worker_rows(df),
            "horizon_bars": int(horizon_bars),
            "target_accuracy": float(target_accuracy),
            "min_signals": int(min_signals),
            "require_unit_bounds": bool(require_unit_bounds),
        },
        timeout_seconds=timeout_seconds,
        memory_limit_bytes=memory_limit_bytes,
    )
    rep = parsed["report"]
    return QuantFortressReport(
        passed_security_and_causality=bool(rep["passed_security_and_causality"]),
        validation_status=str(rep["validation_status"]),
        honest_feasibility_stop=bool(rep["honest_feasibility_stop"]),
        reason=str(rep.get("reason") or ""),
        total_bars=int(rep.get("total_bars") or 0),
        oos_signals=int(rep.get("oos_signals") or 0),
        holdout_signals=int(rep.get("holdout_signals") or 0),
        oos_accuracy=float(rep.get("oos_accuracy") or 0.0),
        holdout_accuracy=float(rep.get("holdout_accuracy") or 0.0),
        wilson_lcb_95=float(rep.get("wilson_lcb_95") or 0.0),
        brier_score=float(rep.get("brier_score") if rep.get("brier_score") is not None else 1.0),
        ece=float(rep.get("ece") if rep.get("ece") is not None else 1.0),
        selective_signals=int(rep.get("selective_signals") or 0),
        selective_accuracy=rep.get("selective_accuracy"),
        selective_wilson_lcb=rep.get("selective_wilson_lcb"),
        walk_forward_accuracies=[float(x) for x in (rep.get("walk_forward_accuracies") or [])],
    )


async def run_custom_indicator_confined(
    code_str: str,
    df: pd.DataFrame,
    *,
    require_unit_bounds: bool = False,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> dict[str, np.ndarray]:
    """Async wrapper running confined custom indicator evaluation off the event loop."""
    return await asyncio.to_thread(
        run_custom_indicator_confined_sync,
        code_str,
        df,
        require_unit_bounds=require_unit_bounds,
        timeout_seconds=timeout_seconds,
        memory_limit_bytes=memory_limit_bytes,
    )


async def run_quant_fortress_confined(
    code_str: str,
    df: pd.DataFrame,
    *,
    horizon_bars: int = 5,
    target_accuracy: float = 0.80,
    min_signals: int = 20,
    require_unit_bounds: bool = False,
    timeout_seconds: float = _FORTRESS_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> QuantFortressReport:
    """Async wrapper running full Quant Fortress inside a single confined `-I` subprocess."""
    return await asyncio.to_thread(
        run_quant_fortress_confined_sync,
        code_str,
        df,
        horizon_bars=horizon_bars,
        target_accuracy=target_accuracy,
        min_signals=min_signals,
        require_unit_bounds=require_unit_bounds,
        timeout_seconds=timeout_seconds,
        memory_limit_bytes=memory_limit_bytes,
    )


__all__ = [
    "run_custom_indicator_confined",
    "run_custom_indicator_confined_sync",
    "run_quant_fortress_confined",
    "run_quant_fortress_confined_sync",
]
