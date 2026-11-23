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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from monika.application.scheduler.cron_outbox import CronOutboxManager, run_coro_sync
from monika.application.scheduler.cron_storage import (
    ALLOWED_CRON_CAPABILITY_SCOPES,
    CRON_JOB_COLUMNS,
    CRON_JOB_SELECT_COLS,
    DEFAULT_CRON_DB,
    DELIVERY_LEASE_SECONDS,
    DeliveryStatus,
    ScheduleParseResult,
    UnifiedCronJob,
    compute_next_cron_timestamp,
    get_cron_connection,
    init_cron_db,
    parse_cron_schedule_expression,
    row_to_cron_job,
)
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.Scheduler.UnifiedCronEngine")

_ANTI_SUICIDE_PATTERNS = [
    re.compile(r"\brm\s+-(?:r|f|rf|fr)\s+(?:/|~|\$HOME|trading-agent|\*)", re.IGNORECASE),
    re.compile(r"\bdel\s+/[fs]\s+c:\\", re.IGNORECASE),
    re.compile(r"\bkill\s+-9\b|\bkillall\b|\btaskkill\s+/[fF]\b", re.IGNORECASE),
    re.compile(r"\b(format|mkfs)\s+[a-z]:|\b(shutdown|reboot|poweroff|halt)\b", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\|\:&\s*\};:", re.IGNORECASE),
]


class UnifiedCronEngine(metaclass=ContainerSingletonMeta):
    """Centralized Cron Engine coordinating scheduling, execution, watchdog, and outbox dispatch."""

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
        self._outbox = CronOutboxManager(self)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        return get_cron_connection(self.db_path)

    def _init_db(self) -> None:
        init_cron_db(self.db_path)

    def parse_schedule_expression(
        self,
        expr: str,
        from_timestamp: Optional[float] = None,
        tzid: str = "UTC",
        min_interval_seconds: int = 0,
    ) -> Tuple[float, str]:
        """Parse schedule expression into (next_run_epoch, resolved_description)."""
        return parse_cron_schedule_expression(
            expr,
            from_timestamp=from_timestamp,
            tzid=tzid,
            min_interval_seconds=min_interval_seconds,
        )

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
        """Registers a new background job with safety checks and at-most-once semantics."""
        if caller_is_subagent:
            raise PermissionError("Subagents are not permitted to register cron jobs.")
        try:
            from monika.application.analysis.subagent.isolated_harness import _subagent_depth

            if _subagent_depth.get() > 0:
                raise PermissionError("Subagents are not permitted to register cron jobs.")
        except ImportError:
            logging.getLogger("monika.suppressed").debug("suppressed")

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

        next_run, desc = self.parse_schedule_expression(schedule_expression, tzid=tzid, min_interval_seconds=60)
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
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(f"SELECT {CRON_JOB_SELECT_COLS} FROM cron_jobs WHERE job_id = ?", (job_id,))
                row = cursor.fetchone()
                return self._row_to_job(row) if row else None
            finally:
                conn.close()

    def list_jobs(self, active_only: bool = False) -> List[UnifiedCronJob]:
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
        self._execution_callbacks.append(cb)

    def set_channel_dispatcher(self, dispatcher: Callable[[UnifiedCronJob, str], None]) -> None:
        self._channel_dispatcher = dispatcher

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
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
        self.stop()
        if self.db_path != ":memory:" and os.path.exists(self.db_path):
            try:
                conn = sqlite3.connect(self.db_path, timeout=30.0)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.close()
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    def get_nearest_due_time(self) -> Optional[float]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT MIN(next_run_at) FROM cron_jobs WHERE is_active = 1 AND pending_slot = 0")
                row = cursor.fetchone()
                return float(row[0]) if row and row[0] is not None else None
            finally:
                conn.close()

    def _tick_loop(self) -> None:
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
            timeout = (
                max(0.0, min(self.tick_interval_seconds, nearest - time.time()))
                if nearest is not None
                else self.tick_interval_seconds
            )
            self._wake_event.wait(timeout=timeout)

    def prune_outbox(self, max_age_seconds: float = 7 * 86400.0) -> int:
        return self._outbox.prune_outbox(max_age_seconds=max_age_seconds)

    def _evaluate_due_jobs(self, async_dispatch: bool = False) -> None:
        """Advance due jobs under at-most-once pending_slot lock and dispatch them."""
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
                for row in cursor.fetchall():
                    job = self._row_to_job(row)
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
                        "UPDATE cron_jobs SET next_run_at = ?, last_run_at = ?, pending_slot = 1 WHERE job_id = ?",
                        (next_timestamp, now, job.job_id),
                    )
                    due_jobs.append(job)
                conn.commit()
            finally:
                conn.close()

        for job in due_jobs:
            if async_dispatch:
                if self._dispatch_executor is not None:
                    self._dispatch_executor.submit(self._dispatch_job, job)
                else:
                    threading.Thread(target=self._dispatch_job, args=(job,), daemon=True).start()
            else:
                self._dispatch_job(job)

    def _run_monitor_script(self, job: UnifiedCronJob) -> Tuple[bool, Optional[str]]:
        """Run optional monitor_script; returns (should_skip_execution, reason_msg)."""
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        if not job.monitor_script:
            return False, None
        if not self._allow_shell_execution:
            logger.error(
                f"[UnifiedCronEngine] Refused monitor_script for '{job.job_id}': cron.allow_shell_execution=false"
            )
            self._release_pending_slot(job.job_id, exit_code=-1, output="Blocked: cron.allow_shell_execution is false")
            return True, None
        blocked, reason = is_hardline_blocked_command(job.monitor_script)
        if blocked:
            logger.error(f"[UnifiedCronEngine] TerminalGuard blocked monitor_script '{job.job_id}': {reason}")
            self._release_pending_slot(job.job_id, exit_code=-1, output=f"Blocked by TerminalGuard: {reason}")
            return True, None
        try:
            stdout_val, _, _ = self._run_subprocess_command(job.job_id, job.monitor_script, job.workdir, timeout=30)
            current_hash = hashlib.sha256((stdout_val or "").encode()).hexdigest()
            if job.last_monitor_hash and current_hash == job.last_monitor_hash:
                logger.info(
                    f"[UnifiedCronEngine] Output hash unchanged for job '{job.job_id}'. "
                    "Skipping execution to suppress unnecessary token consumption."
                )
                self._release_pending_slot(job.job_id, exit_code=0, output="Skipped: Monitor hash unchanged.")
                return True, None
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute(
                        "UPDATE cron_jobs SET last_monitor_hash = ? WHERE job_id = ?", (current_hash, job.job_id)
                    )
                    conn.commit()
                finally:
                    conn.close()
        except Exception as exc:
            logger.warning(f"[UnifiedCronEngine] Monitor script check failed for '{job.job_id}': {exc}")
        return False, None

    def _run_subprocess_command(
        self, job_id: str, command: str, workdir: Optional[str], *, timeout: float
    ) -> Tuple[str, str, int]:
        shell = ["powershell.exe", "-NoProfile", "-Command"] if sys.platform == "win32" else ["/bin/bash", "-c"]
        proc = subprocess.Popen(
            shell + [command],
            cwd=workdir or os.getcwd(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with self._lock:
            self._running_procs[job_id] = proc
        try:
            stdout_val, stderr_val = proc.communicate(timeout=timeout)
            return stdout_val, stderr_val, int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        finally:
            with self._lock:
                self._running_procs.pop(job_id, None)

    def _dispatch_job(self, job: UnifiedCronJob) -> None:
        """Evaluates zero-cost monitor output hashing, executes callbacks/UnifiedAgentLoop/shell, and delivers output."""
        from monika.core.security.terminal_guard import is_hardline_blocked_command

        should_skip, _ = self._run_monitor_script(job)
        if should_skip:
            return

        with self._lock:
            self._running_jobs[job.job_id] = time.time()
        logger.info(f"[UnifiedCronEngine] Executing job '{job.job_id}' (Delivery: {job.target_delivery})")

        execution_output = ""
        exit_code = 0
        try:
            if self._execution_callbacks:
                for cb in self._execution_callbacks:
                    try:
                        res: Any = cb(job)
                        if asyncio.iscoroutine(res):
                            res = run_coro_sync(res, self._loop, timeout=job.timeout_seconds)
                        if isinstance(res, str) and res:
                            execution_output = res
                    except Exception as cb_exc:
                        logger.error(f"[UnifiedCronEngine] Callback execution error for '{job.job_id}': {cb_exc}")
                        exit_code = 1
                        execution_output = str(cb_exc)
            elif not job.no_agent and job.prompt:
                try:
                    from monika.application.agent.chat_tool_router import ChatToolRouter
                    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
                    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
                    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
                    from monika.application.analysis.tools.tool_executor import ToolExecutor
                    from monika.application.bootstrap import resolve_port
                    from monika.core.config.settings import load_settings
                    from monika.core.security.tool_classification import is_autonomous_cron_safe_tool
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

                    execution_output = run_coro_sync(_run_agent(), self._loop, timeout=job.timeout_seconds)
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
                        try:
                            stdout_val, stderr_val, exit_code = self._run_subprocess_command(
                                job.job_id, job.prompt, job.workdir, timeout=job.timeout_seconds
                            )
                            execution_output = stdout_val if exit_code == 0 else f"{stdout_val}\n[ERROR]: {stderr_val}"
                        except subprocess.TimeoutExpired:
                            exit_code = -1
                            execution_output = f"[TIMEOUT]: Job exceeded {job.timeout_seconds}s"

            if not execution_output and getattr(job, "last_output", None):
                execution_output = str(job.last_output)

            if execution_output:
                self._deliver_job_output(job, execution_output)
        finally:
            with self._lock:
                self._running_jobs.pop(job.job_id, None)
            self._release_pending_slot(job.job_id, exit_code=exit_code, output=execution_output)

    def _deliver_job_output(self, job: UnifiedCronJob, execution_output: str) -> None:
        if job.target_delivery == "session":
            self.enqueue_session_cron_delivery(
                job_id=job.job_id,
                target_session_id=job.target_destination or "default",
                payload=execution_output,
            )
            return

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
                msg = f"<b>[JADWAL OTOMATIS: {job.name or job.job_id}]</b>\n\n{execution_output}"
                run_coro_sync(notifier.send(msg), self._loop, timeout=30.0)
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

    def enqueue_session_cron_delivery(
        self, job_id: str, target_session_id: str, payload: str, db_path: Optional[Path] = None
    ) -> str:
        return self._outbox.enqueue_session_cron_delivery(
            job_id=job_id, target_session_id=target_session_id, payload=payload, db_path=db_path
        )

    @classmethod
    def drain_cron_deliveries(
        cls, target_session_id: str, steering_queue: Optional[Any] = None, db_path: Optional[Path] = None
    ) -> List[Dict[str, Any]]:
        return CronOutboxManager.drain_cron_deliveries(
            target_session_id=target_session_id, steering_queue=steering_queue, db_path=db_path
        )

    def enqueue_outbox_delivery(self, job_id: str, channel: str, destination: Optional[str], payload: str) -> str:
        return self._outbox.enqueue_outbox_delivery(
            job_id=job_id, channel=channel, destination=destination, payload=payload
        )

    def acquire_outbox_lease(
        self, batch_size: int = 10, lease_seconds: float = DELIVERY_LEASE_SECONDS
    ) -> List[Dict[str, Any]]:
        return self._outbox.acquire_outbox_lease(batch_size=batch_size, lease_seconds=lease_seconds)

    def mark_outbox_sent(self, delivery_id: str) -> None:
        self._outbox.mark_outbox_sent(delivery_id)

    def mark_outbox_failed(self, delivery_id: str, error_message: str) -> None:
        self._outbox.mark_outbox_failed(delivery_id, error_message)

    def _run_outbox_flusher_loop(self) -> None:
        self._outbox.run_flusher_loop()

    def _flush_outbox(self, batch_size: int = 10) -> int:
        return self._outbox.flush_outbox(batch_size=batch_size)

    def _release_pending_slot(self, job_id: str, exit_code: int = 0, output: Optional[str] = None) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    "UPDATE cron_jobs SET pending_slot = 0, last_exit_code = ?, last_output = ? WHERE job_id = ?",
                    (exit_code, output, job_id),
                )
                conn.commit()
            except Exception as exc:
                logger.error(f"[UnifiedCronEngine] Failed releasing pending slot for '{job_id}': {exc}")
            finally:
                conn.close()

    def check_hung_jobs(self, max_runtime_sec: float = 600.0) -> List[str]:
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
        return row_to_cron_job(row)

    @classmethod
    def get_instance(cls, db_path: str = DEFAULT_CRON_DB) -> "UnifiedCronEngine":
        return resolve_container_singleton(cls._singleton_key, lambda: cls(db_path=db_path))

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_unified_cron_engine(db_path: str = DEFAULT_CRON_DB) -> UnifiedCronEngine:
    """Returns global singleton UnifiedCronEngine instance."""
    return UnifiedCronEngine.get_instance(db_path=db_path)


CronJob = UnifiedCronJob
UniversalCronScheduler = UnifiedCronEngine
__all__ = [
    "ALLOWED_CRON_CAPABILITY_SCOPES",
    "CRON_JOB_COLUMNS",
    "CRON_JOB_SELECT_COLS",
    "CronJob",
    "DEFAULT_CRON_DB",
    "DELIVERY_LEASE_SECONDS",
    "DeliveryStatus",
    "ScheduleParseResult",
    "UnifiedCronEngine",
    "UnifiedCronJob",
    "UniversalCronScheduler",
    "compute_next_cron_timestamp",
    "get_unified_cron_engine",
]
