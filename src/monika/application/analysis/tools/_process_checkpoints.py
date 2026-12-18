"""Checkpoint persistence, dead-PID reaping, and retention pruning for TerminalProcessEngine."""

from __future__ import annotations

from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, TypeVar

from monika.core.paths import atomic_write_text

logger = logging.getLogger(__name__)
_TEntry = TypeVar("_TEntry")
_FINISHED_RETENTION_SECONDS = 7 * 86400.0
_MAX_FINISHED_ENTRIES = 100


def prune_process_entries(
    entries: dict[str, _TEntry],
    *,
    now_ts: float | None = None,
) -> dict[str, _TEntry]:
    """Keep all running entries plus up to 100 finished entries from the last 7 days."""
    ref = time.time() if now_ts is None else now_ts
    running = {sid: e for sid, e in entries.items() if getattr(e, "is_running", False)}
    finished = sorted(
        (
            (float(getattr(e, "start_time", 0.0) or 0.0), sid, e)
            for sid, e in entries.items()
            if not getattr(e, "is_running", False)
            and (ref - float(getattr(e, "start_time", 0.0) or 0.0)) <= _FINISHED_RETENTION_SECONDS
        ),
        key=lambda t: t[0],
        reverse=True,
    )[:_MAX_FINISHED_ENTRIES]
    keep = dict(running)
    for _ts, sid, e in finished:
        keep[sid] = e
    return keep


def load_process_checkpoints(
    checkpoint_path: str,
    entry_cls: type[_TEntry],
    valid_fields: set[str],
    *,
    pid_exists: Callable[[int], bool] | None = None,
) -> dict[str, _TEntry]:
    """Load process records from disk, reap dead PIDs, and prune stale (>7d) entries."""
    if not os.path.exists(checkpoint_path):
        return {}
    try:
        if pid_exists is None:
            import psutil

            pid_exists = psutil.pid_exists
        with open(checkpoint_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        loaded: dict[str, _TEntry] = {}
        for sid, pdata in data.items():
            if not isinstance(pdata, dict):
                continue
            filtered = {k: v for k, v in pdata.items() if k in valid_fields and k != "job_handle"}
            entry: Any = entry_cls(**filtered)
            if entry.is_running and not pid_exists(int(entry.pid)):
                entry.is_running = False
                if entry.exit_code is None:
                    entry.exit_code = -1
            loaded[sid] = entry
        return prune_process_entries(loaded)
    except Exception as exc:
        logger.debug(f"[TerminalProcessEngine] Could not load process checkpoint: {exc}")
        return {}


def save_process_checkpoints(checkpoint_path: str, entries: dict[str, _TEntry]) -> dict[str, _TEntry]:
    """Prune and atomically persist process records, returning the pruned mapping."""
    kept = prune_process_entries(entries)
    try:
        serializable: dict[str, dict[str, Any]] = {}
        for sid, entry in kept.items():
            raw: Any = entry
            serializable[sid] = {k: v for k, v in asdict(raw).items() if k not in ("output_buffer", "job_handle")}
        atomic_write_text(Path(checkpoint_path), json.dumps(serializable, indent=2))
    except Exception as exc:
        logger.debug(f"[TerminalProcessEngine] Error saving process checkpoint: {exc}")
    return kept
