# ==============================================================================
# File: analysis/tools/domain/cron_tool.py
# ==============================================================================

"""
Dynamic Recurring Cron Job & Background Schedule Tool for Monika.
Allows scheduling automated periodic tasks (e.g. daily COT reports,
hourly orderbook scans, news watchers) via conversational or programmatic calls.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from monika.core.container import resolve_port
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.domain.ports.runtime_stores_port import CronJobDTO, CronStorePort

logger = logging.getLogger("TradingAgent.Tools.Cron")

_INITIAL_CRON_FILE = "data/cron_schedules.json"
DEFAULT_CRON_FILE = _INITIAL_CRON_FILE


class CronActionInput(BaseModel):
    """Schema for scheduling dynamic recurring cron jobs."""

    action: str = Field(..., description="Action to perform: 'add', 'list', 'remove', or 'clear'.")
    name: Optional[str] = Field(
        None, description="Unique name identifier for the job (e.g. 'daily_cot_report', 'hourly_risk_audit')."
    )
    cron_expression: Optional[str] = Field(
        None,
        description="Standard 5-part cron expression (e.g. '0 9 * * 1-5' for 9 AM weekdays, '*/15 * * * *' for every 15 min).",
    )
    instruction: Optional[str] = Field(
        None, description="Instruction prompt or tool command to execute upon cron trigger."
    )
    description: Optional[str] = Field(None, description="Human-readable description of the schedule purpose.")
    timezone: str = Field(
        default="Asia/Jakarta", description="IANA timezone for cron_expression (default Asia/Jakarta WIB)."
    )
    target_delivery: Optional[str] = Field(
        default=None, description="Target delivery channel (e.g. 'telegram', 'session')."
    )
    launch_mission: bool = Field(default=False, description="Escalate triggered job to AutonomousMissionService.")


@dataclass
class CronJobRecord:
    name: str
    cron_expression: str
    instruction: str
    description: str
    enabled: bool
    created_at: float
    last_run_at: Optional[float] = None
    timezone: str = "Asia/Jakarta"
    target_delivery: Optional[str] = None
    launch_mission: bool = False


class CronRegistry:
    """Manages persistent recurring schedules via canonical CronStorePort (`cron_jobs`)."""

    def __init__(self, file_path: Optional[str] = None) -> None:
        effective = file_path
        if effective is None and DEFAULT_CRON_FILE != _INITIAL_CRON_FILE:
            effective = DEFAULT_CRON_FILE
        if effective is None or effective == _INITIAL_CRON_FILE:
            from monika.core.paths import get_data_dir

            self.db_path: Optional[str] = None
            self.file_path = str((get_data_dir() / "monika.db").resolve())
        else:
            p = Path(effective)
            if p.suffix.lower() == ".json":
                p = p.with_suffix(".db")
            self.db_path = str(p)
            self.file_path = self.db_path

    def _store(self) -> CronStorePort:
        store = resolve_port("cron_store", CronStorePort)
        store.ensure_store(self.db_path)
        return store

    @staticmethod
    def _dto_to_record(dto: CronJobDTO) -> CronJobRecord:
        try:
            meta = json.loads(dto.metadata_json or "{}") if dto.metadata_json else {}
        except json.JSONDecodeError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        return CronJobRecord(
            name=dto.name or dto.job_id,
            cron_expression=str(meta.get("original_cron_expression") or dto.schedule_expression),
            instruction=dto.prompt,
            description=str(meta.get("description") or ""),
            enabled=bool(dto.is_active),
            created_at=float(meta.get("created_at") or dto.next_run_at or 0.0),
            last_run_at=dto.last_run_at,
            timezone=str(meta.get("timezone") or meta.get("tzid") or "Asia/Jakarta"),
            target_delivery=dto.target_destination or dto.target_delivery,
            launch_mission=bool(meta.get("launch_mission", False)),
        )

    def add_job(
        self,
        name: Union[str, CronJobRecord],
        cron_expr: str = "",
        instruction: str = "",
        description: str = "",
        timezone: str = "Asia/Jakarta",
        target_delivery: Optional[str] = None,
        launch_mission: bool = False,
    ) -> CronJobRecord:
        if isinstance(name, CronJobRecord):
            job = name
        else:
            job = CronJobRecord(
                name=str(name).strip(),
                cron_expression=str(cron_expr).strip(),
                instruction=str(instruction).strip(),
                description=str(description).strip(),
                enabled=True,
                created_at=time.time(),
                timezone=timezone,
                target_delivery=target_delivery,
                launch_mission=launch_mission,
            )
        store = self._store()
        existing = store.get_job(job.name, db_path=self.db_path)
        meta: Dict[str, Any] = {}
        if existing and existing.metadata_json:
            try:
                parsed = json.loads(existing.metadata_json)
                if isinstance(parsed, dict):
                    meta.update(parsed)
            except json.JSONDecodeError as exc:
                logger.debug("[CronRegistry] Ignoring invalid existing metadata_json: %s", exc)
        meta.update(
            {
                "description": job.description,
                "created_at": job.created_at,
                "timezone": job.timezone,
                "original_cron_expression": job.cron_expression,
                "launch_mission": job.launch_mission,
            }
        )
        dto = CronJobDTO(
            job_id=job.name,
            name=job.name,
            schedule_expression=existing.schedule_expression if existing else job.cron_expression,
            prompt=job.instruction,
            target_delivery=existing.target_delivery if existing else (job.target_delivery or "telegram"),
            target_destination=job.target_delivery,
            next_run_at=existing.next_run_at if existing else job.created_at,
            last_run_at=job.last_run_at,
            is_active=job.enabled,
            metadata_json=json.dumps(meta),
        )
        store.upsert_job(dto, db_path=self.db_path)
        return job

    def list_jobs(self) -> List[CronJobRecord]:
        dtos = self._store().list_jobs(db_path=self.db_path)
        records = [self._dto_to_record(d) for d in dtos]
        records.sort(key=lambda x: x.name)
        return records

    def remove_job(self, name: str) -> bool:
        return self._store().delete_job(name, db_path=self.db_path)

    def clear(self) -> int:
        store = self._store()
        dtos = store.list_jobs(db_path=self.db_path)
        count = 0
        for d in dtos:
            if store.delete_job(d.job_id, db_path=self.db_path):
                count += 1
        return count


_cron_registry: Optional[CronRegistry] = None


def _get_cron_registry() -> CronRegistry:
    global _cron_registry
    if _cron_registry is None:
        _cron_registry = CronRegistry(file_path=None)
    return _cron_registry


MAX_CRON_JOBS = 20


def _validate_cron_schedule_and_instruction(cron_expr: str, instruction: str) -> Optional[str]:
    """Fail-closed validation of cron cadence (min 5m) and instruction safety (TerminalGuard + PromptInjection)."""
    from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
    from monika.core.security.terminal_guard import is_hardline_blocked_command

    parts = [p for p in str(cron_expr or "").strip().split() if p]
    if len(parts) != 5:
        return "Invalid cron_expression: must have exactly 5 fields (minute hour day month weekday)."
    minute_field = parts[0]
    if minute_field == "*":
        return "Cron interval too frequent ('* * * * *'): minimum cadence is every 5 minutes (e.g. '*/5 * * * *')."
    if minute_field.startswith("*/"):
        step_str = minute_field[2:]
        if not step_str.isdigit() or int(step_str) < 5:
            return f"Cron interval '{minute_field}' is below the 5-minute safety floor."

    blocked, reason = is_hardline_blocked_command(instruction)
    if blocked:
        return f"Cron instruction blocked by TerminalGuard: {reason}"

    scan_res = PromptInjectionScanner.scan(instruction)
    if not scan_res.is_safe:
        return f"Cron instruction rejected by PromptInjectionScanner (score={scan_res.threat_score:.2f})."
    return None


def _shift_dow_field(dow_f: str, day_shift: int) -> str:
    if day_shift == 0 or dow_f == "*":
        return dow_f
    if dow_f.isdigit():
        return str((int(dow_f) + day_shift) % 7)
    if "-" in dow_f:
        a_s, b_s = dow_f.split("-", 1)
        if a_s.isdigit() and b_s.isdigit():
            return f"{(int(a_s) + day_shift) % 7}-{(int(b_s) + day_shift) % 7}"
    return dow_f


def _convert_cron_to_utc(cron_expr: str, tz_name: str) -> str:
    """Convert 5-field cron hour/minute from tz_name to UTC; raises ZoneInfoNotFoundError/ValueError on bad tz."""
    tz = ZoneInfo(tz_name)
    offset = datetime.now(tz).utcoffset() or timedelta(0)
    offset_mins = int(offset.total_seconds() // 60)
    if offset_mins == 0:
        return cron_expr.strip()
    parts = [p for p in cron_expr.strip().split() if p]
    if len(parts) != 5:
        return cron_expr.strip()
    minute_f, hour_f, dom_f, month_f, dow_f = parts
    offset_h, offset_m = divmod(offset_mins, 60)
    if minute_f.isdigit() and offset_m != 0:
        new_min = int(minute_f) - offset_m
        borrow = 0
        if new_min < 0:
            new_min += 60
            borrow = 1
        minute_f = str(new_min)
        offset_h += borrow
    if hour_f.isdigit():
        h = int(hour_f) - offset_h
        day_shift = -1 if h < 0 else (1 if h >= 24 else 0)
        hour_f = str(h % 24)
        dow_f = _shift_dow_field(dow_f, day_shift)
    elif "," in hour_f and all(p.isdigit() for p in hour_f.split(",")):
        hour_f = ",".join(str((int(p) - offset_h) % 24) for p in hour_f.split(","))
    elif "-" in hour_f:
        a_s, b_s = hour_f.split("-", 1)
        if a_s.isdigit() and b_s.isdigit():
            hour_f = f"{(int(a_s) - offset_h) % 24}-{(int(b_s) - offset_h) % 24}"
    return " ".join([minute_f, hour_f, dom_f, month_f, dow_f])


@unified_tool_registry.register(
    name="manage_cron",
    category="TASK_MANAGEMENT",
    input_model=CronActionInput,
    aliases=["cron_manage", "schedule_cron_job"],
    defer_loading=True,
    input_examples=[
        {
            "action": "add",
            "name": "daily_cot_report",
            "cron_expression": "0 8 * * 1-5",
            "instruction": "Run morning macro brief",
            "timezone": "Asia/Jakarta",
        },
        {"action": "list"},
    ],
)
async def handle_manage_cron(
    params: CronActionInput,
    context: Optional[Any] = None,
) -> Dict[str, Any]:
    """Schedules, lists, or removes dynamic recurring cron tasks."""
    act = params.action.lower().strip()

    if act == "add":
        if not params.name:
            return {"success": False, "error": "Name is required to schedule a cron job."}
        if not params.cron_expression:
            return {"success": False, "error": "cron_expression is required (e.g. '0 9 * * 1-5')."}
        if not params.instruction:
            return {"success": False, "error": "instruction is required."}
        validation_err = _validate_cron_schedule_and_instruction(params.cron_expression, params.instruction)
        if validation_err:
            return {"success": False, "error": validation_err}
        tz_name = (params.timezone or "Asia/Jakarta").strip()
        try:
            utc_cron_expr = _convert_cron_to_utc(params.cron_expression, tz_name)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as tz_err:
            return {"success": False, "error": f"Invalid timezone '{tz_name}': {tz_err}"}
        reg = _get_cron_registry()
        existing_names = {j.name for j in reg.list_jobs()}
        if params.name not in existing_names and len(existing_names) >= MAX_CRON_JOBS:
            return {"success": False, "error": f"Cron job limit reached ({MAX_CRON_JOBS} max scheduled jobs)."}

        effective_delivery = (
            params.target_delivery
            or getattr(context, "origin_channel", None)
            or getattr(context, "channel", None)
            or "telegram"
        )
        job = reg.add_job(
            name=params.name,
            cron_expr=params.cron_expression,
            instruction=params.instruction,
            description=params.description or "",
            timezone=tz_name,
            target_delivery=effective_delivery,
            launch_mission=bool(params.launch_mission),
        )
        try:
            from monika.core.container import invoke_runtime_hook

            get_unified_cron_engine = invoke_runtime_hook("get_unified_cron_engine_fn")

            engine = get_unified_cron_engine()
            engine.register_job(
                job_id=job.name,
                schedule_expression=utc_cron_expr,
                prompt=params.instruction,
                name=params.name,
                target_delivery=effective_delivery,
                target_destination=effective_delivery,
                metadata={
                    "launch_mission": bool(params.launch_mission),
                    "timezone": tz_name,
                    "description": params.description or "",
                    "original_cron_expression": params.cron_expression,
                    "created_at": job.created_at,
                },
            )
        except Exception as e:
            reg.remove_job(job.name)
            logger.error(f"[CronTool] UnifiedCronEngine register_job failed: {e}")
            return {"success": False, "error": f"Failed to register cron schedule: {e}"}

        return {
            "success": True,
            "message": f"Successfully registered recurring job '{job.name}' ({job.cron_expression}).",
            "job": asdict(job),
        }

    elif act == "list":
        jobs = _get_cron_registry().list_jobs()
        return {
            "success": True,
            "total": len(jobs),
            "jobs": [asdict(j) for j in jobs],
        }

    elif act == "remove":
        if not params.name:
            return {"success": False, "error": "Name is required to remove a cron job."}
        ok = _get_cron_registry().remove_job(params.name)
        engine_ok = False
        try:
            from monika.core.container import invoke_runtime_hook

            get_unified_cron_engine = invoke_runtime_hook("get_unified_cron_engine_fn")

            engine = get_unified_cron_engine()
            engine_ok = engine.unregister_job(params.name)
        except Exception as e:
            logger.debug(f"[CronTool] UnifiedCronEngine unregister_job: {e}")
        if not ok and not engine_ok:
            return {"success": False, "error": f"Cron job '{params.name}' not found."}
        return {"success": True, "message": f"Removed cron job '{params.name}'."}

    elif act == "clear":
        cleared = _get_cron_registry().clear()
        try:
            from monika.core.container import invoke_runtime_hook

            get_unified_cron_engine = invoke_runtime_hook("get_unified_cron_engine_fn")

            engine = get_unified_cron_engine()
            for j in engine.list_jobs():
                engine.unregister_job(j.job_id)
        except Exception as e:
            logger.debug(f"[CronTool] UnifiedCronEngine clear: {e}")
        return {"success": True, "message": f"Cleared {cleared} cron schedules."}

    return {"success": False, "error": f"Unknown action '{act}'. Use 'add', 'list', 'remove', or 'clear'."}


from monika.application.analysis.tools.registry import ToolHandler, register_tool


@register_tool(
    "manage_cron",
    aliases=["schedule_cron_job"],
    category="SYSTEM",
    parallel_safe=False,
    defer_loading=True,
    input_examples=[
        {
            "action": "add",
            "name": "daily_cot_report",
            "cron_expression": "0 8 * * 1-5",
            "instruction": "Run morning macro brief",
            "timezone": "Asia/Jakarta",
        },
        {"action": "list"},
    ],
)
class ManageCronHandler(ToolHandler):
    name = "manage_cron"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        input_obj = CronActionInput(**args) if isinstance(args, dict) else args
        return await handle_manage_cron(input_obj, context=executor)
