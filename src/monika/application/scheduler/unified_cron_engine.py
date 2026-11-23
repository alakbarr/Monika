# ==============================================================================
# File: scheduler/unified_cron_engine.py
# ==============================================================================

"""
Unified Cron Engine & Autonomous Task Orchestrator for Monika.
Combines at-most-once invariant execution, natural language schedule expressions,
trading market session presets, zero-cost monitor hashing (token suppression),
and multi-channel dispatch delivery (CLI, Telegram, Discord, Webhook, Log).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from monika.application.scheduler.cron_nlp_parser import MARKET_SESSIONS_UTC, parse_natural_schedule
from monika.core.config.role_profiles import resolve_canonical_task_role

logger = logging.getLogger("TradingAgent.Scheduler.UnifiedCronEngine")

from monika.core.paths import get_data_dir

DEFAULT_CRON_DB = str(get_data_dir() / "universal_cron.db")
DELIVERY_LEASE_SECONDS = 300.0

CRON_JOB_COLUMNS = (
    "job_id",
    "name",
    "schedule_expression",
    "prompt",
    "target_delivery",
    "target_destination",
    "workdir",
    "monitor_script",
    "last_monitor_hash",
    "next_run_at",
    "last_run_at",
    "last_exit_code",
    "last_output",
    "is_active",
    "no_agent",
    "pending_slot",
    "timeout_seconds",
    "metadata_json",
)
CRON_JOB_SELECT_COLS = ", ".join(CRON_JOB_COLUMNS)


class DeliveryStatus:
    PENDING = "PENDING"
    SENDING = "SENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class ScheduleParseResult(Tuple[float, str]):
    """
    Dual-compatibility return type: behaves both as a 2-tuple (timestamp, description)
    and evaluates equality directly against numeric timestamps for backward compatibility.
    """

    def __new__(cls, timestamp: float, description: str = "") -> "ScheduleParseResult":
        return super().__new__(cls, (float(timestamp), str(description)))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (int, float)):
            return self[0] == other
        return super().__eq__(other)

    def __hash__(self) -> int:
        return super().__hash__()

    @property
    def timestamp(self) -> float:
        return self[0]

    @property
    def description(self) -> str:
        return self[1]


# Safety blocklist against destructive host commands in scheduled tasks
_ANTI_SUICIDE_PATTERNS = [
    re.compile(r"\brm\s+-(?:r|f|rf|fr)\s+(?:/|~|\$HOME|trading-agent|\*)", re.IGNORECASE),
    re.compile(r"\bdel\s+/[fs]\s+c:\\", re.IGNORECASE),
    re.compile(r"\bkill\s+-9\b|\bkillall\b|\btaskkill\s+/[fF]\b", re.IGNORECASE),
    re.compile(r"\b(format|mkfs)\s+[a-z]:|\b(shutdown|reboot|poweroff|halt)\b", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\|\:&\s*\};:", re.IGNORECASE),
]


ALLOWED_CRON_CAPABILITY_SCOPES = frozenset({"read_only", "analysis_only", "coding_readonly"})


@dataclass
class UnifiedCronJob:
    """Unified schema for scheduled background recurring tasks and one-shots."""

    job_id: str
    schedule_expression: str
    prompt: str
    name: str = ""
    target_delivery: str = "session"  # 'session', 'telegram', 'discord', 'webhook', 'cli', 'log'
    target_destination: Optional[str] = None  # chat_id, webhook_url, or channel
    workdir: Optional[str] = None
    monitor_script: Optional[str] = None
    last_monitor_hash: Optional[str] = None
    next_run_at: float = 0.0
    last_run_at: Optional[float] = None
    last_exit_code: Optional[int] = None
    last_output: Optional[str] = None
    is_active: bool = True
    no_agent: bool = False
    pending_slot: bool = False
    timeout_seconds: float = 300.0
    task_role: str = "chat_interactive_balanced"
    capability_scope: str = "read_only"
    metadata: Dict[str, Any] = field(default_factory=dict)


def compute_next_cron_timestamp(
    cron_expr: str,
    from_ts: Optional[float] = None,
    tzid: str = "UTC",
) -> float:
    """
    Computes next execution epoch timestamp for a standard 5-part cron expression
    in the given IANA timezone (`tzid`, default `UTC`).
    Format: 'minute hour day_of_month month day_of_week' (0-6 Sunday to Saturday, or 1-5 Mon-Fri).
    Uses lightweight forward scanning up to 366 days.
    """
    try:
        tz = ZoneInfo(tzid or "UTC")
    except (ZoneInfoNotFoundError, Exception) as exc:
        raise ValueError(f"Invalid IANA timezone identifier '{tzid}': {exc}") from exc

    base_ts = from_ts or time.time()
    dt = datetime.datetime.fromtimestamp(base_ts, tz=tz)
    # Start looking from the next whole minute
    dt = dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)

    parts = cron_expr.strip().split()
    if len(parts) != 5:
        # Fallback to 1 hour if expression is malformed
        return base_ts + 3600.0

    min_part, hour_part, dom_part, month_part, dow_part = parts

    def _matches_field(val: int, pattern: str, is_dow: bool = False) -> bool:
        if pattern == "*":
            return True
        if pattern.startswith("*/"):
            step = int(pattern[2:])
            return (val % step) == 0
        if "," in pattern:
            subparts = pattern.split(",")
            return any(_matches_field(val, sp, is_dow) for sp in subparts)
        if "-" in pattern:
            low, high = map(int, pattern.split("-"))
            return low <= val <= high
        # Direct number match
        target = int(pattern)
        if is_dow and target == 7:
            target = 0  # 7 represents Sunday in some systems
        return val == target

    # Forward search up to 525,600 minutes (1 year)
    max_minutes = 60 * 24 * 366
    for _ in range(max_minutes):
        iso_dow = dt.isoweekday()  # 1 (Monday) to 7 (Sunday)
        dow_0_based = 0 if iso_dow == 7 else iso_dow  # 0 is Sunday, 1 is Monday ... 6 is Saturday

        if (
            _matches_field(dt.month, month_part)
            and _matches_field(dt.day, dom_part)
            and (_matches_field(iso_dow, dow_part, is_dow=True) or _matches_field(dow_0_based, dow_part, is_dow=True))
            and _matches_field(dt.hour, hour_part)
            and _matches_field(dt.minute, min_part)
        ):
            return dt.timestamp()

        dt += datetime.timedelta(minutes=1)

    return base_ts + 3600.0


class UnifiedCronEngine(metaclass=ContainerSingletonMeta):
    """
    Centralized Cron Engine unifying natural language scheduling,
    market session triggers, at-most-once execution guarantees,
    token-saving output hashing, and multi-channel result dispatch.
    """

    _singleton_key = "singleton:unified_cron_engine"

    def __init__(
        self,
        db_path: str = DEFAULT_CRON_DB,
        tick_interval_seconds: float = 15.0,
        loop: Optional[asyncio.AbstractEventLoop] = None,
        settings: Optional[Dict[str, Any]] = None,
    ):
        self.db_path = db_path
        self.tick_interval_seconds = tick_interval_seconds
        self.settings: Dict[str, Any] = settings if isinstance(settings, dict) else {}
        self._allow_shell_execution: bool = bool((self.settings.get("cron") or {}).get("allow_shell_execution", False))
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = loop
        self._is_running = False
        self._worker_thread: Optional[threading.Thread] = None
        self._outbox_thread: Optional[threading.Thread] = None
        self._dispatch_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._execution_callbacks: List[Callable[[UnifiedCronJob], None]] = []
        self._running_jobs: Dict[str, float] = {}
        self._running_procs: Dict[str, subprocess.Popen[str]] = {}
        self._channel_dispatcher: Optional[Callable[[UnifiedCronJob, str], None]] = None
        self._wake_event = threading.Event()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Returns SQLite connection with WAL, busy_timeout=30s, and sqlite3.Row factory."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    def _init_db(self) -> None:
        """Initializes SQLite WAL database for persistent job registry with automated schema migration."""
        db_dir = os.path.dirname(os.path.abspath(self.db_path))
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=30000;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cron_jobs (
                    job_id TEXT PRIMARY KEY,
                    name TEXT,
                    schedule_expression TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    target_delivery TEXT NOT NULL,
                    target_destination TEXT,
                    workdir TEXT,
                    monitor_script TEXT,
                    last_monitor_hash TEXT,
                    next_run_at REAL NOT NULL,
                    last_run_at REAL,
                    last_exit_code INTEGER,
                    last_output TEXT,
                    is_active INTEGER DEFAULT 1,
                    no_agent INTEGER DEFAULT 0,
                    pending_slot INTEGER DEFAULT 0,
                    timeout_seconds REAL DEFAULT 300.0,
                    metadata_json TEXT
                )
            """)

            # Automated backward-compatible schema migration for legacy cron_jobs tables
            existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(cron_jobs)").fetchall()}
            expected_cols = {
                "name": "TEXT DEFAULT ''",
                "target_destination": "TEXT",
                "last_output": "TEXT",
                "pending_slot": "INTEGER DEFAULT 0",
                "timeout_seconds": "REAL DEFAULT 300.0",
                "no_agent": "INTEGER DEFAULT 0",
                "metadata_json": "TEXT",
                "workdir": "TEXT",
                "monitor_script": "TEXT",
                "last_monitor_hash": "TEXT",
                "last_run_at": "REAL",
                "last_exit_code": "INTEGER",
                "is_active": "INTEGER DEFAULT 1",
            }
            for col_name, col_def in expected_cols.items():
                if col_name not in existing_cols:
                    logger.info(
                        f"[UnifiedCronEngine] Migrating schema: adding missing column '{col_name}' to cron_jobs"
                    )
                    conn.execute(f"ALTER TABLE cron_jobs ADD COLUMN {col_name} {col_def};")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS outbox_deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    destination TEXT,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    lease_expires_at REAL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    retry_count INTEGER DEFAULT 0,
                    error_message TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outbox_status_lease ON outbox_deliveries(status, lease_expires_at);"
            )
            conn.commit()
        finally:
            conn.close()

    def parse_schedule_expression(
        self,
        expr: str,
        from_timestamp: Optional[float] = None,
        tzid: str = "UTC",
        min_interval_seconds: int = 0,
    ) -> Tuple[float, str]:
        """
        Parses schedule expression into (next_run_epoch, resolved_description).
        Supports:
          1. Relative durations ('30s', '15m', '2h', '1d')
          2. Natural language phrases ('every 5 minutes', 'hourly', 'every weekday at 08:30')
          3. Market session presets ('london_open', 'ny_open', 'tokyo_open', 'daily_close')
          4. 5-part cron expressions ('0 9 * * 1-5', '*/15 * * * *')
        """
        now = from_timestamp or time.time()
        expr_clean = expr.strip()

        # 1. Simple relative durations (e.g. '30m', '2h', 'every 5m', 'every 30s')
        rel_match = re.match(r"^(?:every\s+)?(\d+)\s*(s|sec|m|min|h|hr|d|day)s?$", expr_clean, re.IGNORECASE)

        if rel_match:
            val = int(rel_match.group(1))
            unit = rel_match.group(2).lower()
            multipliers = {
                "s": 1,
                "sec": 1,
                "m": 60,
                "min": 60,
                "h": 3600,
                "hr": 3600,
                "d": 86400,
                "day": 86400,
            }
            sec_delta = val * multipliers.get(unit, 60)
            if min_interval_seconds > 0 and sec_delta < min_interval_seconds:
                raise ValueError(f"Recurring cron interval {sec_delta}s is below minimum {min_interval_seconds}s.")
            return ScheduleParseResult(now + sec_delta, f"Interval: {val} {unit}")

        # 2. NLP and Market presets via cron_nlp_parser
        cron_expr, interval_sec, description = parse_natural_schedule(expr_clean)

        if interval_sec is not None:
            if min_interval_seconds > 0 and interval_sec < min_interval_seconds:
                raise ValueError(f"Recurring cron interval {interval_sec}s is below minimum {min_interval_seconds}s.")
            return ScheduleParseResult(now + interval_sec, description)

        if cron_expr is not None:
            next_ts = compute_next_cron_timestamp(cron_expr, from_ts=now, tzid=tzid)
            return ScheduleParseResult(next_ts, description)

        # Fail closed on unrecognized schedules
        logger.error(f"[UnifiedCronEngine] Unrecognized schedule '{expr}'.")
        raise ValueError(f"Unrecognized or invalid schedule expression: '{expr}'")

    def register_job(
        self,
        job_id: str,
        schedule_expression: str,
        prompt: str,
        name: str = "",
        target_delivery: str = "session",
        target_destination: Optional[str] = None,
        workdir: Optional[str] = None,
        monitor_script: Optional[str] = None,
        no_agent: bool = False,
        timeout_seconds: float = 300.0,
        metadata: Optional[Dict[str, Any]] = None,
        tzid: str = "UTC",
        caller_is_subagent: bool = False,
        task_role: str = "chat_interactive_balanced",
        capability_scope: str = "read_only",
    ) -> UnifiedCronJob:
        """
        Registers a new background job with safety checks and at-most-once semantics.
        """
        if caller_is_subagent:
            raise PermissionError("Subagents are not permitted to register cron jobs.")
        try:
            from monika.application.analysis.subagent.isolated_harness import _subagent_depth

            if _subagent_depth.get() > 0:
                raise PermissionError("Subagents are not permitted to register cron jobs.")
        except ImportError:
            logging.getLogger("monika.suppressed").debug("suppressed")

        # Validate destructive patterns + TerminalGuard hardline blocklist
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        if (monitor_script or no_agent) and not self._allow_shell_execution:
            raise PermissionError(
                "Shell execution in cron jobs is disabled by default (cron.allow_shell_execution=false)."
            )
        if workdir is not None and not os.path.isdir(workdir):
            raise ValueError(f"Invalid cron workdir '{workdir}': directory does not exist.")
        for label, candidate in (("prompt", prompt), ("monitor_script", monitor_script or "")):
            if candidate:
                blocked, reason = is_hardline_blocked_command(candidate)
                if blocked:
                    logger.error(f"[UnifiedCronEngine] Job '{job_id}' rejected by TerminalGuard ({label}): {reason}")
                    raise ValueError(f"prohibited destructive pattern detected in {label}: {reason}")
        for pat in _ANTI_SUICIDE_PATTERNS:
            if pat.search(prompt):
                logger.error(f"[UnifiedCronEngine] Job '{job_id}' rejected: prompt matches destructive pattern.")
                raise ValueError("prohibited destructive pattern detected in prompt.")
            if monitor_script and pat.search(monitor_script):
                logger.error(
                    f"[UnifiedCronEngine] Job '{job_id}' rejected: monitor_script matches destructive pattern."
                )
                raise ValueError("prohibited destructive pattern detected in monitor script.")

        normalized_scope = str(capability_scope or "read_only").strip().lower()
        if normalized_scope not in ALLOWED_CRON_CAPABILITY_SCOPES:
            raise ValueError(
                f"Invalid cron capability_scope '{capability_scope}'. Allowed: {sorted(ALLOWED_CRON_CAPABILITY_SCOPES)}"
            )
        raw_role = str(task_role or "chat_interactive_balanced").strip() or "chat_interactive_balanced"
        normalized_role = resolve_canonical_task_role(raw_role, warn=False)

        next_run, desc = self.parse_schedule_expression(
            schedule_expression,
            tzid=tzid,
            min_interval_seconds=60,
        )
        merged_meta = dict(metadata or {})
        merged_meta["tzid"] = tzid
        merged_meta["task_role"] = normalized_role
        merged_meta["capability_scope"] = normalized_scope

        job = UnifiedCronJob(
            job_id=job_id,
            name=name or job_id,
            schedule_expression=schedule_expression,
            prompt=prompt,
            target_delivery=target_delivery,
            target_destination=target_destination,
            workdir=workdir,
            monitor_script=monitor_script,
            next_run_at=next_run,
            is_active=True,
            no_agent=no_agent,
            timeout_seconds=timeout_seconds,
            task_role=normalized_role,
            capability_scope=normalized_scope,
            metadata=merged_meta,
        )

        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cron_jobs (
                        job_id, name, schedule_expression, prompt, target_delivery,
                        target_destination, workdir, monitor_script, last_monitor_hash,
                        next_run_at, last_run_at, last_exit_code, last_output, is_active,
                        no_agent, pending_slot, timeout_seconds, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job.job_id,
                        job.name,
                        job.schedule_expression,
                        job.prompt,
                        job.target_delivery,
                        job.target_destination,
                        job.workdir,
                        job.monitor_script,
                        job.last_monitor_hash,
                        job.next_run_at,
                        job.last_run_at,
                        job.last_exit_code,
                        job.last_output,
                        1 if job.is_active else 0,
                        1 if job.no_agent else 0,
                        0,
                        job.timeout_seconds,
                        json.dumps(job.metadata),
                    ),
                )
                conn.commit()
            finally:
                conn.close()

        logger.info(
            f"[UnifiedCronEngine] Registered job '{job_id}' ({desc}) -> Next run at "
            f"{datetime.datetime.fromtimestamp(next_run).strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
        self._wake_event.set()
        return job

    def unregister_job(self, job_id: str) -> bool:
        """Deletes a job from the database."""
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM cron_jobs WHERE job_id = ?", (job_id,))
                deleted = cursor.rowcount > 0
                conn.commit()
                return deleted
            finally:
                conn.close()

    def get_job(self, job_id: str) -> Optional[UnifiedCronJob]:
        """Retrieves a job by its unique ID."""
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(f"SELECT {CRON_JOB_SELECT_COLS} FROM cron_jobs WHERE job_id = ?", (job_id,))
                row = cursor.fetchone()
                if not row:
                    return None
                return self._row_to_job(row)
            finally:
                conn.close()

    def list_jobs(self, active_only: bool = False) -> List[UnifiedCronJob]:
        """Lists all registered jobs."""
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                query = f"SELECT {CRON_JOB_SELECT_COLS} FROM cron_jobs"
                if active_only:
                    query += " WHERE is_active = 1"
                query += " ORDER BY next_run_at ASC"
                cursor.execute(query)
                return [self._row_to_job(r) for r in cursor.fetchall()]
            finally:
                conn.close()

    def register_execution_callback(self, cb: Callable[[UnifiedCronJob], None]) -> None:
        """Registers a runner callback function for executing scheduled jobs."""
        self._execution_callbacks.append(cb)

    def set_channel_dispatcher(self, dispatcher: Callable[[UnifiedCronJob, str], None]) -> None:
        """Sets the multi-channel notification dispatcher for delivery results."""
        self._channel_dispatcher = dispatcher

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """Starts the background scheduler tick thread and outbox flusher."""
        with self._lock:
            if self._is_running:
                return
            if loop is not None:
                self._loop = loop
            elif self._loop is None:
                try:
                    self._loop = asyncio.get_running_loop()
                except RuntimeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            self._is_running = True
            if self._dispatch_executor is None or getattr(self._dispatch_executor, "_shutdown", False):
                self._dispatch_executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=8, thread_name_prefix="UnifiedCronWorker"
                )
            self._worker_thread = threading.Thread(target=self._tick_loop, daemon=True, name="UnifiedCronTick")
            self._worker_thread.start()
            self._outbox_thread = threading.Thread(
                target=self._run_outbox_flusher_loop, daemon=True, name="UnifiedCronOutbox"
            )
            self._outbox_thread.start()
        logger.info("[UnifiedCronEngine] Engine background ticker and outbox flusher started.")

    def stop(self) -> None:
        """Stops the background scheduler thread and outbox flusher."""
        with self._lock:
            self._is_running = False
            self._wake_event.set()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        if self._outbox_thread and self._outbox_thread.is_alive():
            self._outbox_thread.join(timeout=2.0)
        if self._dispatch_executor is not None:
            self._dispatch_executor.shutdown(wait=False)
            self._dispatch_executor = None
        logger.info("[UnifiedCronEngine] Engine background ticker stopped.")

    def close(self) -> None:
        """Closes workers and checkpoints WAL database."""
        self.stop()
        if self.db_path != ":memory:" and os.path.exists(self.db_path):
            try:
                conn = sqlite3.connect(self.db_path, timeout=30.0)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.close()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    def get_nearest_due_time(self) -> Optional[float]:
        """Query the earliest next_run_at timestamp among active, non-pending jobs."""
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT MIN(next_run_at) FROM cron_jobs WHERE is_active = 1 AND pending_slot = 0")
                row = cursor.fetchone()
                if row and row[0] is not None:
                    return float(row[0])
                return None
            finally:
                conn.close()

    def _tick_loop(self) -> None:
        """Main periodic evaluation loop with adaptive nearest-deadline timing."""
        last_prune_time = time.time()
        while self._is_running:
            self._wake_event.clear()
            try:
                self.check_hung_jobs()
                self._evaluate_due_jobs(async_dispatch=True)
                now_m = time.time()
                if (now_m - last_prune_time) >= 3600.0:
                    last_prune_time = now_m
                    self.prune_outbox()
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Error in tick loop: {exc}", exc_info=True)

            nearest = self.get_nearest_due_time()
            if nearest is not None:
                now = time.time()
                timeout = max(0.0, min(self.tick_interval_seconds, nearest - now))
            else:
                timeout = self.tick_interval_seconds

            self._wake_event.wait(timeout=timeout)

    def prune_outbox(self, max_age_seconds: float = 7 * 86400.0) -> int:
        """Prune outbox messages older than max_age_seconds to prevent unbounded growth."""
        cutoff = time.time() - max_age_seconds
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "DELETE FROM cron_outbox WHERE status IN ('sent', 'failed') AND created_at < ?",
                    (cutoff,),
                )
                deleted = cursor.rowcount
                conn.commit()
                return deleted
            except Exception as e:
                logger.debug(f"[UnifiedCronEngine] Prune outbox notice: {e}")
                return 0
            finally:
                conn.close()

    def _evaluate_due_jobs(self, async_dispatch: bool = False) -> None:
        """
        Finds due jobs and dispatches them under the strict At-Most-Once invariant:
        Updates next_run_at and sets pending_slot=1 in DB BEFORE dispatching.
        When async_dispatch=True (the default in _tick_loop), jobs are dispatched
        asynchronously to prevent blocking the ticker thread.
        """
        now = time.time()
        due_jobs: List[UnifiedCronJob] = []

        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    f"SELECT {CRON_JOB_SELECT_COLS} FROM cron_jobs WHERE is_active = 1 AND pending_slot = 0 AND next_run_at <= ?",
                    (now,),
                )
                rows = cursor.fetchall()

                for row in rows:
                    job = self._row_to_job(row)
                    # Advance next_run_at in DB before dispatching to eliminate duplicate runs
                    try:
                        job_tzid = job.metadata.get("tzid", "UTC") if isinstance(job.metadata, dict) else "UTC"
                        next_timestamp, _ = self.parse_schedule_expression(
                            job.schedule_expression, from_timestamp=now, tzid=job_tzid
                        )
                    except ValueError as parse_err:
                        logger.error(
                            f"[UnifiedCronEngine] Deactivating job '{job.job_id}': schedule expression '{job.schedule_expression}' cannot be parsed ({parse_err})."
                        )
                        cursor.execute(
                            "UPDATE cron_jobs SET is_active = 0, last_output = ? WHERE job_id = ?",
                            (
                                f"Deactivated due to invalid schedule expression: '{job.schedule_expression}'",
                                job.job_id,
                            ),
                        )
                        continue

                    cursor.execute(
                        """
                        UPDATE cron_jobs
                        SET next_run_at = ?, last_run_at = ?, pending_slot = 1
                        WHERE job_id = ?
                        """,
                        (next_timestamp, now, job.job_id),
                    )
                    due_jobs.append(job)

                conn.commit()
            finally:
                conn.close()

        # Dispatch due jobs
        for job in due_jobs:
            if async_dispatch:
                if self._dispatch_executor is not None:
                    self._dispatch_executor.submit(self._dispatch_job, job)
                else:
                    threading.Thread(target=self._dispatch_job, args=(job,), daemon=True).start()
            else:
                self._dispatch_job(job)

    def _dispatch_job(self, job: UnifiedCronJob) -> None:
        """
        Evaluates zero-cost monitor output hashing, then triggers execution callbacks.
        """
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        # 1. Zero-Cost Token Suppression check
        if job.monitor_script:
            if not self._allow_shell_execution:
                logger.error(
                    f"[UnifiedCronEngine] Refused monitor_script for '{job.job_id}': cron.allow_shell_execution=false"
                )
                self._release_pending_slot(
                    job.job_id, exit_code=-1, output="Blocked: cron.allow_shell_execution is false"
                )
                return
            blocked, reason = is_hardline_blocked_command(job.monitor_script)
            if blocked:
                logger.error(f"[UnifiedCronEngine] TerminalGuard blocked monitor_script '{job.job_id}': {reason}")
                self._release_pending_slot(job.job_id, exit_code=-1, output=f"Blocked by TerminalGuard: {reason}")
                return
            try:
                shell = ["powershell.exe", "-NoProfile", "-Command"] if sys.platform == "win32" else ["/bin/bash", "-c"]
                proc = subprocess.Popen(
                    shell + [job.monitor_script],
                    cwd=job.workdir or os.getcwd(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                with self._lock:
                    self._running_procs[job.job_id] = proc
                try:
                    stdout_val, _ = proc.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise
                finally:
                    with self._lock:
                        self._running_procs.pop(job.job_id, None)
                current_hash = hashlib.sha256((stdout_val or "").encode()).hexdigest()

                if job.last_monitor_hash and current_hash == job.last_monitor_hash:
                    logger.info(
                        f"[UnifiedCronEngine] Output hash unchanged for job '{job.job_id}'. "
                        "Skipping execution to suppress unnecessary token consumption."
                    )
                    self._release_pending_slot(job.job_id, exit_code=0, output="Skipped: Monitor hash unchanged.")
                    return

                # Record newly changed monitor hash
                with self._lock:
                    conn = self._get_connection()
                    try:
                        conn.execute(
                            "UPDATE cron_jobs SET last_monitor_hash = ? WHERE job_id = ?",
                            (current_hash, job.job_id),
                        )
                        conn.commit()
                    finally:
                        conn.close()
            except Exception as exc:
                logger.warning(f"[UnifiedCronEngine] Monitor script check failed for '{job.job_id}': {exc}")

        # 2. Track running status for watchdog
        with self._lock:
            self._running_jobs[job.job_id] = time.time()
        logger.info(f"[UnifiedCronEngine] Executing job '{job.job_id}' (Delivery: {job.target_delivery})")

        execution_output = ""
        exit_code = 0
        try:
            if self._execution_callbacks:
                for cb in self._execution_callbacks:
                    try:
                        res = cb(job)
                        if asyncio.iscoroutine(res):
                            target_loop = self._loop
                            if target_loop is not None and target_loop.is_running():
                                fut = asyncio.run_coroutine_threadsafe(res, target_loop)
                                res = fut.result(timeout=job.timeout_seconds)
                            else:
                                try:
                                    loop = asyncio.get_event_loop()
                                    if loop.is_running():
                                        fut = asyncio.run_coroutine_threadsafe(res, loop)
                                        res = fut.result(timeout=job.timeout_seconds)
                                    else:
                                        res = loop.run_until_complete(res)
                                except RuntimeError:
                                    res = asyncio.run(res)
                        if isinstance(res, str) and res:
                            execution_output = res
                    except Exception as cb_exc:
                        logger.error(f"[UnifiedCronEngine] Callback execution error for '{job.job_id}': {cb_exc}")
                        exit_code = 1
                        execution_output = str(cb_exc)
            elif not job.no_agent and job.prompt:
                # Scoped autonomous execution via UnifiedAgentLoop (fail-closed read-only & no broker writes)
                try:
                    from monika.application.agent.chat_tool_router import ChatToolRouter
                    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
                    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
                    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
                    from monika.application.analysis.tools.tool_executor import ToolExecutor
                    from monika.core.config.settings import load_settings
                    from monika.core.security.tool_classification import (
                        is_autonomous_cron_safe_tool,
                    )
                    from monika.application.bootstrap import resolve_port
                    from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
                    from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

                    model_gw = resolve_port("model_provider_port", ModelProviderGatewayPort)
                    research_store = resolve_port("scheduler_research_store", SchedulerResearchStorePort)

                    job_meta = job.metadata if isinstance(job.metadata, dict) else {}
                    scope = str(job.capability_scope or job_meta.get("capability_scope") or "read_only").strip().lower()
                    raw_role = (
                        str(job.task_role or job_meta.get("task_role") or "chat_interactive_balanced").strip()
                        or "chat_interactive_balanced"
                    )
                    role = resolve_canonical_task_role(raw_role, warn=False)
                    if scope not in ALLOWED_CRON_CAPABILITY_SCOPES:
                        raise PermissionError(
                            f"Autonomous cron job '{job.job_id}' rejected: unsupported capability_scope '{scope}'."
                        )

                    if (
                        role in ("coding_agent", "plan_architect", "code_reviewer", "repo_researcher")
                        or scope == "coding_readonly"
                    ):
                        domain_profile = "coding"
                    elif "research" in role:
                        domain_profile = "research"
                    else:
                        domain_profile = "trading"

                    settings = load_settings()
                    try:
                        client = model_gw.resolve_client_for_role(role, settings)
                    except Exception:
                        client = model_gw.resolve_client_for_role("chat_telegram", settings)

                    model_str = getattr(client, "model_name", None) or getattr(client, "model", None) or ""
                    prov_str = getattr(client, "provider_name", None) or ""
                    compiled = compile_four_block_prompt(
                        task_role=role,
                        domain_profile=domain_profile,
                        task_prompt=job.prompt,
                        extra_volatile=[
                            f"Autonomous Cron Job: {job.name or job.job_id} (scope={scope}; broker/file mutations forbidden)"
                        ],
                        settings=settings,
                        model_name=model_str if isinstance(model_str, str) else "",
                        provider_name=prov_str if isinstance(prov_str, str) else "",
                        include_skills_index=False,
                        include_workspace_instructions=(domain_profile == "coding"),
                    )

                    routed = list(
                        ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS)).route_tools_for_query(
                            job.prompt, domain=domain_profile
                        )
                    )[:16]
                    safe_tools = [
                        t_def
                        for t_def in routed
                        if is_autonomous_cron_safe_tool(
                            str(t_def.get("name") or (t_def.get("function") or {}).get("name") or "")
                        )
                    ]

                    cron_messages = compiled.apply_to_messages([], task_text=job.prompt)

                    async def _run_agent() -> str:
                        async with research_store.open_tx() as db_session:
                            db_tx: Any = db_session
                            tool_exec = ToolExecutor(db_tx, settings=settings, model_name=model_str or None)
                            harness = UnifiedAgentLoop(
                                llm_client=client,
                                tool_executor=tool_exec,
                                settings=settings,
                                max_tool_turns=6,
                                domain_profile=domain_profile,
                                task_role=role,
                                db_session=db_tx,
                                guard_context={
                                    "allow_broker_write": False,
                                    "autonomous_cron": True,
                                    "capability_scope": scope,
                                    "task_role": role,
                                    "domain_profile": domain_profile,
                                },
                            )
                            loop_res = await harness.run_loop(
                                session=db_tx,
                                system_prompt=compiled.system_prompt,
                                messages=cron_messages,
                                tools=safe_tools,
                                stage_name=f"cron_{domain_profile}",
                            )
                        if not loop_res.get("success", False):
                            raise RuntimeError(str(loop_res.get("error") or "cron agent execution failed"))
                        return str(loop_res.get("final_text") or "")

                    target_loop = self._loop
                    if target_loop is not None and target_loop.is_running():
                        fut = asyncio.run_coroutine_threadsafe(_run_agent(), target_loop)
                        execution_output = fut.result(timeout=job.timeout_seconds)
                    else:
                        try:
                            loop = asyncio.get_event_loop()
                            if loop.is_running():
                                fut = asyncio.run_coroutine_threadsafe(_run_agent(), loop)
                                execution_output = fut.result(timeout=job.timeout_seconds)
                            else:
                                execution_output = loop.run_until_complete(_run_agent())
                        except RuntimeError:
                            execution_output = asyncio.run(_run_agent())
                except Exception as agent_err:
                    logger.error(f"[UnifiedCronEngine] Headless agent turn error: {agent_err}")
                    exit_code = 1
                    execution_output = f"[ERROR]: {agent_err}"
            elif job.no_agent and job.prompt:
                if not self._allow_shell_execution:
                    exit_code = -1
                    execution_output = "[BLOCKED]: cron.allow_shell_execution is false"
                else:
                    blocked, reason = is_hardline_blocked_command(job.prompt)
                    if blocked:
                        exit_code = -1
                        execution_output = f"[BLOCKED by TerminalGuard]: {reason}"
                    else:
                        shell = (
                            ["powershell.exe", "-NoProfile", "-Command"]
                            if sys.platform == "win32"
                            else ["/bin/bash", "-c"]
                        )
                        proc = subprocess.Popen(
                            shell + [job.prompt],
                            cwd=job.workdir or os.getcwd(),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                        )
                        with self._lock:
                            self._running_procs[job.job_id] = proc
                        try:
                            stdout_val, stderr_val = proc.communicate(timeout=job.timeout_seconds)
                            exit_code = int(proc.returncode or 0)
                            execution_output = stdout_val if exit_code == 0 else f"{stdout_val}\n[ERROR]: {stderr_val}"
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.communicate()
                            exit_code = -1
                            execution_output = f"[TIMEOUT]: Job exceeded {job.timeout_seconds}s"
                        finally:
                            with self._lock:
                                self._running_procs.pop(job.job_id, None)

            if not execution_output and getattr(job, "last_output", None):
                execution_output = str(job.last_output)

            # Dispatch result to requested channel if configured via Outbox Delivery Lease
            if execution_output and job.target_delivery == "session":
                self.enqueue_session_cron_delivery(
                    job_id=job.job_id,
                    target_session_id=job.target_destination or "default",
                    payload=execution_output,
                )
            elif execution_output and job.target_delivery != "session":
                del_id = self.enqueue_outbox_delivery(
                    job_id=job.job_id,
                    channel=job.target_delivery,
                    destination=job.target_destination,
                    payload=execution_output,
                )
                try:
                    delivered = False
                    if self._channel_dispatcher:
                        self._channel_dispatcher(job, execution_output)
                        delivered = True
                    elif job.target_delivery == "telegram":
                        from monika.application.bootstrap import resolve_port
                        from monika.domain.ports.notification_port import NotificationPort

                        notifier: Any = resolve_port("notification_port", NotificationPort).create_notifier()
                        header = f"<b>[JADWAL OTOMATIS: {job.name or job.job_id}]</b>\n\n"
                        msg = header + execution_output
                        target_loop = self._loop
                        if target_loop is not None and target_loop.is_running():
                            fut = asyncio.run_coroutine_threadsafe(notifier.send(msg), target_loop)
                            fut.result(timeout=30.0)
                        else:
                            try:
                                loop = asyncio.get_event_loop()
                                if loop.is_running():
                                    fut = asyncio.run_coroutine_threadsafe(notifier.send(msg), loop)
                                    fut.result(timeout=30.0)
                                else:
                                    loop.run_until_complete(notifier.send(msg))
                            except RuntimeError:
                                asyncio.run(notifier.send(msg))
                        delivered = True
                    if delivered:
                        self.mark_outbox_sent(del_id)
                    else:
                        self.mark_outbox_failed(
                            del_id, f"No channel dispatcher configured for target_delivery='{job.target_delivery}'"
                        )
                except Exception as dist_exc:
                    logger.warning(f"[UnifiedCronEngine] Result dispatch error: {dist_exc}")
                    self.mark_outbox_failed(del_id, str(dist_exc))

        finally:
            with self._lock:
                self._running_jobs.pop(job.job_id, None)
            self._release_pending_slot(job.job_id, exit_code=exit_code, output=execution_output)

    def enqueue_session_cron_delivery(
        self,
        job_id: str,
        target_session_id: str,
        payload: str,
        db_path: Optional[Path] = None,
    ) -> str:
        """Persist a cron delivery targeting a HarnessState session steering queue."""
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

        delivery_id = f"cdel_{uuid.uuid4().hex[:12]}"
        now = datetime.datetime.now(datetime.UTC).isoformat()
        resolve_port("scheduler_research_store", SchedulerResearchStorePort).enqueue_cron_delivery(
            delivery_id=delivery_id,
            job_id=job_id,
            target_session_id=target_session_id or "default",
            payload_text=payload,
            created_at=now,
            db_path=db_path,
        )
        return delivery_id

    @classmethod
    def drain_cron_deliveries(
        cls,
        target_session_id: str,
        steering_queue: Optional[Any] = None,
        db_path: Optional[Path] = None,
    ) -> List[Dict[str, Any]]:
        """
        Drain pending `cron_deliveries` for `target_session_id` into `HarnessState.steering_queue`
        (or a deque/list) and mark them delivered.
        """
        from monika.application.agent.harness.harness_state import SteeringMessage
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort

        now = datetime.datetime.now(datetime.UTC).isoformat()
        records = resolve_port("scheduler_research_store", SchedulerResearchStorePort).drain_pending_cron_deliveries(
            target_session_id=target_session_id or "default",
            delivered_at=now,
            db_path=db_path,
        )
        drained: List[Dict[str, Any]] = []
        for rec in records:
            item = {
                "delivery_id": rec.delivery_id,
                "job_id": rec.job_id,
                "text": rec.text,
                "created_at": rec.created_at,
            }
            drained.append(item)
            if steering_queue is not None:
                msg = SteeringMessage(
                    content=f"[cron:{rec.job_id}] {rec.text}",
                    sender="cron",
                    mode="immediate",
                    source_channel="cron",
                )
                if hasattr(steering_queue, "enqueue_steering"):
                    steering_queue.enqueue_steering(msg)
                elif hasattr(steering_queue, "append"):
                    steering_queue.append(msg)
        return drained

    def enqueue_outbox_delivery(
        self,
        job_id: str,
        channel: str,
        destination: Optional[str],
        payload: str,
    ) -> str:
        """Enqueues an outbox delivery with initial PENDING status."""
        delivery_id = f"del_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    INSERT INTO outbox_deliveries (
                        delivery_id, job_id, channel, destination, payload,
                        status, lease_expires_at, created_at, updated_at, retry_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        delivery_id,
                        job_id,
                        channel,
                        destination,
                        payload,
                        DeliveryStatus.PENDING,
                        0.0,
                        now,
                        now,
                        0,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return delivery_id

    def acquire_outbox_lease(
        self,
        batch_size: int = 10,
        lease_seconds: float = DELIVERY_LEASE_SECONDS,
    ) -> List[Dict[str, Any]]:
        """
        Acquires lease on pending or expired sending deliveries.
        Returns list of delivery dictionaries.
        """
        now = time.time()
        new_expiry = now + lease_seconds
        deliveries = []

        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT delivery_id, job_id, channel, destination, payload, status, retry_count
                    FROM outbox_deliveries
                    WHERE (status = ? OR (status = ? AND lease_expires_at < ?) OR (status = ? AND retry_count < 3))
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (
                        DeliveryStatus.PENDING,
                        DeliveryStatus.SENDING,
                        now,
                        DeliveryStatus.FAILED,
                        batch_size,
                    ),
                )
                rows = cursor.fetchall()
                for row in rows:
                    del_id = row[0]
                    cursor.execute(
                        """
                        UPDATE outbox_deliveries
                        SET status = ?, lease_expires_at = ?, updated_at = ?
                        WHERE delivery_id = ?
                        """,
                        (DeliveryStatus.SENDING, new_expiry, now, del_id),
                    )
                    deliveries.append(
                        {
                            "delivery_id": del_id,
                            "job_id": row[1],
                            "channel": row[2],
                            "destination": row[3],
                            "payload": row[4],
                            "status": DeliveryStatus.SENDING,
                            "retry_count": row[6],
                        }
                    )
                conn.commit()
            finally:
                conn.close()

        return deliveries

    def mark_outbox_sent(self, delivery_id: str) -> None:
        """Marks outbox delivery as successfully delivered."""
        now = time.time()
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    UPDATE outbox_deliveries
                    SET status = ?, updated_at = ?, lease_expires_at = 0
                    WHERE delivery_id = ?
                    """,
                    (DeliveryStatus.SENT, now, delivery_id),
                )
                conn.commit()
            finally:
                conn.close()

    def mark_outbox_failed(self, delivery_id: str, error_message: str) -> None:
        """Marks outbox delivery as failed and increments retry count."""
        now = time.time()
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    UPDATE outbox_deliveries
                    SET status = ?, error_message = ?, retry_count = retry_count + 1,
                        updated_at = ?, lease_expires_at = 0
                    WHERE delivery_id = ?
                    """,
                    (DeliveryStatus.FAILED, error_message, now, delivery_id),
                )
                conn.commit()
            finally:
                conn.close()

    def _run_outbox_flusher_loop(self) -> None:
        """Background worker periodically flushing pending and failed outbox deliveries."""
        logger.info("[UnifiedCronEngine] Outbox delivery flusher loop started.")
        while self._is_running:
            try:
                self._flush_outbox()
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Error in outbox flusher loop: {exc}", exc_info=True)
            for _ in range(15):
                if not self._is_running:
                    break
                time.sleep(1.0)
        logger.info("[UnifiedCronEngine] Outbox delivery flusher loop stopped.")

    def _flush_outbox(self, batch_size: int = 10) -> int:
        """
        Acquires outbox leases and attempts delivery transmission for pending/retryable messages.
        Retries up to max_retries=3.
        """
        deliveries = self.acquire_outbox_lease(batch_size=batch_size, lease_seconds=DELIVERY_LEASE_SECONDS)
        if not deliveries:
            return 0

        flushed = 0
        for item in deliveries:
            del_id = item["delivery_id"]
            channel = item["channel"]
            payload = item["payload"]
            dest = item.get("destination")
            retry_count = item.get("retry_count", 0)

            if retry_count >= 3:
                self.mark_outbox_failed(del_id, f"Permanent delivery failure: exceeded max retries ({retry_count})")
                continue

            try:
                if self._channel_dispatcher:
                    job = self.get_job(item["job_id"]) or UnifiedCronJob(
                        job_id=item["job_id"],
                        schedule_expression="",
                        prompt="",
                        name=f"job_{item['job_id']}",
                        target_delivery=channel,
                        target_destination=dest,
                    )
                    self._channel_dispatcher(job, payload)
                elif channel == "telegram":
                    from monika.application.bootstrap import resolve_port
                    from monika.domain.ports.notification_port import NotificationPort

                    notifier: Any = resolve_port("notification_port", NotificationPort).create_notifier()
                    header = f"<b>[JADWAL OTOMATIS: {item['job_id']}]</b>\n\n"
                    msg = header + payload
                    target_loop = self._loop
                    if target_loop is not None and target_loop.is_running():
                        fut = asyncio.run_coroutine_threadsafe(notifier.send(msg), target_loop)
                        fut.result(timeout=30.0)
                    else:
                        try:
                            loop = asyncio.get_event_loop()
                            if loop.is_running():
                                fut = asyncio.run_coroutine_threadsafe(notifier.send(msg), loop)
                                fut.result(timeout=30.0)
                            else:
                                loop.run_until_complete(notifier.send(msg))
                        except RuntimeError:
                            asyncio.run(notifier.send(msg))
                elif channel in ("log", "cli"):
                    logger.info(f"[UnifiedCronEngine.Outbox] ({channel}) {payload}")
                else:
                    raise RuntimeError(f"Unsupported outbox channel '{channel}' with no dispatcher registered")
                self.mark_outbox_sent(del_id)
                flushed += 1
            except Exception as exc:
                logger.warning(f"[UnifiedCronEngine] Outbox delivery attempt failed for {del_id}: {exc}")
                self.mark_outbox_failed(del_id, str(exc))

        return flushed

    def _release_pending_slot(self, job_id: str, exit_code: int = 0, output: Optional[str] = None) -> None:
        """Releases pending lock and updates execution status in DB."""
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    UPDATE cron_jobs
                    SET pending_slot = 0, last_exit_code = ?, last_output = ?
                    WHERE job_id = ?
                    """,
                    (exit_code, output, job_id),
                )
                conn.commit()
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Failed releasing pending slot for '{job_id}': {exc}")
            finally:
                conn.close()

    def check_hung_jobs(self, max_runtime_sec: float = 600.0) -> List[str]:
        """
        Watchdog: Scans running jobs exceeding max_runtime_sec.
        Evicts them from tracking and marks timeout exit code (-1) in database.
        """
        now = time.time()
        hung_jobs: List[str] = []

        with self._lock:
            for job_id, start_time in list(self._running_jobs.items()):
                if now - start_time > max_runtime_sec:
                    hung_jobs.append(job_id)
                    logger.warning(
                        f"[UnifiedCronWatchdog] Job '{job_id}' hung (running for {now - start_time:.1f}s > {max_runtime_sec}s). "
                        "Evicting and recording timeout."
                    )
                    self._running_jobs.pop(job_id, None)
                    proc = self._running_procs.pop(job_id, None)
                    if proc is not None and proc.poll() is None:
                        try:
                            proc.kill()
                        except Exception as kill_err:
                            logger.error(
                                f"[UnifiedCronWatchdog] Failed killing hung process for '{job_id}': {kill_err}"
                            )

            if hung_jobs:
                try:
                    conn = self._get_connection()
                    for jid in hung_jobs:
                        conn.execute(
                            "UPDATE cron_jobs SET pending_slot = 0, last_exit_code = -1, last_output = 'Job timed out by watchdog' WHERE job_id = ?",
                            (jid,),
                        )
                    conn.commit()
                    conn.close()
                except Exception as exc:
                    logger.error(f"[UnifiedCronWatchdog] Failed updating hung jobs status: {exc}")

        return hung_jobs

    def _row_to_job(self, row: Any) -> UnifiedCronJob:
        """Converts raw SQLite row (tuple or sqlite3.Row) into UnifiedCronJob dataclass instance."""
        if isinstance(row, (sqlite3.Row, dict)):
            d = dict(row)
            meta = (
                json.loads(d.get("metadata_json") or "{}")
                if isinstance(d.get("metadata_json"), str)
                else (d.get("metadata") or {})
            )
            return UnifiedCronJob(
                job_id=str(d.get("job_id", "")),
                name=str(d.get("name") or d.get("job_id", "")),
                schedule_expression=str(d.get("schedule_expression", "")),
                prompt=str(d.get("prompt", "")),
                target_delivery=str(d.get("target_delivery", "session")),
                target_destination=d.get("target_destination"),
                workdir=d.get("workdir"),
                monitor_script=d.get("monitor_script"),
                last_monitor_hash=d.get("last_monitor_hash"),
                next_run_at=float(d.get("next_run_at", 0.0)),
                last_run_at=float(d["last_run_at"]) if d.get("last_run_at") is not None else None,
                last_exit_code=int(d["last_exit_code"]) if d.get("last_exit_code") is not None else None,
                last_output=d.get("last_output"),
                is_active=bool(d.get("is_active", 1)),
                no_agent=bool(d.get("no_agent", 0)),
                pending_slot=bool(d.get("pending_slot", 0)),
                timeout_seconds=float(d.get("timeout_seconds", 300.0)) if d.get("timeout_seconds") else 300.0,
                task_role=resolve_canonical_task_role(
                    str(meta.get("task_role") or "chat_interactive_balanced"), warn=False
                ),
                capability_scope=str(meta.get("capability_scope") or "read_only"),
                metadata=meta,
            )
        meta_tuple = json.loads(row[17]) if row[17] else {}
        return UnifiedCronJob(
            job_id=row[0],
            name=row[1] or row[0],
            schedule_expression=row[2],
            prompt=row[3],
            target_delivery=row[4],
            target_destination=row[5],
            workdir=row[6],
            monitor_script=row[7],
            last_monitor_hash=row[8],
            next_run_at=float(row[9]),
            last_run_at=float(row[10]) if row[10] is not None else None,
            last_exit_code=int(row[11]) if row[11] is not None else None,
            last_output=row[12],
            is_active=bool(row[13]),
            no_agent=bool(row[14]),
            pending_slot=bool(row[15]),
            timeout_seconds=float(row[16]) if row[16] else 300.0,
            task_role=resolve_canonical_task_role(
                str(meta_tuple.get("task_role") or "chat_interactive_balanced"), warn=False
            ),
            capability_scope=str(meta_tuple.get("capability_scope") or "read_only"),
            metadata=meta_tuple,
        )

    @classmethod
    def get_instance(cls, db_path: str = DEFAULT_CRON_DB) -> "UnifiedCronEngine":
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls(db_path=db_path),
        )

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_unified_cron_engine(db_path: str = DEFAULT_CRON_DB) -> UnifiedCronEngine:
    """Returns global singleton UnifiedCronEngine instance."""
    return UnifiedCronEngine.get_instance(db_path=db_path)


# Backward Compatibility Alias
CronJob = UnifiedCronJob
UniversalCronScheduler = UnifiedCronEngine
