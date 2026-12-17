# ==============================================================================
# File: scheduler/cron_storage.py
# ==============================================================================

"""Persistent storage schema models, schedule parsing, and DTO mapping for UnifiedCronEngine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import datetime
import json
import logging
import re
import time
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from monika.application.scheduler.cron_nlp_parser import parse_natural_schedule
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.domain.ports.runtime_stores_port import CronJobDTO

logger = logging.getLogger("TradingAgent.Scheduler.UnifiedCronEngine")

DEFAULT_CRON_DB: Optional[str] = None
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


class CronDeliveryStatus:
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
    task_role: str = "chat_medium"
    capability_scope: str = "read_only"
    metadata: Dict[str, Any] = field(default_factory=dict)


def compute_next_cron_timestamp(
    cron_expr: str,
    from_ts: Optional[float] = None,
    tzid: str = "UTC",
) -> float:
    """Compute next execution epoch timestamp for a 5-part cron expression in `tzid`."""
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


def cron_job_to_dto(job: UnifiedCronJob) -> CronJobDTO:
    """Convert domain `UnifiedCronJob` into persistence `CronJobDTO`."""
    return CronJobDTO(
        job_id=job.job_id,
        name=job.name,
        schedule_expression=job.schedule_expression,
        prompt=job.prompt,
        target_delivery=job.target_delivery,
        target_destination=job.target_destination,
        workdir=job.workdir,
        monitor_script=job.monitor_script,
        last_monitor_hash=job.last_monitor_hash,
        next_run_at=float(job.next_run_at),
        last_run_at=job.last_run_at,
        last_exit_code=job.last_exit_code,
        last_output=job.last_output,
        is_active=bool(job.is_active),
        no_agent=bool(job.no_agent),
        pending_slot=bool(job.pending_slot),
        timeout_seconds=float(job.timeout_seconds),
        metadata_json=json.dumps(job.metadata or {}),
    )


def dto_to_cron_job(dto: CronJobDTO) -> UnifiedCronJob:
    """Convert persistence `CronJobDTO` into `UnifiedCronJob`."""
    try:
        meta = json.loads(dto.metadata_json or "{}") if dto.metadata_json else {}
    except json.JSONDecodeError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return UnifiedCronJob(
        job_id=dto.job_id,
        name=dto.name or dto.job_id,
        schedule_expression=dto.schedule_expression,
        prompt=dto.prompt,
        target_delivery=dto.target_delivery,
        target_destination=dto.target_destination,
        workdir=dto.workdir,
        monitor_script=dto.monitor_script,
        last_monitor_hash=dto.last_monitor_hash,
        next_run_at=float(dto.next_run_at),
        last_run_at=dto.last_run_at,
        last_exit_code=dto.last_exit_code,
        last_output=dto.last_output,
        is_active=bool(dto.is_active),
        no_agent=bool(dto.no_agent),
        pending_slot=bool(dto.pending_slot),
        timeout_seconds=float(dto.timeout_seconds or 300.0),
        task_role=resolve_canonical_task_role(str(meta.get("task_role") or "chat_medium"), warn=False),
        capability_scope=str(meta.get("capability_scope") or "read_only"),
        metadata=meta,
    )


def row_to_cron_job(row: Any) -> UnifiedCronJob:
    """Convert a `CronJobDTO`, mapping, or tuple into a `UnifiedCronJob` instance."""
    if isinstance(row, CronJobDTO):
        return dto_to_cron_job(row)
    if isinstance(row, Mapping):
        d = dict(row)
        raw_meta = d.get("metadata_json")
        if isinstance(raw_meta, str):
            meta = json.loads(raw_meta or "{}")
        else:
            meta = dict(d.get("metadata") or {})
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
            task_role=resolve_canonical_task_role(str(meta.get("task_role") or "chat_medium"), warn=False),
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
        task_role=resolve_canonical_task_role(str(meta_tuple.get("task_role") or "chat_medium"), warn=False),
        capability_scope=str(meta_tuple.get("capability_scope") or "read_only"),
        metadata=meta_tuple,
    )
