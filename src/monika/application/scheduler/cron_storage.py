# ==============================================================================
# File: scheduler/cron_storage.py
# ==============================================================================

"""Persistent SQLite storage schema, schedule parsing, and job record models for UnifiedCronEngine."""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from monika.application.scheduler.cron_nlp_parser import parse_natural_schedule
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.Scheduler.UnifiedCronEngine")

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

ALLOWED_CRON_CAPABILITY_SCOPES = frozenset({"read_only", "analysis_only", "coding_readonly"})


class DeliveryStatus:
    PENDING = "PENDING"
    SENDING = "SENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class ScheduleParseResult(Tuple[float, str]):
    """Dual-compatibility return type acting as (timestamp, description) and numeric equality."""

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


@dataclass
class UnifiedCronJob:
    """Unified schema for scheduled background recurring tasks and one-shots."""

    job_id: str
    schedule_expression: str
    prompt: str
    name: str = ""
    target_delivery: str = "session"
    target_destination: Optional[str] = None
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
    """Computes next execution epoch timestamp for a 5-part cron expression in `tzid`."""
    try:
        tz = ZoneInfo(tzid or "UTC")
    except (ZoneInfoNotFoundError, Exception) as exc:
        raise ValueError(f"Invalid IANA timezone identifier '{tzid}': {exc}") from exc

    base_ts = from_ts or time.time()
    dt = datetime.datetime.fromtimestamp(base_ts, tz=tz)
    dt = dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)

    parts = cron_expr.strip().split()
    if len(parts) != 5:
        return base_ts + 3600.0

    min_part, hour_part, dom_part, month_part, dow_part = parts

    def _matches_field(val: int, pattern: str, is_dow: bool = False) -> bool:
        if pattern == "*":
            return True
        if pattern.startswith("*/"):
            step = int(pattern[2:])
            return (val % step) == 0
        if "," in pattern:
            return any(_matches_field(val, sp, is_dow) for sp in pattern.split(","))
        if "-" in pattern:
            low, high = map(int, pattern.split("-"))
            return low <= val <= high
        target = int(pattern)
        if is_dow and target == 7:
            target = 0
        return val == target

    max_minutes = 60 * 24 * 366
    for _ in range(max_minutes):
        iso_dow = dt.isoweekday()
        dow_0_based = 0 if iso_dow == 7 else iso_dow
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


def parse_cron_schedule_expression(
    expr: str,
    from_timestamp: Optional[float] = None,
    tzid: str = "UTC",
    min_interval_seconds: int = 0,
) -> Tuple[float, str]:
    """Parse relative duration, natural language, preset, or 5-part cron expression."""
    now = from_timestamp or time.time()
    expr_clean = expr.strip()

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

    cron_expr, interval_sec, description = parse_natural_schedule(expr_clean)
    if interval_sec is not None:
        if min_interval_seconds > 0 and interval_sec < min_interval_seconds:
            raise ValueError(f"Recurring cron interval {interval_sec}s is below minimum {min_interval_seconds}s.")
        return ScheduleParseResult(now + interval_sec, description)

    if cron_expr is not None:
        next_ts = compute_next_cron_timestamp(cron_expr, from_ts=now, tzid=tzid)
        return ScheduleParseResult(next_ts, description)

    logger.error(f"[UnifiedCronEngine] Unrecognized schedule '{expr}'.")
    raise ValueError(f"Unrecognized or invalid schedule expression: '{expr}'")


def get_cron_connection(db_path: str) -> sqlite3.Connection:
    """Return SQLite connection configured with WAL and 30s busy timeout."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def init_cron_db(db_path: str) -> None:
    """Initialize cron_jobs and outbox_deliveries tables with backward-compatible column migration."""
    db_dir = os.path.dirname(os.path.abspath(db_path))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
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
                logger.info(f"[UnifiedCronEngine] Migrating schema: adding missing column '{col_name}' to cron_jobs")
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


def row_to_cron_job(row: Any) -> UnifiedCronJob:
    """Convert a SQLite Row, dict, or tuple into a UnifiedCronJob instance."""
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
