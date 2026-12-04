# ==============================================================================
# File: application/scheduler/user_strategy_sandbox.py
# ==============================================================================

"""Confined subprocess executor for user-authored Python Lab strategies (Fase 5)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping, Sequence

from monika.application.bootstrap import resolve_port
from monika.application.scheduler._sandbox_security import check_sandbox_ast_escapes
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

_WORKER_PATH = Path(__file__).resolve().with_name("_user_strategy_worker.py")
_DEFAULT_MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 15.0


def _sterile_env() -> dict[str, str]:
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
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


def _execute_confined_sync(
    code: str,
    bars: Sequence[Mapping[str, Any]],
    indicators: Mapping[str, Sequence[Any]],
    *,
    start_index: int = 1,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> list[dict[str, Any]]:
    payload_str = json.dumps(
        {
            "code": code,
            "bars": [dict(b) for b in bars],
            "indicators": {str(k): list(v) for k, v in indicators.items()},
            "start_index": int(start_index),
        }
    )

    rt = resolve_port("tool_runtime_port", ToolRuntimePort)
    # Windows venv launcher.exe holds 1 process slot while spawning real python.exe (slot 2)
    proc_limit = 2 if os.name == "nt" else 1
    proc, h_job = rt.spawn_in_win32_confined_job(
        [sys.executable, "-I", str(_WORKER_PATH)],
        cwd=str(_WORKER_PATH.parent),
        env=_sterile_env(),
        memory_limit_bytes=memory_limit_bytes,
        active_process_limit=proc_limit,
    )
    try:
        stdout_data, stderr_data = proc.communicate(input=payload_str, timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise TimeoutError(f"Custom strategy execution exceeded {timeout_seconds:.1f}s timeout") from exc
    finally:
        rt.terminate_win32_job(h_job)

    if not stdout_data.strip():
        err_tail = (stderr_data or "").strip().splitlines()[-1:] or ["empty worker output"]
        raise RuntimeError(f"Sandbox worker failed (rc={proc.returncode}): {err_tail[0]}")

    try:
        parsed = json.loads(stdout_data)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Sandbox worker returned invalid JSON: {exc}") from exc

    if not parsed.get("ok"):
        raise ValueError(str(parsed.get("error") or "Custom strategy execution rejected"))

    signals = parsed.get("signals")
    return list(signals) if isinstance(signals, list) else []


async def run_custom_python_strategy_sandbox(
    code: str,
    bars: Sequence[Mapping[str, Any]],
    indicators: Mapping[str, Sequence[Any]],
    *,
    start_index: int = 1,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    memory_limit_bytes: int = _DEFAULT_MEMORY_LIMIT_BYTES,
) -> list[dict[str, Any]]:
    """Validate and execute user Python strategy inside an isolated subprocess."""
    ok, err = check_sandbox_ast_escapes(code, strict_custom=True)
    if not ok:
        raise ValueError(f"Strategy security check rejected code: {err}")

    return await asyncio.to_thread(
        _execute_confined_sync,
        code,
        bars,
        indicators,
        start_index=start_index,
        timeout_seconds=timeout_seconds,
        memory_limit_bytes=memory_limit_bytes,
    )


__all__ = ["run_custom_python_strategy_sandbox"]
