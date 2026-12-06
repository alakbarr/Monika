"""Multi-wave autonomous mission runner with bounded hydration, E-Stop, budget governor, and steering."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time

from monika.domain.ports.mission_store_port import (
    ExperimentTrialRecord,
    MissionApprovalRecord,
    MissionArchetype,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionStorePort,
    MissionWaveRecord,
)

MAX_HYDRATED_CONTEXT_CHARS = 4000


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class WaveExecutionOutcome:
    """Result returned by a single bounded wave execution."""

    summary: str
    best_score: float = 0.0
    trials_added: int = 0
    paid_cost_usd: float = 0.0
    free_tier_tokens: int = 0
    completed: bool = False
    winning_profile_id: str | None = None
    deliverable_paths: list[str] = field(default_factory=list)
    approval_record: MissionApprovalRecord | None = None
    transient_rate_limited: bool = False
    failed: bool = False


class MissionCapabilityPack:
    """Focused tool allowlist per mission archetype to prevent context bloat."""

    _PACKS: dict[MissionArchetype, tuple[str, ...]] = {
        MissionArchetype.STRATEGY_DISCOVERY: (
            "backtest_runner",
            "statistical_validator",
            "profile_registry",
            "mission_experiment_log",
        ),
        MissionArchetype.MT5_PERFORMANCE_AUDIT: (
            "mt5_trade_history",
            "weekly_consistency",
            "mission_experiment_log",
        ),
        MissionArchetype.DEEP_RESEARCH_DELIVERABLE: (
            "web_search",
            "document_reader",
            "artifact_writer",
            "deliverable_verifier",
        ),
        MissionArchetype.GENERAL_AUTONOMOUS: (
            "workspace_read",
            "workspace_write",
            "checklist_verifier",
        ),
    }

    @classmethod
    def tools_for(cls, archetype: MissionArchetype) -> tuple[str, ...]:
        """Return the focused tool allowlist for the given mission archetype."""
        return cls._PACKS[archetype]


def _format_pareto_summary(pareto: Sequence[ExperimentTrialRecord]) -> str:
    if not pareto:
        return "Belum ada kandidat Pareto Frontier."
    lines = ["Pareto Frontier (Top Kandidat):"]
    for idx, t in enumerate(pareto[:5], start=1):
        oos_str = f"{t.oos_pf:.2f}" if t.oos_pf is not None else "N/A"
        lines.append(
            f"{idx}. [{t.stage}] {', '.join(t.strategy_ids)} ({','.join(t.symbols)} {t.timeframe}) "
            f"score={t.score:.3f} IS_PF={t.is_pf:.2f} OOS_PF={oos_str} DD={t.max_drawdown_pct:.1f}%"
        )
    return "\n".join(lines)


def build_hydrated_wave_context(
    mission: MissionRecord,
    pareto: Sequence[ExperimentTrialRecord],
    recent_trials: Sequence[ExperimentTrialRecord],
    steering_events: Sequence[MissionSteeringEvent],
) -> str:
    """Build a bounded (< 4000 char) wave prompt context from durable mission state."""
    tools = ", ".join(MissionCapabilityPack.tools_for(mission.archetype))
    parts: list[str] = [
        f"MISSION: {mission.mission_id} | ARCHETYPE: {mission.archetype.value}",
        f"WAVE: {mission.current_wave + 1}/{mission.budget.max_waves} | BEST_SCORE: {mission.best_score:.4f}",
        f"TOOLS: {tools}",
        f"GOAL: {mission.goal}",
        f"CRITERIA: min_oos_pf={mission.criteria.min_oos_profit_factor}, "
        f"max_dd={mission.criteria.max_drawdown_pct}%, min_trades/wk={mission.criteria.min_trades_per_week}",
        _format_pareto_summary(pareto),
    ]
    if recent_trials:
        recent_lines = [
            f"- w{t.wave_number} {t.param_hash[:8]} score={t.score:.3f} pass={t.passed_gate}" for t in recent_trials[:5]
        ]
        parts.append("RECENT TRIALS:\n" + "\n".join(recent_lines))
    if steering_events:
        steer_lines = [f"- ({ev.actor}) {ev.instruction}" for ev in steering_events]
        parts.append("OPERATOR STEERING:\n" + "\n".join(steer_lines))

    rendered = "\n".join(parts)
    if len(rendered) > MAX_HYDRATED_CONTEXT_CHARS:
        return rendered[: MAX_HYDRATED_CONTEXT_CHARS - 3] + "..."
    return rendered


WaveExecutorFn = Callable[[MissionRecord, str, asyncio.Queue[str]], Awaitable[WaveExecutionOutcome]]
EstopCheckFn = Callable[[], bool]
NotifyFn = Callable[[MissionRecord, str, str, Sequence[str]], Awaitable[None]]


class MissionRunner:
    """Async multi-wave mission runner with budget governor, E-Stop, and steering."""

    def __init__(
        self,
        *,
        store: MissionStorePort,
        wave_executor: WaveExecutorFn,
        is_estop_fn: EstopCheckFn,
        notify_fn: NotifyFn | None = None,
        max_429_retries: int = 3,
        base_retry_delay_seconds: float = 0.5,
    ) -> None:
        self._store = store
        self._wave_executor = wave_executor
        self._is_estop_fn = is_estop_fn
        self._notify_fn = notify_fn
        self._max_429_retries = max(0, max_429_retries)
        self._base_retry_delay_seconds = max(0.0, base_retry_delay_seconds)
        self._steering_queues: dict[str, asyncio.Queue[str]] = {}

    async def _notify(
        self,
        mission: MissionRecord,
        event_type: str,
        message: str,
        attachments: Sequence[str] = (),
    ) -> None:
        if self._notify_fn is not None:
            await self._notify_fn(mission, event_type, message, attachments)

    async def push_steering(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        """Persist a steering directive and enqueue it for an active wave if running."""
        event_id = await self._store.add_steering_event(mission_id, instruction, actor=actor)
        queue = self._steering_queues.get(mission_id)
        if queue is not None:
            await queue.put(instruction)
        return event_id

    async def _halt_by_estop(self, mission: MissionRecord) -> MissionRecord:
        updated = await self._store.update_mission_state(
            mission.mission_id,
            status=MissionStatus.HALTED_BY_ESTOP,
            summary_text="Misi dihentikan oleh Global Trading E-Stop.",
        )
        final_rec = updated if updated is not None else mission
        await self._notify(final_rec, "halted", "Misi dihentikan oleh Global Trading E-Stop.")
        return final_rec

    async def _execute_wave_with_retry(
        self,
        mission: MissionRecord,
        prompt_ctx: str,
        queue: asyncio.Queue[str],
    ) -> WaveExecutionOutcome:
        outcome = await self._wave_executor(mission, prompt_ctx, queue)
        attempt = 0
        while outcome.transient_rate_limited and attempt < self._max_429_retries:
            delay = self._base_retry_delay_seconds * (2**attempt)
            if delay > 0.0:
                await asyncio.sleep(delay)
            attempt += 1
            outcome = await self._wave_executor(mission, prompt_ctx, queue)
        return outcome

    def _budget_exhausted_reason(self, mission: MissionRecord, elapsed_hours: float) -> str | None:
        b = mission.budget
        if mission.current_wave >= b.max_waves:
            return f"Batas gelombang tercapai ({mission.current_wave}/{b.max_waves})."
        if elapsed_hours >= b.max_wall_clock_hours:
            return f"Batas waktu tercapai ({elapsed_hours:.2f}/{b.max_wall_clock_hours:.2f} jam)."
        if mission.paid_cost_usd >= b.max_paid_cost_usd:
            return f"Batas biaya berbayar tercapai (${mission.paid_cost_usd:.2f}/${b.max_paid_cost_usd:.2f})."
        if mission.no_improvement_waves >= b.max_no_improvement_waves:
            return (
                f"Plateau terdeteksi ({mission.no_improvement_waves}/"
                f"{b.max_no_improvement_waves} gelombang tanpa peningkatan)."
            )
        return None

    async def run_mission(self, mission_id: str) -> MissionRecord:
        """Execute bounded mission waves until completion, approval, decision gate, or halt."""
        mission = await self._store.get_mission(mission_id)
        if mission is None:
            raise KeyError(f"Unknown mission {mission_id!r}")
        if mission.status in {
            MissionStatus.COMPLETED,
            MissionStatus.CANCELLED,
            MissionStatus.FAILED,
            MissionStatus.HALTED_BY_ESTOP,
        }:
            return mission

        started = await self._store.update_mission_state(mission_id, status=MissionStatus.RUNNING)
        mission = started if started is not None else mission
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._steering_queues[mission_id] = queue
        run_t0 = time.monotonic()

        try:
            while True:
                latest = await self._store.get_mission(mission_id)
                if latest is None:
                    return mission
                mission = latest
                if mission.status in {MissionStatus.PAUSED, MissionStatus.CANCELLED}:
                    return mission

                if self._is_estop_fn():
                    return await self._halt_by_estop(mission)

                elapsed_hours = (time.monotonic() - run_t0) / 3600.0
                reason = self._budget_exhausted_reason(mission, elapsed_hours)
                if reason is not None:
                    pareto = await self._store.list_pareto_frontier(mission_id, limit=5)
                    summary = f"{reason}\n{_format_pareto_summary(pareto)}"
                    paused = await self._store.update_mission_state(
                        mission_id,
                        status=MissionStatus.AWAITING_OPERATOR_DECISION,
                        summary_text=summary,
                    )
                    final_rec = paused if paused is not None else mission
                    await self._notify(final_rec, "decision", summary)
                    return final_rec

                next_wave = mission.current_wave + 1
                pareto = await self._store.list_pareto_frontier(mission_id, limit=5)
                recent_trials = await self._store.list_experiments(mission_id, limit=10)
                steering_events = await self._store.pop_pending_steering_events(mission_id)
                prompt_ctx = build_hydrated_wave_context(mission, pareto, recent_trials, steering_events)

                wave_started_at = _iso_now()
                wave_t0 = time.monotonic()
                try:
                    async with asyncio.timeout(mission.budget.wave_timeout_seconds):
                        outcome = await self._execute_wave_with_retry(mission, prompt_ctx, queue)
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    elapsed_s = time.monotonic() - wave_t0
                    await self._store.record_wave(
                        MissionWaveRecord(
                            mission_id=mission_id,
                            wave_number=next_wave,
                            status="TIMED_OUT",
                            summary=f"Gelombang {next_wave} melewati batas waktu.",
                            best_score_after=mission.best_score,
                            elapsed_seconds=elapsed_s,
                            started_at=wave_started_at,
                        )
                    )
                    await self._store.update_mission_state(
                        mission_id,
                        current_wave=next_wave,
                        no_improvement_waves=mission.no_improvement_waves + 1,
                        summary_text=f"Gelombang {next_wave} timed out; lanjut ke gelombang berikutnya.",
                    )
                    continue
                except Exception as exc:
                    outcome = WaveExecutionOutcome(
                        summary=f"Gelombang {next_wave} gagal: {exc}",
                        failed=True,
                    )

                if self._is_estop_fn():
                    return await self._halt_by_estop(mission)

                elapsed_s = time.monotonic() - wave_t0
                improved = (not outcome.failed) and (outcome.best_score > mission.best_score)
                new_best = max(mission.best_score, outcome.best_score) if not outcome.failed else mission.best_score
                new_no_imp = 0 if improved else mission.no_improvement_waves + 1

                await self._store.record_wave(
                    MissionWaveRecord(
                        mission_id=mission_id,
                        wave_number=next_wave,
                        status="FAILED" if outcome.failed else "COMPLETED",
                        summary=outcome.summary,
                        best_score_after=new_best,
                        trials_added=outcome.trials_added,
                        paid_cost_usd=outcome.paid_cost_usd,
                        free_tier_tokens=outcome.free_tier_tokens,
                        elapsed_seconds=elapsed_s,
                        started_at=wave_started_at,
                    )
                )

                if outcome.failed:
                    target_status = MissionStatus.FAILED
                elif outcome.completed and outcome.approval_record is not None:
                    await self._store.create_approval(outcome.approval_record)
                    target_status = MissionStatus.AWAITING_APPROVAL
                elif outcome.completed:
                    target_status = MissionStatus.COMPLETED
                else:
                    target_status = MissionStatus.RUNNING

                updated = await self._store.update_mission_state(
                    mission_id,
                    status=target_status,
                    current_wave=next_wave,
                    no_improvement_waves=new_no_imp,
                    best_score=new_best,
                    paid_cost_usd_delta=outcome.paid_cost_usd,
                    free_tier_tokens_delta=outcome.free_tier_tokens,
                    winning_profile_id=outcome.winning_profile_id,
                    deliverable_paths=outcome.deliverable_paths or None,
                    summary_text=outcome.summary,
                )
                mission = updated if updated is not None else mission

                if target_status == MissionStatus.FAILED:
                    await self._notify(mission, "failed", outcome.summary, outcome.deliverable_paths)
                    return mission
                if target_status == MissionStatus.AWAITING_APPROVAL:
                    await self._notify(mission, "approval", outcome.summary, outcome.deliverable_paths)
                    return mission
                if target_status == MissionStatus.COMPLETED:
                    await self._notify(mission, "completed", outcome.summary, outcome.deliverable_paths)
                    return mission
                await self._notify(mission, "progress", outcome.summary)
        finally:
            self._steering_queues.pop(mission_id, None)
