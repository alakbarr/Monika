"""Automated DAG Swarm Dispatcher built over SharedTaskBoard (Kahn DAG + write-scope mutex + lease TTL)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
import logging
from pathlib import Path
import time
from typing import Any, Optional

from monika.application.agent.harness.harness_state import SteeringMessage, push_steering_message
from monika.application.agent.harness.shared_task_board import (
    BoardError,
    SharedTaskBoard,
    TaskRecord,
)
from monika.application.agent.team.team_messaging import TeamMessageType, TeamMessagingRouter, get_team_messaging_router

logger = logging.getLogger("TradingAgent.Harness.DagSwarm")

NodeExecutorFn = Callable[[TaskRecord, str], Awaitable[tuple[bool, str]]]


@dataclass(frozen=True)
class DagNodeSpec:
    """Typed task node definition queued onto SharedTaskBoard by DagSwarmDriver."""

    task_id: str
    title: str
    description: str
    role: str = "coding_agent"
    dependencies: tuple[str, ...] = field(default_factory=tuple)
    write_scope_paths: tuple[str, ...] = field(default_factory=tuple)
    timeout_seconds: float = 180.0
    model_tier: str = "auto"


@dataclass(frozen=True)
class DagTaskResult:
    """Execution outcome recorded for a single DAG node."""

    task_id: str
    status: str
    summary: str
    worker_id: str = ""


@dataclass(frozen=True)
class DagSwarmOutcome:
    """Consolidated DAG swarm run verdict."""

    completed: bool
    succeeded_ids: tuple[str, ...] = field(default_factory=tuple)
    failed_ids: tuple[str, ...] = field(default_factory=tuple)
    blocked_ids: tuple[str, ...] = field(default_factory=tuple)
    results: dict[str, DagTaskResult] = field(default_factory=dict)


class DagSwarmDriver:
    """Coordinate parallel DAG subagents respecting Kahn dependencies, write-scope locks, and lease TTLs."""

    def __init__(
        self,
        *,
        board: SharedTaskBoard | None = None,
        router: TeamMessagingRouter | None = None,
        executor_fn: NodeExecutorFn | None = None,
        max_concurrency: int = 4,
        lease_ttl_seconds: float = 180.0,
        steering_queue: Any = None,
        workspace_root: Path | None = None,
    ) -> None:
        self._board = board or SharedTaskBoard()
        self._router = router or get_team_messaging_router()
        self._executor_fn = executor_fn
        self._max_concurrency = max(1, min(16, int(max_concurrency)))
        self._lease_ttl_seconds = max(5.0, float(lease_ttl_seconds))
        self._steering_queue = steering_queue
        self._workspace_root = Path(workspace_root).resolve() if workspace_root is not None else None
        self._node_specs: dict[str, DagNodeSpec] = {}

    def enqueue_nodes(self, nodes: Sequence[DagNodeSpec]) -> list[TaskRecord]:
        """Register DAG nodes on SharedTaskBoard, enforcing cycle-free invariants via Kahn check."""
        created: list[TaskRecord] = []
        for spec in nodes:
            rec = self._board.create_task(
                task_id=spec.task_id,
                title=spec.title,
                description=spec.description,
                dependencies=list(spec.dependencies),
                write_scope_paths=list(spec.write_scope_paths),
            )
            self._node_specs[spec.task_id] = spec
            created.append(rec)
        return created

    async def _default_execute_node(self, task: TaskRecord, worker_agent_id: str) -> tuple[bool, str]:
        """Execute one claimed DAG task using an isolated SubagentWorktree and SubagentWorker."""
        from monika.application.analysis.subagent.spawner_models import SubagentSpec
        from monika.application.analysis.subagent.spawner_worker import SubagentWorker
        from monika.core.primitives.worktree import SubagentWorktree

        spec_cfg = self._node_specs.get(task.task_id)
        role = spec_cfg.role if spec_cfg is not None else "coding_agent"
        timeout_s = spec_cfg.timeout_seconds if spec_cfg is not None else 180.0
        model_tier = spec_cfg.model_tier if spec_cfg is not None else "auto"

        wt_mgr: Optional[SubagentWorktree] = None
        wt_dir: Optional[Path] = None
        if self._workspace_root is not None:
            wt_mgr = SubagentWorktree(subagent_id=worker_agent_id, base_dir=self._workspace_root, use_git=True)
            wt_dir = await wt_mgr.asetup()

        try:
            meta: dict[str, Any] = {"is_subagent": True, "autonomy_mode": "autonomous_workspace"}
            if wt_dir is not None:
                meta["workspace_cwd"] = str(wt_dir)
            worker = SubagentWorker(
                SubagentSpec(
                    worker_id=worker_agent_id,
                    role=role,
                    system_prompt=f"You are DAG worker '{worker_agent_id}' operating in role '{role}'.",
                    query=f"{task.title}\n\n{task.description}",
                    task_role=role,
                    timeout_seconds=timeout_s,
                    metadata=meta,
                    allow_broker_write=False,
                    model_tier=model_tier,
                )
            )
            res = await worker.run()
            if wt_mgr is not None and res.success and (await wt_mgr.aget_diff()).strip():
                await wt_mgr.aland_changes(apply=True)
            return res.success, (res.content if res.success else (res.error or res.content or "worker failed"))
        finally:
            if wt_mgr is not None:
                await wt_mgr.acleanup()

    async def _run_node(self, task: TaskRecord, worker_agent_id: str, lead_id: str) -> DagTaskResult:
        try:
            await self._router.register_agent(worker_agent_id)
            if self._executor_fn is not None:
                ok, summary = await self._executor_fn(task, worker_agent_id)
            else:
                ok, summary = await self._default_execute_node(task, worker_agent_id)
            final_status = "completed" if ok else "failed"
            await self._board.aupdate_task_status(
                task_id=task.task_id,
                agent_id=worker_agent_id,
                new_status=final_status,
                expected_revision=task.revision,
                result_summary=summary[:1000],
            )
            await self._router.send_message(
                sender_agent_id=worker_agent_id,
                recipient_agent_id=lead_id,
                content=f"[DAG:{task.task_id}] {final_status}: {summary[:300]}",
                message_type=TeamMessageType.DIRECT,
            )
            return DagTaskResult(task_id=task.task_id, status=final_status, summary=summary, worker_id=worker_agent_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            try:
                latest = await self._board.aget_task(task.task_id)
                rev = latest.revision if latest is not None else task.revision
                await self._board.aupdate_task_status(
                    task_id=task.task_id,
                    agent_id=worker_agent_id,
                    new_status="failed",
                    expected_revision=rev,
                    result_summary=err[:1000],
                )
            except BoardError as b_err:
                logger.debug("DAG failure status update skipped for %s: %s", task.task_id, b_err)
            return DagTaskResult(task_id=task.task_id, status="failed", summary=err, worker_id=worker_agent_id)
        finally:
            await self._router.unregister_agent(worker_agent_id)

    async def _cascade_blocked_nodes(self, tasks: Sequence[TaskRecord], results: dict[str, DagTaskResult]) -> bool:
        """Mark any todo task whose prerequisite is failed or blocked as blocked."""
        by_id = {t.task_id: t for t in tasks}
        changed = False
        for task in tasks:
            if task.status != "todo":
                continue
            bad_dep = next(
                (d for d in task.dependencies if d not in by_id or by_id[d].status in ("failed", "blocked")),
                None,
            )
            if bad_dep is not None:
                reason = f"Blocked by failed/missing prerequisite '{bad_dep}'"
                await self._board.aupdate_task_status(
                    task_id=task.task_id,
                    agent_id="dag_driver",
                    new_status="blocked",
                    expected_revision=task.revision,
                    result_summary=reason,
                )
                results[task.task_id] = DagTaskResult(task_id=task.task_id, status="blocked", summary=reason)
                changed = True
        return changed

    async def run(self, nodes: Sequence[DagNodeSpec] = (), *, parent_session_id: str = "lead") -> DagSwarmOutcome:
        """Execute enqueued DAG nodes respecting dependencies, write-scope locks, and bounded concurrency."""
        if nodes:
            self.enqueue_nodes(nodes)

        lead_id = parent_session_id or "lead"
        await self._router.register_agent(lead_id)
        if self._steering_queue is not None:
            self._router.attach_steering_queue(lead_id, self._steering_queue)

        results: dict[str, DagTaskResult] = {}
        in_flight: dict[asyncio.Task[DagTaskResult], str] = {}
        dispatch_seq = 0

        try:
            while True:
                tasks = await self._board.alist_tasks()
                if await self._cascade_blocked_nodes(tasks, results):
                    tasks = await self._board.alist_tasks()

                by_id = {t.task_id: t for t in tasks}
                now_ts = time.time()
                runnable = [
                    t
                    for t in tasks
                    if (
                        t.status == "todo"
                        or (
                            t.status == "in_progress" and t.lease_expires_at is not None and t.lease_expires_at < now_ts
                        )
                    )
                    and t.task_id not in in_flight.values()
                    and all(d in by_id and by_id[d].status == "completed" for d in t.dependencies)
                ]

                for task in runnable:
                    if len(in_flight) >= self._max_concurrency:
                        break
                    dispatch_seq += 1
                    safe_tid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in task.task_id)[:24]
                    worker_agent_id = f"dag_{safe_tid}_{dispatch_seq}"
                    try:
                        claimed = await self._board.aclaim_task(
                            task_id=task.task_id,
                            agent_id=worker_agent_id,
                            expected_revision=task.revision,
                            lease_ttl_seconds=self._lease_ttl_seconds,
                        )
                    except BoardError as claim_err:
                        logger.debug("DAG node '%s' skipped on tick: %s", task.task_id, claim_err)
                        continue
                    fut = asyncio.create_task(
                        self._run_node(claimed, worker_agent_id, lead_id),
                        name=f"dag-node-{claimed.task_id}",
                    )
                    in_flight[fut] = claimed.task_id

                if not in_flight:
                    break

                done, _ = await asyncio.wait(in_flight.keys(), return_when=asyncio.FIRST_COMPLETED)
                for finished in done:
                    tid = in_flight.pop(finished)
                    res = finished.result()
                    results[tid] = res

            final_tasks = await self._board.alist_tasks()
            succeeded = tuple(t.task_id for t in final_tasks if t.status == "completed")
            failed = tuple(t.task_id for t in final_tasks if t.status == "failed")
            blocked = tuple(t.task_id for t in final_tasks if t.status == "blocked")
            all_ok = len(final_tasks) == len(succeeded) and not failed and not blocked
            if self._steering_queue is not None:
                push_steering_message(
                    self._steering_queue,
                    SteeringMessage(
                        content=f"[DAG SWARM COMPLETE] succeeded={len(succeeded)}, failed={len(failed)}, blocked={len(blocked)}",
                        sender=lead_id,
                        mode="immediate",
                        source_channel="team",
                    ),
                )
            return DagSwarmOutcome(
                completed=all_ok,
                succeeded_ids=succeeded,
                failed_ids=failed,
                blocked_ids=blocked,
                results=results,
            )
        except asyncio.CancelledError:
            for active in list(in_flight):
                active.cancel()
            if in_flight:
                await asyncio.gather(*in_flight.keys(), return_exceptions=True)
            raise
        finally:
            await self._router.unregister_agent(lead_id)


__all__ = ["DagNodeSpec", "DagSwarmDriver", "DagSwarmOutcome", "DagTaskResult", "NodeExecutorFn"]
