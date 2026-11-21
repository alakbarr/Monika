# ==============================================================================
# File: application/services/log_stream_service.py
# Description: Hardened Read-Only Redacted Log Tailer & Query Service
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from pathlib import Path
from typing import AsyncGenerator, List, Optional, Tuple

from monika.core.paths import get_logs_dir
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("TradingAgent.Application.LogStreamService")

LOG_LEVEL_ORDER: dict[str, int] = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "WARN": 30,
    "ERROR": 40,
    "CRITICAL": 50,
}

ALLOWED_LOG_EXTENSIONS: tuple[str, ...] = (".log", ".jsonl", ".txt")
MAX_LOG_LINE_BYTES: int = 4096
DEFAULT_MAX_LINES_PER_TICK: int = 100


def parse_log_line_level(line: str) -> str:
    """Extract severity level from standard Monika log line format."""
    for lvl in ("CRITICAL", "ERROR", "WARNING", "WARN", "INFO", "DEBUG"):
        if f"[{lvl}]" in line or f" {lvl} " in line or f"- {lvl} -" in line:
            return lvl
    return "INFO"


def resolve_safe_log_path(
    filename_or_path: Optional[str | Path] = None,
    *,
    allowed_dir: Optional[Path] = None,
) -> Path:
    """Resolve and strictly confine a log file path inside allowed_dir (default: get_logs_dir()).

    Rejects path traversal ('..'), symlinks escaping allowed_dir, and non-whitelisted extensions.
    """
    base_dir = (allowed_dir or get_logs_dir()).resolve()
    raw = str(filename_or_path or "monika.log").strip() or "monika.log"
    candidate_raw = Path(raw)

    if ".." in candidate_raw.parts:
        raise PermissionError("Path traversal '..' rejected in log path.")

    if candidate_raw.is_absolute():
        target = candidate_raw
    else:
        target = base_dir / candidate_raw.name if len(candidate_raw.parts) <= 1 else base_dir / candidate_raw

    if target.is_symlink():
        resolved_link = target.resolve()
        if not resolved_link.is_relative_to(base_dir):
            raise PermissionError("Symlink log target escapes logs directory.")
        target = resolved_link
    else:
        target = target.resolve()

    if not target.is_relative_to(base_dir):
        raise PermissionError(f"Log path '{raw}' is outside allowed logs directory.")

    if target.suffix.lower() not in ALLOWED_LOG_EXTENSIONS:
        raise ValueError(f"Unsupported log extension '{target.suffix}'. Allowed: {ALLOWED_LOG_EXTENSIONS}")

    return target


def _truncate_and_redact(raw_line: str) -> str:
    stripped = raw_line.rstrip("\r\n")
    if len(stripped) > MAX_LOG_LINE_BYTES:
        stripped = stripped[: MAX_LOG_LINE_BYTES - 15] + "...[truncated]"
    return redact_sensitive_text(stripped)


class LogStreamer:
    """Asynchronous file tailer for streaming runtime logs with strict confinement and redaction."""

    def __init__(
        self,
        log_path: Path,
        min_level: str = "INFO",
        *,
        allowed_dir: Optional[Path] = None,
        enforce_logs_dir: bool = False,
    ) -> None:
        raw_path = Path(log_path)
        if enforce_logs_dir or allowed_dir is not None:
            self.log_path = resolve_safe_log_path(raw_path, allowed_dir=allowed_dir)
        else:
            if ".." in raw_path.parts:
                raise PermissionError("Path traversal '..' rejected in log path.")
            resolved = raw_path.resolve()
            if resolved.suffix.lower() not in ALLOWED_LOG_EXTENSIONS:
                raise ValueError(f"Unsupported log extension '{resolved.suffix}'.")
            self.log_path = resolved

        self.min_level_val = LOG_LEVEL_ORDER.get(min_level.upper(), 20)
        self._last_position: int = 0
        self._last_inode: Optional[Tuple[int, int]] = None
        self._stopped: bool = False

    def stop(self) -> None:
        self._stopped = True

    def should_emit(self, line: str) -> bool:
        line_lvl = parse_log_line_level(line)
        line_val = LOG_LEVEL_ORDER.get(line_lvl.upper(), 20)
        return line_val >= self.min_level_val

    def _read_chunk(self, position: int, max_lines: int) -> Tuple[List[str], int]:
        """Read appended lines synchronously inside worker thread, detecting rotation/truncation."""
        if not self.log_path.exists():
            return [], position

        try:
            st = self.log_path.stat()
        except OSError:
            return [], position

        current_inode = (int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)))
        current_size = int(st.st_size)

        # Detect file truncation or rotation (inode change)
        if current_size < position or (
            self._last_inode is not None and current_inode != (0, 0) and current_inode != self._last_inode
        ):
            position = 0
        self._last_inode = current_inode

        lines: List[str] = []
        new_pos = position

        if current_size > position:
            try:
                with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(position)
                    while len(lines) < max_lines:
                        line = f.readline()
                        if not line:
                            break
                        if self.should_emit(line):
                            lines.append(_truncate_and_redact(line))
                    new_pos = f.tell()
            except OSError as exc:
                logger.debug("[LogStreamer] Error reading log file: %s", exc)

        return lines, new_pos

    async def tail(
        self,
        poll_interval_seconds: float = 0.5,
        max_lines_per_tick: int = DEFAULT_MAX_LINES_PER_TICK,
    ) -> AsyncGenerator[str, None]:
        """Yield redacted log lines appended to log_path, re-raising CancelledError cleanly."""
        interval = max(0.02, float(poll_interval_seconds))
        cap = max(1, min(int(max_lines_per_tick), 500))

        def _init_stat() -> tuple[int, Optional[Tuple[int, int]]]:
            if not self.log_path.exists():
                return 0, None
            st = self.log_path.stat()
            return int(st.st_size), (int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)))

        try:
            self._last_position, self._last_inode = await asyncio.to_thread(_init_stat)
        except OSError:
            self._last_position = 0
            self._last_inode = None

        while not self._stopped:
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                self._stopped = True
                raise

            lines, self._last_position = await asyncio.to_thread(self._read_chunk, self._last_position, cap)
            for line in lines:
                yield line


class LogStreamService:
    """Application facade for listing safe log files, reading redacted snapshots, and live tailing."""

    @staticmethod
    def list_available_logs(*, allowed_dir: Optional[Path] = None) -> list[str]:
        base = (allowed_dir or get_logs_dir()).resolve()
        if not base.exists():
            return []
        files = [
            p.name
            for p in sorted(base.iterdir())
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in ALLOWED_LOG_EXTENSIONS
        ]
        return files

    @staticmethod
    def _pick_default_log_file(base_dir: Path) -> Path:
        for preferred in ("monika.log", "agent_runtime.log", "trading_agent.log"):
            cand = base_dir / preferred
            if cand.is_file() and not cand.is_symlink():
                return cand
        for p in sorted(base_dir.iterdir()) if base_dir.exists() else []:
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in ALLOWED_LOG_EXTENSIONS:
                return p
        return base_dir / "monika.log"

    @classmethod
    async def read_recent_lines(
        cls,
        *,
        filename: Optional[str] = None,
        min_level: str = "INFO",
        limit: int = 200,
        allowed_dir: Optional[Path] = None,
    ) -> dict[str, object]:
        base = (allowed_dir or get_logs_dir()).resolve()
        if filename:
            target = resolve_safe_log_path(filename, allowed_dir=base)
        else:
            target = resolve_safe_log_path(cls._pick_default_log_file(base), allowed_dir=base)

        capped_limit = max(1, min(int(limit), 1000))
        min_val = LOG_LEVEL_ORDER.get(min_level.upper(), 20)

        def _read_tail_sync() -> list[dict[str, str]]:
            if not target.exists():
                return []
            ring: deque[dict[str, str]] = deque(maxlen=capped_limit)
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    lvl = parse_log_line_level(raw_line)
                    if LOG_LEVEL_ORDER.get(lvl.upper(), 20) >= min_val:
                        ring.append({"level": lvl, "line": _truncate_and_redact(raw_line)})
            return list(ring)

        entries = await asyncio.to_thread(_read_tail_sync)
        available = await asyncio.to_thread(lambda: cls.list_available_logs(allowed_dir=base))
        return {
            "file": target.name,
            "available_files": available,
            "min_level": min_level.upper(),
            "count": len(entries),
            "lines": entries,
        }

    @classmethod
    def create_streamer(
        cls,
        *,
        filename: Optional[str] = None,
        min_level: str = "INFO",
        allowed_dir: Optional[Path] = None,
    ) -> LogStreamer:
        base = (allowed_dir or get_logs_dir()).resolve()
        target = (
            resolve_safe_log_path(filename, allowed_dir=base)
            if filename
            else resolve_safe_log_path(cls._pick_default_log_file(base), allowed_dir=base)
        )
        return LogStreamer(target, min_level=min_level, allowed_dir=base, enforce_logs_dir=True)


__all__ = [
    "ALLOWED_LOG_EXTENSIONS",
    "LOG_LEVEL_ORDER",
    "LogStreamService",
    "LogStreamer",
    "MAX_LOG_LINE_BYTES",
    "parse_log_line_level",
    "resolve_safe_log_path",
]
