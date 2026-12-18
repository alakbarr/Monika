"""Autonomous mission lifecycle service, deduplication, concurrency cap, and recovery."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
import uuid

from monika.application.agent.missions.mission_evaluator import MissionEvaluator
from monika.application.agent.missions.mission_runner import (
    CompletedHookFn,
    EstopCheckFn,
    MissionRunner,
    NotifyFn,
    SnapshotCaptureFn,
    SnapshotDiffFn,
    SnapshotRollbackFn,
    WaveExecutorFn,
)
from monika.application.agent.missions.mission_skill_crystallizer import crystallize_completed_mission
from monika.application.agent.missions.omnichannel_notifier import dispatch_mission_notification
from monika.core.container import resolve_port
from monika.core.container import clear_container_singleton, resolve_container_singleton
from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot
from monika.core.security.estop import is_estop_active
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionStorePort,
    compute_goal_hash,
)

_MISSION_SERVICE_KEY = "autonomous_mission_service"


def _resolve_workspace_snapshot(mission: MissionRecord) -> WorkspaceSnapshot | None:
    root_raw = str(mission.criteria.workspace_root or "").strip()
    if not root_raw:
        return None
    root_path = Path(root_raw)
    if not root_path.is_dir():
        return None
    return WorkspaceSnapshot(root_path)


async def _default_snapshot_capture(mission: MissionRecord) -> str | None:
    snap = _resolve_workspace_snapshot(mission)
    if snap is None:
        return None
    return await snap.capture_snapshot_async(label=f"{mission.mission_id}-w{mission.current_wave + 1}")


async def _default_snapshot_diff(mission: MissionRecord, snapshot_id: str) -> str:
    snap = _resolve_workspace_snapshot(mission)
    if snap is None:
        return ""
    return await snap.diff_since_async(snapshot_id)


async def _default_snapshot_rollback(mission: MissionRecord, snapshot_id: str) -> None:
    snap = _resolve_workspace_snapshot(mission)
    if snap is not None:
        await snap.revert_to_async(snapshot_id)


class AutonomousMissionService:
    """Orchestrates durable autonomous missions with dedup, concurrency limits, and recovery."""

    def __init__(
        self,
        *,
        store: MissionStorePort | None = None,
        runner: MissionRunner | None = None,
        wave_executor: WaveExecutorFn | None = None,
        is_estop_fn: EstopCheckFn | None = None,
        notify_fn: NotifyFn | None = None,
        evaluator: MissionEvaluator | None = None,
        snapshot_capture_fn: SnapshotCaptureFn | None = None,
        snapshot_diff_fn: SnapshotDiffFn | None = None,
        snapshot_rollback_fn: SnapshotRollbackFn | None = None,
        on_completed_fn: CompletedHookFn | None = None,
        max_concurrent_missions: int = 2,
    ) -> None:
        self._store = resolve_port("mission_store_port", MissionStorePort, explicit=store)
        self._max_concurrent_missions = max(1, max_concurrent_missions)
        if runner is not None:
            self._runner = runner
        else:
            if wave_executor is None:
                from monika.application.agent.missions.llm_wave_executor import LlmMissionWaveExecutor

                wave_executor = LlmMissionWaveExecutor()
            eff_eval = evaluator if evaluator is not None else MissionEvaluator(default_auto_policy=True)
            self._runner = MissionRunner(
                store=self._store,
                wave_executor=wave_executor,
                is_estop_fn=is_estop_fn or is_estop_active,
                notify_fn=notify_fn if notify_fn is not None else dispatch_mission_notification,
                evaluator=eff_eval,
                snapshot_capture_fn=(
                    snapshot_capture_fn if snapshot_capture_fn is not None else _default_snapshot_capture
                ),
                snapshot_diff_fn=snapshot_diff_fn if snapshot_diff_fn is not None else _default_snapshot_diff,
                snapshot_rollback_fn=(
                    snapshot_rollback_fn if snapshot_rollback_fn is not None else _default_snapshot_rollback
                ),
                on_completed_fn=on_completed_fn if on_completed_fn is not None else crystallize_completed_mission,
            )
        self._running_tasks: dict[str, asyncio.Task[MissionRecord]] = {}

    def _prune_finished_tasks(self) -> None:
        done_ids = [mid for mid, task in self._running_tasks.items() if task.done()]
        for mid in done_ids:
            self._running_tasks.pop(mid, None)

    def _launch_task(self, mission_id: str) -> asyncio.Task[MissionRecord]:
        task = asyncio.create_task(self._runner.run_mission(mission_id), name=f"mission-{mission_id}")
        self._running_tasks[mission_id] = task
        task.add_done_callback(lambda _t, mid=mission_id: self._running_tasks.pop(mid, None))
        return task

    @property
    def active_task_count(self) -> int:
        """Return count of currently active in-process mission tasks."""
        self._prune_finished_tasks()
        return len(self._running_tasks)

    async def start_mission(
        self,
        goal: str,
        *,
        archetype: MissionArchetype = MissionArchetype.STRATEGY_DISCOVERY,
        origin_channel: str = "chat",
        origin_chat_id: str = "default",
        criteria: MissionAcceptanceCriteria | None = None,
        budget: MissionBudgetPolicy | None = None,
        auto_launch: bool = True,
    ) -> tuple[MissionRecord, bool]:
        """Create and optionally launch a mission, deduplicating active goals by goal_hash."""
        goal_hash = compute_goal_hash(goal, archetype)
        existing = await self._store.find_active_by_goal_hash(goal_hash)
        if existing is not None:
            return existing, False

        self._prune_finished_tasks()
        if len(self._running_tasks) >= self._max_concurrent_missions:
            raise RuntimeError(
                f"Batas misi bersamaan tercapai ({len(self._running_tasks)}/{self._max_concurrent_missions})."
            )

        record = MissionRecord(
            mission_id=f"msn_{uuid.uuid4().hex[:12]}",
            goal=goal,
            goal_hash=goal_hash,
            archetype=archetype,
            status=MissionStatus.QUEUED,
            origin_channel=origin_channel,
            origin_chat_id=origin_chat_id,
            criteria=criteria if criteria is not None else MissionAcceptanceCriteria(),
            budget=budget if budget is not None else MissionBudgetPolicy(),
        )
        created = await self._store.create_mission(record)
        if auto_launch:
            self._launch_task(created.mission_id)
        return created, True

    async def get_status(self, mission_id: str) -> MissionRecord | None:
        """Return current durable state for a mission."""
        return await self._store.get_mission(mission_id)

    async def list_missions(
        self,
        *,
        statuses: Sequence[MissionStatus] | None = None,
        limit: int = 25,
    ) -> list[MissionRecord]:
        """List durable missions filtered by optional statuses."""
        return await self._store.list_missions(statuses=statuses, limit=limit)

    async def steer_mission(
        self,
        mission_id: str,
        instruction: str,
        *,
        actor: str = "operator",
    ) -> int:
        """Inject a mid-mission steering directive into the runner and durable store."""
        return await self._runner.push_steering(mission_id, instruction, actor=actor)

    async def pause_mission(self, mission_id: str) -> MissionRecord | None:
        """Transition a mission to PAUSED."""
        return await self._store.update_mission_state(mission_id, status=MissionStatus.PAUSED)

    async def resume_mission(self, mission_id: str, *, auto_launch: bool = True) -> MissionRecord | None:
        """Transition a mission back to QUEUED and optionally launch its runner task."""
        updated = await self._store.update_mission_state(mission_id, status=MissionStatus.QUEUED)
        if updated is None:
            return None
        self._prune_finished_tasks()
        if auto_launch and mission_id not in self._running_tasks:
            self._launch_task(mission_id)
        return updated

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
        auto_resume: bool = True,
    ) -> MissionRecord | None:
        """Extend mission budget ceilings and optionally resume execution."""
        updated = await self._store.extend_mission_budget(
            mission_id,
            extra_waves=extra_waves,
            extra_hours=extra_hours,
            extra_paid_cost_usd=extra_paid_cost_usd,
            extra_holdout_audits=extra_holdout_audits,
        )
        if updated is None:
            return None
        if auto_resume:
            return await self.resume_mission(mission_id, auto_launch=True)
        return updated

    async def cancel_mission(self, mission_id: str) -> MissionRecord | None:
        """Cancel a mission and its active background task if running."""
        task = self._running_tasks.pop(mission_id, None)
        if task is not None and not task.done():
            task.cancel()
        return await self._store.update_mission_state(mission_id, status=MissionStatus.CANCELLED)

    async def recover_interrupted_missions(self, *, auto_launch: bool = True) -> list[MissionRecord]:
        """Recover QUEUED/RUNNING missions after daemon restart, expiring multi-day overdue missions."""
        from datetime import datetime, timezone

        recoverable = await self._store.list_recoverable_missions()
        self._prune_finished_tasks()
        recovered: list[MissionRecord] = []
        now_utc = datetime.now(timezone.utc)
        for mission in recoverable:
            ref_raw = getattr(mission, "updated_at", None) or getattr(mission, "created_at", None)
            if isinstance(ref_raw, str) and ref_raw.strip():
                try:
                    ref_dt = datetime.fromisoformat(ref_raw.replace("Z", "+00:00"))
                    if ref_dt.tzinfo is None:
                        ref_dt = ref_dt.replace(tzinfo=timezone.utc)
                    max_age_sec = max(3600.0, float(mission.budget.max_wall_clock_hours) * 3600.0) * 1.5
                    if (now_utc - ref_dt).total_seconds() > max_age_sec:
                        await self._store.update_mission_state(
                            mission.mission_id,
                            status=MissionStatus.FAILED,
                            last_error="Expired during extended daemon downtime",
                        )
                        continue
                except ValueError, TypeError:
                    ref_dt = None
            if auto_launch and mission.mission_id not in self._running_tasks:
                if len(self._running_tasks) >= self._max_concurrent_missions:
                    break
                self._launch_task(mission.mission_id)
            recovered.append(mission)
        return recovered


def get_autonomous_mission_service() -> AutonomousMissionService:
    """Resolve the container-managed AutonomousMissionService singleton."""
    return resolve_container_singleton(_MISSION_SERVICE_KEY, AutonomousMissionService)


def clear_autonomous_mission_service() -> None:
    """Clear the container-managed AutonomousMissionService singleton for test isolation."""
    clear_container_singleton(_MISSION_SERVICE_KEY)
