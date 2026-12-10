# ==============================================================================
# File: logging_observability/activity_logger.py
# ==============================================================================

"""
Activity Logger: Unified Structured Logging (Python logging stdlib & DB `activity_log`).

Dual functionality:
1. File/Console Log: Asynchronous rotatable stream for runtime operations.
2. DB ActivityLog: Structured persistence for dashboard metrics and Telegram bot history.
"""

import asyncio
import logging
import logging.handlers
import os
import queue
from datetime import datetime, timezone, UTC
from typing import Optional

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.paths import load_monika_dotenv

load_monika_dotenv()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CATEGORIES = frozenset({"trading", "analysis", "risk", "system", "scraping", "telegram"})
LOG_FORMAT_FILE = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
LOG_FORMAT_CONSOLE = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------------------
# 1. Python stdlib logging setup
# ---------------------------------------------------------------------------

from monika.core.security.log_redactor import RedactingFormatter


def configure_suppressed_logger() -> logging.Logger:
    """Attach a NullHandler and honor MONIKA_TRACE_SUPPRESSED without importing logging from monika.__init__."""
    suppressed = logging.getLogger("monika.suppressed")
    suppressed.propagate = False
    if not suppressed.handlers:
        suppressed.addHandler(logging.NullHandler())
    if os.environ.get("MONIKA_TRACE_SUPPRESSED") != "1":
        suppressed.setLevel(logging.CRITICAL)
    else:
        suppressed.setLevel(logging.DEBUG)
    return suppressed


configure_suppressed_logger()


def _close_and_clear_handlers(logger: logging.Logger) -> None:
    retained: list[logging.Handler] = []
    for h in list(logger.handlers):
        if type(h).__module__.startswith("_pytest"):
            retained.append(h)
            continue
        try:
            h.close()
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
    logger.handlers[:] = retained


class LoggingRuntime:
    """Manages process logging worker runtime and background thread listeners."""

    queue_listener: logging.handlers.QueueListener | None = None

    @classmethod
    def stop_listener(cls) -> None:
        if cls.queue_listener is not None:
            try:
                cls.queue_listener.stop()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            cls.queue_listener = None


def shutdown_logging() -> None:
    """Stop the background QueueListener worker thread cleanly."""
    LoggingRuntime.stop_listener()
    _close_and_clear_handlers(logging.getLogger())
    _close_and_clear_handlers(logging.getLogger("TradingAgent"))


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Windows-safe rotating file handler that gracefully handles WinError 32 PermissionError during rotation."""

    def doRollover(self):
        try:
            super().doRollover()
        except PermissionError, OSError:
            # Another process holds an open file handle on Windows.
            # Continue writing to active file stream without crashing until handle is freed.
            logging.getLogger("monika.suppressed").debug("suppressed")


def setup_logging(
    log_dir: str = "logs",
    level: int = logging.INFO,
    max_bytes: int = 10 * 1024 * 1024,  # 10 MB per file
    backup_count: int = 5,
) -> logging.Logger:
    """
    Setup root logger with non-blocking QueueHandler and RedactingFormatter.
    Dipanggil sekali saat aplikasi startup.
    """
    has_capture_handler = any("LogCaptureHandler" in type(h).__name__ for h in logging.getLogger().handlers)
    isolate_logs = has_capture_handler or os.environ.get("MONIKA_ISOLATE_LOGS") == "1"
    if isolate_logs:
        from pathlib import Path
        from monika.core.paths import get_logs_dir

        if log_dir == "logs" or Path(log_dir).resolve() in {Path("logs").resolve(), get_logs_dir().resolve()}:
            log_dir = os.path.join(log_dir, "test_runs")

    os.makedirs(log_dir, exist_ok=True)

    # Stop existing listener if re-initializing
    shutdown_logging()

    root = logging.getLogger("TradingAgent")
    root.setLevel(level)

    root.propagate = bool(has_capture_handler)
    _close_and_clear_handlers(root)

    # Root logger setup so third-party loggers (httpx, telegram, httpcore, etc.)
    # inherit standard format and RedactingFormatter
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    _close_and_clear_handlers(root_logger)

    # --- Real file handler (rotating) ---
    try:
        from concurrent_log_handler import ConcurrentRotatingFileHandler as _RotHandler
    except ImportError:
        _RotHandler = _SafeRotatingFileHandler

    file_handler = _RotHandler(
        filename=os.path.join(log_dir, "agent.log"),
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(RedactingFormatter(LOG_FORMAT_FILE, datefmt=DATE_FORMAT))

    # Separate error-only file for quick issue scanning
    error_handler = _RotHandler(
        filename=os.path.join(log_dir, "errors.log"),
        maxBytes=max_bytes,
        backupCount=3,
        encoding="utf-8",
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(RedactingFormatter(LOG_FORMAT_FILE, datefmt=DATE_FORMAT))

    # --- Console handler ---
    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(RedactingFormatter(LOG_FORMAT_CONSOLE, datefmt=DATE_FORMAT))

    # Non-blocking QueueHandler / QueueListener (I3 & H7)
    if has_capture_handler:
        root.addHandler(file_handler)
        root.addHandler(error_handler)
        root.addHandler(console)

        root_logger.addHandler(file_handler)
        root_logger.addHandler(error_handler)
        root_logger.addHandler(console)
    else:
        log_queue: queue.Queue = queue.Queue(maxsize=10000)
        queue_handler = logging.handlers.QueueHandler(log_queue)
        root.addHandler(queue_handler)
        root_logger.addHandler(queue_handler)

        LoggingRuntime.queue_listener = logging.handlers.QueueListener(
            log_queue, file_handler, error_handler, console, respect_handler_level=True
        )
        LoggingRuntime.queue_listener.start()

    # Mute noisy third-party loggers to eliminate polling log spam
    if not has_capture_handler:
        for noisy_logger in ("httpx", "httpcore", "asyncpg", "apscheduler", "urllib3", "watchfiles"):
            logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    root.info(f"Logging initialized. Log dir: {os.path.abspath(log_dir)}")
    return root


# ---------------------------------------------------------------------------
# 2. DB ActivityLog writer
# ---------------------------------------------------------------------------


class ActivityLogger(metaclass=ContainerSingletonMeta):
    """
    Penulis log asinkron ke DB `activity_log`.
    Didesain non-blocking, exception di-handle internal agar tidak mengganggu logika utama.
    """

    _singleton_key = "singleton:activity_logger"

    @classmethod
    def get_instance(cls) -> "ActivityLogger":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def __init__(self):
        self._logger = logging.getLogger("TradingAgent.ActivityLogger")

    async def log(
        self,
        category: str,
        description: str,
        related_id: int | None = None,
        actor: str = "system",
        session=None,
    ) -> int | None:
        """Catat satu entri aktivitas ke DB."""
        if category not in CATEGORIES:
            self._logger.warning(f"Unknown activity category: {category}")
            category = "system"

        try:
            from monika.core.telemetry.sinks import get_telemetry_sink

            sink = get_telemetry_sink()
            if sink is None:
                return None
            return await sink.persist_activity(
                category=category,
                description=description,
                related_id=related_id,
                actor=actor,
                session=session,
            )
        except Exception as e:
            self._logger.error(f"ActivityLogger sink write failed: {e}")
            return None

    # Category shortcuts
    async def trading(
        self, description: str, related_id: int | None = None, actor: str = "system", session=None
    ) -> int | None:
        self._logger.info(f"[TRADING] {description}")
        return await self.log("trading", description, related_id, actor, session=session)

    async def analysis(
        self, description: str, related_id: int | None = None, actor: str = "ai_agent", session=None
    ) -> int | None:
        self._logger.info(f"[ANALYSIS] {description}")
        return await self.log("analysis", description, related_id, actor, session=session)

    async def risk(
        self, description: str, related_id: int | None = None, actor: str = "risk_gate", session=None
    ) -> int | None:
        self._logger.warning(f"[RISK] {description}")
        return await self.log("risk", description, related_id, actor, session=session)

    async def system(
        self, description: str, related_id: int | None = None, actor: str = "system", session=None
    ) -> int | None:
        self._logger.info(f"[SYSTEM] {description}")
        return await self.log("system", description, related_id, actor, session=session)

    async def scraping(
        self, description: str, related_id: int | None = None, actor: str = "scraper", session=None
    ) -> int | None:
        self._logger.debug(f"[SCRAPING] {description}")
        return await self.log("scraping", description, related_id, actor, session=session)

    async def telegram(
        self, description: str, related_id: int | None = None, actor: str = "telegram", session=None
    ) -> int | None:
        self._logger.info(f"[TELEGRAM] {description}")
        return await self.log("telegram", description, related_id, actor, session=session)

    async def log_fallback_event(
        self,
        task_role: str,
        from_slot: str,
        from_model: str,
        to_slot: str,
        to_model: str,
        reason: str,
        cycle_id: str | None = None,
        session=None,
    ) -> int | None:
        """
        Catat peristiwa failover/fallback LLM ke ActivityLog DB dan file logger.
        Menyediakan audit trail waktu-nyata untuk degradasi keandalan provider.
        """
        desc = (
            f"[LLM FALLBACK] Role '{task_role}' failed on slot '{from_slot}' ({from_model}) "
            f"-> falling back to slot '{to_slot}' ({to_model}). Reason: {reason}"
        )
        if cycle_id:
            desc += f" [Cycle: {cycle_id}]"
        self._logger.warning(desc)
        return await self.log(
            category="system",
            description=desc,
            actor="failover_engine",
            session=session,
        )

    # Bulk write (for batch inserts)
    async def bulk(self, entries: list[dict], session=None) -> int:
        """Catat banyak entri sekaligus dalam 1 transaksi (batch)."""
        if not entries:
            return 0
        try:
            from monika.core.telemetry.sinks import get_telemetry_sink

            sink = get_telemetry_sink()
            if sink is None:
                return 0
            return await sink.persist_activity_bulk(entries, session=session)
        except Exception as e:
            self._logger.error(f"ActivityLogger bulk write failed: {e}")
            return 0


def get_activity_logger() -> ActivityLogger:
    """Mendapatkan singleton instance `ActivityLogger`."""
    return ActivityLogger.get_instance()
