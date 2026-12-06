"""Isolated subprocess worker for executing user-authored Python custom indicators safely.

Invoked strictly via ``sys.executable -I`` inside a Win32 Job Object / confined subprocess.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import numpy as np
import pandas as pd

from monika.domain.indicators.custom_indicator_validator import (
    evaluate_custom_indicator_quant_fortress,
    execute_custom_indicator_fresh,
)

_BLOCKED_AUDIT_PREFIXES = (
    "subprocess.",
    "socket.",
    "urllib.",
    "http.",
    "ctypes.",
    "winreg.",
    "sqlite3.",
    "shutil.",
    "os.system",
    "os.spawn",
    "os.exec",
    "os.fork",
    "os.unlink",
    "os.remove",
    "os.rmdir",
    "os.rename",
    "os.listdir",
    "os.scandir",
)


def _install_worker_audit_hook() -> None:
    def _hook(event: str, args: tuple[Any, ...]) -> None:
        if (
            event == "open"
            and len(args) >= 2
            and isinstance(args[1], str)
            and any(m in args[1] for m in ("w", "a", "x", "+"))
        ):
            raise PermissionError("Audit hook blocked write open.")
        for prefix in _BLOCKED_AUDIT_PREFIXES:
            if event.startswith(prefix):
                raise PermissionError(f"Audit hook blocked event '{event}'.")

    sys.addaudithook(_hook)


def run_indicator_worker_payload(req: dict[str, Any]) -> dict[str, Any]:
    """Execute one JSON-deserialized indicator or full Quant Fortress request in-process."""
    code_str = str(req.get("code") or "")
    rows = req.get("bars") or []
    req_unit = bool(req.get("require_unit_bounds", False))
    mode = str(req.get("mode") or "eval").strip().lower()
    df = pd.DataFrame(rows)
    if "timestamp" in df.columns:
        df.index = pd.DatetimeIndex(pd.to_datetime(df["timestamp"], utc=True))
        df = df.drop(columns=["timestamp"])
    if mode == "quant_fortress":
        report = evaluate_custom_indicator_quant_fortress(
            code_str,
            df,
            horizon_bars=int(req.get("horizon_bars") or 5),
            target_accuracy=float(req.get("target_accuracy") or 0.80),
            min_signals=int(req.get("min_signals") or 20),
            require_unit_bounds=req_unit,
        )
        return {"ok": True, "report": report.to_dict()}

    out_arrays = execute_custom_indicator_fresh(code_str, df, require_unit_bounds=req_unit)
    serialized = {
        k: [None if not np.isfinite(float(x)) else float(x) for x in arr.tolist()] for k, arr in out_arrays.items()
    }
    return {"ok": True, "series": serialized}


def main(*, install_audit: bool = False) -> int:
    """Read JSON payload from stdin, evaluate custom indicator, and emit JSON to stdout."""
    if install_audit:
        _install_worker_audit_hook()
    raw = sys.stdin.read()
    try:
        req = json.loads(raw)
        if not isinstance(req, dict):
            raise ValueError("Worker request payload must be a JSON object.")
        result = run_indicator_worker_payload(req)
        sys.stdout.write(json.dumps(result))
        return 0
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}))
        return 0


if __name__ == "__main__":
    raise SystemExit(main(install_audit=True))
