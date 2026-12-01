# ==============================================================================
# File: analysis/tools/domain/cron_tool.py
# ==============================================================================

"""
Dynamic Recurring Cron Job & Background Schedule Tool for Monika.
Allows scheduling automated periodic tasks (e.g. daily COT reports,
hourly orderbook scans, news watchers) via conversational or programmatic calls.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.Cron")

DEFAULT_CRON_FILE = "data/cron_schedules.json"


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


@dataclass
class CronJobRecord:
    name: str
    cron_expression: str
    instruction: str
    description: str
    enabled: bool
    created_at: float
    last_run_at: Optional[float] = None


class CronRegistry:
    """Manages persistent recurring schedules on disk."""

    def __init__(self, file_path: str = DEFAULT_CRON_FILE):
        self.file_path = file_path
        self._jobs: Dict[str, CronJobRecord] = {}
        self._load()

    def _load(self) -> None:
        if os.path.exists(self.file_path):
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        job = CronJobRecord(**item)
                        self._jobs[job.name] = job
            except Exception as e:
                logger.debug(f"[CronRegistry] Could not load schedules: {e}")

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.file_path)), exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump([asdict(j) for j in self._jobs.values()], f, indent=2)
        except Exception as e:
            logger.debug(f"[CronRegistry] Could not save schedules: {e}")

    def add_job(
        self, name: Union[str, CronJobRecord], cron_expr: str = "", instruction: str = "", description: str = ""
    ) -> CronJobRecord:
        if isinstance(name, CronJobRecord):
            job = name
            self._jobs[job.name] = job
            self._save()
            return job
        job = CronJobRecord(
            name=str(name).strip(),
            cron_expression=str(cron_expr).strip(),
            instruction=str(instruction).strip(),
            description=str(description).strip(),
            enabled=True,
            created_at=time.time(),
        )
        self._jobs[job.name] = job
        self._save()
        return job

    def list_jobs(self) -> List[CronJobRecord]:
        return sorted(list(self._jobs.values()), key=lambda x: x.name)

    def remove_job(self, name: str) -> bool:
        if name in self._jobs:
            del self._jobs[name]
            self._save()
            return True
        return False

    def clear(self) -> int:
        count = len(self._jobs)
        self._jobs.clear()
        self._save()
        return count


_cron_registry = CronRegistry()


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


@unified_tool_registry.register(
    name="schedule_cron_job",
    category="TASK_MANAGEMENT",
    input_model=CronActionInput,
)
@unified_tool_registry.register(
    name="manage_cron",
    category="TASK_MANAGEMENT",
    input_model=CronActionInput,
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
        existing_names = {j.name for j in _cron_registry.list_jobs()}
        if params.name not in existing_names and len(existing_names) >= MAX_CRON_JOBS:
            return {"success": False, "error": f"Cron job limit reached ({MAX_CRON_JOBS} max scheduled jobs)."}

        job = _cron_registry.add_job(
            name=params.name,
            cron_expr=params.cron_expression,
            instruction=params.instruction,
            description=params.description or "",
        )
        try:
            from monika.application.scheduler.unified_cron_engine import get_unified_cron_engine

            engine = get_unified_cron_engine()
            engine.register_job(
                job_id=job.name,
                schedule_expression=params.cron_expression,
                prompt=params.instruction,
                name=params.name,
                target_delivery="telegram",
                target_destination="telegram",
            )
        except Exception as e:
            _cron_registry.remove_job(job.name)
            logger.error(f"[CronTool] UnifiedCronEngine register_job failed: {e}")
            return {"success": False, "error": f"Failed to register cron schedule: {e}"}

        return {
            "success": True,
            "message": f"Successfully registered recurring job '{job.name}' ({job.cron_expression}).",
            "job": asdict(job),
        }

    elif act == "list":
        jobs = _cron_registry.list_jobs()
        return {
            "success": True,
            "total": len(jobs),
            "jobs": [asdict(j) for j in jobs],
        }

    elif act == "remove":
        if not params.name:
            return {"success": False, "error": "Name is required to remove a cron job."}
        ok = _cron_registry.remove_job(params.name)
        engine_ok = False
        try:
            from monika.application.scheduler.unified_cron_engine import get_unified_cron_engine

            engine = get_unified_cron_engine()
            engine_ok = engine.unregister_job(params.name)
        except Exception as e:
            logger.debug(f"[CronTool] UnifiedCronEngine unregister_job: {e}")
        if not ok and not engine_ok:
            return {"success": False, "error": f"Cron job '{params.name}' not found."}
        return {"success": True, "message": f"Removed cron job '{params.name}'."}

    elif act == "clear":
        cleared = _cron_registry.clear()
        try:
            from monika.application.scheduler.unified_cron_engine import get_unified_cron_engine

            engine = get_unified_cron_engine()
            for j in engine.list_jobs():
                engine.unregister_job(j.job_id)
        except Exception as e:
            logger.debug(f"[CronTool] UnifiedCronEngine clear: {e}")
        return {"success": True, "message": f"Cleared {cleared} cron schedules."}

    return {"success": False, "error": f"Unknown action '{act}'. Use 'add', 'list', 'remove', or 'clear'."}


from monika.application.analysis.tools.registry import ToolHandler, register_tool


@register_tool("manage_cron", aliases=["schedule_cron_job"], category="SYSTEM", parallel_safe=False)
class ManageCronHandler(ToolHandler):
    name = "manage_cron"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        input_obj = CronActionInput(**args) if isinstance(args, dict) else args
        return await handle_manage_cron(input_obj, context=executor)
