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
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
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
_EXPORTED_SEAMS = (hashlib, sys)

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
        task_role: str = "chat_medium",
        capability_scope: str = "read_only",
    ) -> UnifiedCronJob:
        """Registers a new background job with safety checks and at-most-once semantics."""
        if caller_is_subagent:
            raise PermissionError("Subagents are not permitted to register cron jobs.")
        try:
            from monika.application.analysis.subagent.isolated_harness import _subagent_depth

            if _subagent_depth.get() > 0:
                raise PermissionError("Subagents are not permitted to register cron jobs.")
        except ImportError as exc:
            logger.debug("Subagent depth guard skipped on ImportError: %s", exc)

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
        raw_role = str(task_role or "chat_medium").strip() or "chat_medium"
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
            f"{datetime.datetime.fromtimestamp(next_run, tz=datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}"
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
                except RuntimeError as exc:
                    logger.debug("UnifiedCronEngine started without running event loop: %s", exc)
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
            except Exception as exc:
                logger.debug("UnifiedCronEngine SQLite WAL checkpoint skipped: %s", exc)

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
        self._outbox.evaluate_due_jobs(async_dispatch=async_dispatch)

    def _run_monitor_script(self, job: UnifiedCronJob) -> Tuple[bool, Optional[str]]:
        """Run optional monitor_script; returns (should_skip_execution, reason_msg)."""
        return self._outbox.run_monitor_script(job)

    def _run_subprocess_command(
        self, job_id: str, command: str, workdir: Optional[str], *, timeout: float
    ) -> Tuple[str, str, int]:
        return self._outbox.run_subprocess_command(job_id, command, workdir, timeout=timeout)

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
            elif (
                not job.no_agent
                and job.prompt
                and isinstance(job.metadata, dict)
                and bool(job.metadata.get("launch_mission"))
            ):
                try:
                    from monika.application.agent.missions.mission_service import get_autonomous_mission_service

                    mission_svc = get_autonomous_mission_service()
                    record, created = run_coro_sync(
                        mission_svc.start_mission(
                            goal=job.prompt,
                            origin_channel=job.target_delivery or "telegram",
                            origin_chat_id=job.target_destination or "default",
                        ),
                        self._loop,
                        timeout=job.timeout_seconds,
                    )
                    execution_output = f"Mission {'started' if created else 'already active'}: {record.mission_id}"
                except Exception as m_exc:
                    logger.error(f"[UnifiedCronEngine] Mission launch failed for '{job.job_id}': {m_exc}")
                    exit_code = 1
                    execution_output = str(m_exc)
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
                    raw_role = str(job.task_role or job_meta.get("task_role") or "chat_medium").strip() or "chat_medium"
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
                        has_market_signal = bool(
                            ChatToolRouter.SYMBOL_PATTERNS.search(job.prompt)
                            or ChatToolRouter.MACRO_PATTERNS.search(job.prompt)
                            or ChatToolRouter.PORTFOLIO_PATTERNS.search(job.prompt)
                        )
                        domain_profile = "trading" if has_market_signal else "general"

                    settings = load_settings()
                    try:
                        client = model_gw.resolve_client_for_role(role, settings)
                    except Exception:
                        client = model_gw.resolve_client_for_role("chat_fast", settings)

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

                    cron_messages = compiled.apply_to_messages([], task_text=job.prompt)

                    async def _run_agent() -> str:
                        from monika.application.agent.harness._grounding_provenance import (
                            audit_grounding_and_coverage,
                        )

                        cron_router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
                        routed = list(
                            await cron_router.route_tools_for_query_async(
                                job.prompt,
                                domain=domain_profile,
                                model_name=model_str if isinstance(model_str, str) else None,
                                provider_name=prov_str if isinstance(prov_str, str) else None,
                            )
                        )[:16]
                        safe_tools = [
                            t_def
                            for t_def in routed
                            if is_autonomous_cron_safe_tool(
                                str(t_def.get("name") or (t_def.get("function") or {}).get("name") or "")
                            )
                        ]

                        async with research_store.open_tx() as db_session:
                            db_tx: Any = db_session
                            tool_exec = ToolExecutor(
                                db_tx,
                                settings=settings,
                                model_name=model_str or None,
                                user_id="cron",
                                session_id=f"cron:{job.job_id}",
                            )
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
                            from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader

                            prepared_cron_tools = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
                                list(safe_tools),
                                client,
                                settings,
                            )
                            loop_res = await harness.run_loop(
                                session=db_tx,
                                system_prompt=compiled.system_prompt,
                                messages=cron_messages,
                                tools=prepared_cron_tools,
                                stage_name=f"cron_{domain_profile}",
                            )
                        is_ok = (
                            bool(loop_res.get("success", False))
                            if isinstance(loop_res, dict)
                            else bool(getattr(loop_res, "success", False))
                        )
                        err_val = (
                            loop_res.get("error") if isinstance(loop_res, dict) else getattr(loop_res, "error", None)
                        )
                        final_text = str(
                            (
                                loop_res.get("final_text")
                                if isinstance(loop_res, dict)
                                else getattr(loop_res, "final_text", "")
                            )
                            or ""
                        )
                        if not is_ok:
                            raise RuntimeError(str(err_val or "cron agent execution failed"))

                        tool_evidence = (
                            loop_res.get("tool_evidence")
                            if isinstance(loop_res, dict)
                            else getattr(loop_res, "tool_evidence", None)
                        )
                        tool_calls = (
                            int(loop_res.get("tool_calls_made", 0) or 0)
                            if isinstance(loop_res, dict)
                            else int(getattr(loop_res, "tool_calls_made", 0) or 0)
                        )
                        audit = audit_grounding_and_coverage(
                            user_query=job.prompt,
                            reply_text=final_text,
                            tool_evidence=list(tool_evidence) if isinstance(tool_evidence, list) else [],
                            tool_calls_made=tool_calls,
                        )
                        if not audit.passed:
                            logger.warning(
                                f"[UnifiedCronEngine] Grounding audit blocked delivery for '{job.job_id}': {audit.reason}"
                            )
                            return (
                                f"[SKIPPED - UNVERIFIED DATA] Cron job '{job.name or job.job_id}' aborted delivery "
                                f"because market figures could not be verified from live runtime tools ({audit.reason})."
                            )
                        return final_text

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
        self._outbox.deliver_job_output(job, execution_output)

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
        self._outbox.release_pending_slot(job_id, exit_code=exit_code, output=output)

    def check_hung_jobs(self, max_runtime_sec: float = 600.0) -> List[str]:
        return self._outbox.check_hung_jobs(max_runtime_sec=max_runtime_sec)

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
