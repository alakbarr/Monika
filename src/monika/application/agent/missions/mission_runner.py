"""Multi-wave autonomous mission runner with bounded hydration, E-Stop, budget governor, and Dual-Gate Evaluator."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any

from monika.application.agent.missions.mission_initializer import (
    compute_workspace_content_digest,
    count_feature_list_status,
    format_head_tail,
    initialize_mission_artifacts,
    read_mission_progress_snapshot,
    update_mission_artifacts,
)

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

if TYPE_CHECKING:
    from monika.application.agent.missions.mission_evaluator import MissionEvaluator

logger = logging.getLogger("Monika.Application.Agent.Missions.MissionRunner")

MAX_HYDRATED_CONTEXT_CHARS = 16000
_TRADING_ARCHETYPES: frozenset[MissionArchetype] = frozenset(
    {MissionArchetype.STRATEGY_DISCOVERY, MissionArchetype.MT5_PERFORMANCE_AUDIT}
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record_mission_mast(mode_name: str, detail: str, *, prevented: bool, **meta: Any) -> None:
    from monika.application.agent.harness._mast_runtime_hooks import record_mast_event

    record_mast_event(mode_name, source="MissionRunner", detail=detail, prevented=prevented, metadata=meta)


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
    transient_network_error: bool = False
    failed: bool = False
    verified_sources_count: int = 0
    completed_checks: dict[str, str] = field(default_factory=dict)
    snapshot_id: str | None = None
    verified_evidence: tuple[dict[str, Any], ...] | None = None
    timed_out: bool = False


class MissionCapabilityPack:
    """Single canonical SSoT tool allowlist per mission archetype validated against UnifiedToolRegistry."""

    _PACKS: dict[MissionArchetype, tuple[str, ...]] = {
        MissionArchetype.STRATEGY_DISCOVERY: (
            "run_strategy_backtest",
            "run_custom_strategy_backtest",
            "list_custom_strategies",
            "list_strategy_profiles",
            "evaluate_custom_indicator",
            "manage_custom_indicator",
            "get_price_history",
            "get_technical_indicators",
            "search_system_docs",
            "inspect_monika_runtime",
            "tool_search",
            "describe_tool",
            "invoke_deferred_tool",
            "skills_list",
            "skill_view",
        ),
        MissionArchetype.MT5_PERFORMANCE_AUDIT: (
            "get_trade_history",
            "get_mt5_deal_history",
            "get_mt5_order_history",
            "audit_mt5_execution_quality",
            "evaluate_prop_firm_readiness",
            "run_behavioral_discipline_audit",
            "get_price_history",
            "get_technical_indicators",
            "inspect_monika_runtime",
            "search_system_docs",
            "tool_search",
            "describe_tool",
            "invoke_deferred_tool",
        ),
        MissionArchetype.DEEP_RESEARCH_DELIVERABLE: (
            "web_search",
            "read_url",
            "search_academic",
            "read_file",
            "write_file",
            "patch",
            "execute_code",
            "delegate_task",
            "todo_write",
            "tool_search",
            "describe_tool",
            "invoke_deferred_tool",
            "session_search",
            "evaluate_custom_indicator",
            "manage_custom_indicator",
            "get_price_history",
            "search_system_docs",
            "inspect_monika_runtime",
            "skills_list",
            "skill_view",
        ),
        MissionArchetype.CODING_ENGINEERING: (
            "read_file",
            "write_file",
            "patch",
            "apply_file_patch",
            "search_files",
            "terminal",
            "execute_code",
            "lsp_query",
            "web_search",
            "read_url",
            "delegate_task",
            "todo_write",
            "tool_search",
            "describe_tool",
            "invoke_deferred_tool",
            "session_search",
            "skills_list",
            "skill_view",
            "skill_manage",
            "search_system_docs",
            "inspect_monika_runtime",
            "clarify_with_user",
            "browser_session_navigate",
            "browser_session_snapshot",
            "propose_plan",
            "create_board_task",
            "memory",
        ),
        MissionArchetype.GENERAL_AUTONOMOUS: (
            "read_file",
            "write_file",
            "patch",
            "apply_file_patch",
            "search_files",
            "terminal",
            "execute_code",
            "lsp_query",
            "web_search",
            "read_url",
            "delegate_task",
            "todo_write",
            "tool_search",
            "describe_tool",
            "invoke_deferred_tool",
            "session_search",
            "skills_list",
            "skill_view",
            "skill_manage",
            "search_system_docs",
            "inspect_monika_runtime",
            "clarify_with_user",
            "browser_session_navigate",
            "browser_session_snapshot",
            "propose_plan",
            "create_board_task",
            "memory",
        ),
    }

    @classmethod
    def tools_for(cls, archetype: MissionArchetype) -> tuple[str, ...]:
        """Return the focused canonical tool allowlist for the given mission archetype."""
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


def _format_contract_status(mission: MissionRecord, latest_eval: dict[str, Any] | None) -> list[str]:
    if not mission.criteria.contract_items:
        return []
    passed_set = {str(x) for x in ((latest_eval or {}).get("passed_items") or [])}
    failed_set = {str(x) for x in ((latest_eval or {}).get("failed_items") or [])}
    lines = ["CONTRACT ITEMS:"]
    for item in mission.criteria.contract_items:
        cid = str(item.get("id") or "?")
        desc = str(item.get("description") or cid)
        if cid in passed_set or desc in passed_set:
            st = "PASS"
        elif cid in failed_set or desc in failed_set or f"CONTRACT_{cid}" in failed_set:
            st = "FAIL"
        else:
            st = "PENDING"
        lines.append(f"- [{st}] {cid}: {desc[:220]}")
    return lines


def build_hydrated_wave_context(
    mission: MissionRecord,
    pareto: Sequence[ExperimentTrialRecord],
    recent_trials: Sequence[ExperimentTrialRecord],
    steering_events: Sequence[MissionSteeringEvent],
    *,
    recent_waves: Sequence[MissionWaveRecord] = (),
    evaluation_feedback: str | None = None,
    max_chars: int = MAX_HYDRATED_CONTEXT_CHARS,
) -> str:
    """Build a bounded (< 16000 char) archetype-aware wave prompt context preserving error tails."""
    tools = ", ".join(MissionCapabilityPack.tools_for(mission.archetype))
    is_trading = mission.archetype in _TRADING_ARCHETYPES
    latest_eval = next(
        (w.evaluation_json for w in reversed(recent_waves) if w.evaluation_json),
        None,
    )

    parts: list[str] = [
        f"MISSION: {mission.mission_id} | ARCHETYPE: {mission.archetype.value}",
        f"WAVE: {mission.current_wave + 1}/{mission.budget.max_waves}"
        + (f" | BEST_SCORE: {mission.best_score:.4f}" if is_trading else ""),
        f"TOOLS: {tools}",
        f"GOAL: {mission.goal}",
    ]
    if mission.criteria.workspace_root:
        parts.append(f"WORKSPACE_ROOT: {mission.criteria.workspace_root}")
        ws_state = read_mission_progress_snapshot(mission.criteria.workspace_root, max_chars=2400)
        if ws_state:
            parts.append(ws_state)

    if is_trading:
        parts.append(
            f"CRITERIA: min_oos_pf={mission.criteria.min_oos_profit_factor}, "
            f"max_dd={mission.criteria.max_drawdown_pct}%, min_trades/wk={mission.criteria.min_trades_per_week}"
        )
        parts.append(_format_pareto_summary(pareto))
        if recent_trials:
            recent_lines = [
                f"- w{t.wave_number} {t.param_hash[:8]} score={t.score:.3f} pass={t.passed_gate}"
                for t in recent_trials[:5]
            ]
            parts.append("RECENT TRIALS:\n" + "\n".join(recent_lines))

    parts.extend(_format_contract_status(mission, latest_eval))
    if mission.deliverable_paths:
        parts.append("DELIVERABLES:\n" + "\n".join(f"- {p}" for p in mission.deliverable_paths[:15]))

    if recent_waves:
        wave_lines = [
            f"- Wave {w.wave_number} [{w.status}]: {format_head_tail(w.summary, max_chars=3000)}"
            for w in recent_waves[-4:]
        ]
        parts.append("RECENT WAVES (head+tail bounded):\n" + "\n".join(wave_lines))

    remediation = (evaluation_feedback or "").strip() or str((latest_eval or {}).get("remediation_brief") or "").strip()
    if remediation:
        parts.append(f"EVALUATOR REMEDIATION BRIEF:\n{format_head_tail(remediation, max_chars=3000)}")

    if steering_events:
        steer_lines = [f"- ({ev.actor}) {ev.instruction}" for ev in steering_events]
        parts.append("OPERATOR STEERING:\n" + "\n".join(steer_lines))

    rendered = "\n".join(parts)
    if len(rendered) > max_chars:
        return rendered[: max_chars - 3] + "..."
    return rendered


WaveExecutorFn = Callable[[MissionRecord, str, asyncio.Queue[str]], Awaitable[WaveExecutionOutcome]]
EstopCheckFn = Callable[[], bool]
NotifyFn = Callable[[MissionRecord, str, str, Sequence[str]], Awaitable[None]]
SnapshotCaptureFn = Callable[[MissionRecord], Awaitable[str | None]]
SnapshotDiffFn = Callable[[MissionRecord, str], Awaitable[str]]
SnapshotRollbackFn = Callable[[MissionRecord, str], Awaitable[None]]
CompletedHookFn = Callable[[MissionRecord], Awaitable[Any]]


class MissionRunner:
    """Async multi-wave mission runner with budget governor, E-Stop, steering, and Dual-Gate Evaluator."""

    def __init__(
        self,
        *,
        store: MissionStorePort,
        wave_executor: WaveExecutorFn,
        is_estop_fn: EstopCheckFn,
        notify_fn: NotifyFn | None = None,
        evaluator: MissionEvaluator | None = None,
        snapshot_capture_fn: SnapshotCaptureFn | None = None,
        snapshot_diff_fn: SnapshotDiffFn | None = None,
        snapshot_rollback_fn: SnapshotRollbackFn | None = None,
        on_completed_fn: CompletedHookFn | None = None,
        max_429_retries: int = 3,
        max_transient_retries: int = 2,
        max_consecutive_wave_failures: int = 3,
        max_consecutive_eval_rejections: int = 3,
        base_retry_delay_seconds: float = 0.5,
    ) -> None:
        self._store = store
        self._wave_executor = wave_executor
        self._is_estop_fn = is_estop_fn
        self._notify_fn = notify_fn
        self._evaluator = evaluator
        self._snapshot_capture_fn = snapshot_capture_fn
        self._snapshot_diff_fn = snapshot_diff_fn
        self._snapshot_rollback_fn = snapshot_rollback_fn
        self._on_completed_fn = on_completed_fn
        self._post_completion_tasks: set[asyncio.Task[Any]] = set()
        self._max_429_retries = max(0, max_429_retries)
        self._max_transient_retries = max(0, max_transient_retries)
        self._max_consecutive_wave_failures = max(1, max_consecutive_wave_failures)
        self._max_consecutive_eval_rejections = max(1, max_consecutive_eval_rejections)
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
        attempt_429 = 0
        attempt_net = 0
        while (outcome.transient_rate_limited and attempt_429 < self._max_429_retries) or (
            outcome.transient_network_error and attempt_net < self._max_transient_retries
        ):
            retry_idx = attempt_429 if outcome.transient_rate_limited else attempt_net
            delay = self._base_retry_delay_seconds * (2**retry_idx)
            if delay > 0.0:
                await asyncio.sleep(delay)
            if outcome.transient_rate_limited:
                attempt_429 += 1
            else:
                attempt_net += 1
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

    async def _rollback_if_needed(self, mission: MissionRecord, snap_id: str | None) -> None:
        if snap_id and self._snapshot_rollback_fn is not None:
            try:
                await self._snapshot_rollback_fn(mission, snap_id)
            except Exception as exc:
                logger.warning("Snapshot rollback failed for %s (%s): %s", mission.mission_id, snap_id, exc)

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
        consecutive_failures = 0
        consecutive_eval_rejections = 0
        last_passed_contracts = 0
        last_eval_feedback: str | None = None
        if mission.current_wave == 0 and mission.criteria.workspace_root:
            initialize_mission_artifacts(mission)
        prev_passed_features, _ = count_feature_list_status(mission.criteria.workspace_root)
        prev_ws_digest = compute_workspace_content_digest(mission.criteria.workspace_root)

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
                    if mission.archetype in _TRADING_ARCHETYPES:
                        pareto = await self._store.list_pareto_frontier(mission_id, limit=5)
                        summary = f"{reason}\n{_format_pareto_summary(pareto)}"
                    else:
                        summary = reason
                    paused = await self._store.update_mission_state(
                        mission_id,
                        status=MissionStatus.AWAITING_OPERATOR_DECISION,
                        summary_text=summary,
                    )
                    final_rec = paused if paused is not None else mission
                    await self._notify(final_rec, "decision", summary)
                    return final_rec

                next_wave = mission.current_wave + 1
                pareto = (
                    await self._store.list_pareto_frontier(mission_id, limit=5)
                    if mission.archetype in _TRADING_ARCHETYPES
                    else []
                )
                recent_trials = (
                    await self._store.list_experiments(mission_id, limit=10)
                    if mission.archetype in _TRADING_ARCHETYPES
                    else []
                )
                recent_waves = await self._store.list_waves(mission_id, limit=5)
                steering_events = await self._store.pop_pending_steering_events(mission_id)
                prompt_ctx = build_hydrated_wave_context(
                    mission,
                    pareto,
                    recent_trials,
                    steering_events,
                    recent_waves=recent_waves,
                    evaluation_feedback=last_eval_feedback,
                )

                snap_id: str | None = None
                if self._snapshot_capture_fn is not None:
                    try:
                        snap_id = await self._snapshot_capture_fn(mission)
                    except Exception as snap_err:
                        logger.debug("Snapshot capture skipped for %s: %s", mission_id, snap_err)

                wave_started_at = _iso_now()
                wave_t0 = time.monotonic()
                wave_timed_out = False
                try:
                    async with asyncio.timeout(mission.budget.wave_timeout_seconds):
                        outcome = await self._execute_wave_with_retry(mission, prompt_ctx, queue)
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    wave_timed_out = True
                    outcome = WaveExecutionOutcome(
                        summary=f"Gelombang {next_wave} melewati batas waktu.",
                        transient_network_error=True,
                        timed_out=True,
                        failed=False,
                    )
                except Exception as exc:
                    outcome = WaveExecutionOutcome(
                        summary=f"Gelombang {next_wave} gagal: {format_head_tail(str(exc), max_chars=1500)}",
                        failed=True,
                    )

                if self._is_estop_fn():
                    return await self._halt_by_estop(mission)

                elapsed_s = time.monotonic() - wave_t0
                eff_snap_id = outcome.snapshot_id or snap_id
                is_timeout = wave_timed_out or outcome.timed_out
                cur_ws_digest = compute_workspace_content_digest(mission.criteria.workspace_root)
                ws_changed = bool(cur_ws_digest and prev_ws_digest and cur_ws_digest != prev_ws_digest)

                if is_timeout or outcome.failed:
                    # Preserve partial workspace edits on wave timeouts (non-destructive checkpoint & resume A16)
                    if outcome.failed and not is_timeout:
                        await self._rollback_if_needed(mission, eff_snap_id)
                    if is_timeout or outcome.transient_network_error:
                        consecutive_failures += 1
                        circuit_tripped = consecutive_failures >= self._max_consecutive_wave_failures
                    else:
                        consecutive_failures += 1
                        circuit_tripped = True
                    update_mission_artifacts(
                        mission.criteria.workspace_root,
                        mission_id,
                        wave_number=next_wave,
                        status="TIMED_OUT" if is_timeout else "FAILED",
                        summary=outcome.summary,
                        verified_evidence=outcome.verified_evidence,
                    )
                    _record_mission_mast(
                        "FM_1_5" if is_timeout else "FM_3_2",
                        outcome.summary,
                        prevented=not circuit_tripped,
                        mission_id=mission_id,
                        wave=next_wave,
                    )

                    await self._store.record_wave(
                        MissionWaveRecord(
                            mission_id=mission_id,
                            wave_number=next_wave,
                            status="TIMED_OUT" if is_timeout else "FAILED",
                            summary=outcome.summary,
                            best_score_after=mission.best_score,
                            trials_added=outcome.trials_added,
                            paid_cost_usd=outcome.paid_cost_usd,
                            free_tier_tokens=outcome.free_tier_tokens,
                            elapsed_seconds=elapsed_s,
                            started_at=wave_started_at,
                            snapshot_id=eff_snap_id,
                        )
                    )
                    if not circuit_tripped:
                        no_imp_delta = 0 if (is_timeout and ws_changed) else mission.no_improvement_waves + 1
                        prev_ws_digest = cur_ws_digest
                        await self._store.update_mission_state(
                            mission_id,
                            current_wave=next_wave,
                            no_improvement_waves=no_imp_delta,
                            paid_cost_usd_delta=outcome.paid_cost_usd,
                            free_tier_tokens_delta=outcome.free_tier_tokens,
                            summary_text=f"{outcome.summary}; lanjut ke gelombang berikutnya.",
                        )
                        continue

                    failed_rec = await self._store.update_mission_state(
                        mission_id,
                        status=MissionStatus.FAILED,
                        current_wave=next_wave,
                        no_improvement_waves=mission.no_improvement_waves + 1,
                        paid_cost_usd_delta=outcome.paid_cost_usd,
                        free_tier_tokens_delta=outcome.free_tier_tokens,
                        summary_text=outcome.summary,
                        last_error=format_head_tail(outcome.summary, max_chars=1500),
                    )
                    final_rec = failed_rec if failed_rec is not None else mission
                    await self._notify(final_rec, "failed", outcome.summary, outcome.deliverable_paths)
                    return final_rec

                consecutive_failures = 0
                eval_dict: dict[str, Any] = {}
                effective_completed = outcome.completed
                effective_summary = outcome.summary
                eval_score_delta = False

                if (
                    outcome.completed
                    and self._evaluator is not None
                    and self._evaluator.should_enforce(mission, outcome.deliverable_paths)
                ):
                    diff_summary = ""
                    if eff_snap_id and self._snapshot_diff_fn is not None:
                        try:
                            diff_summary = await self._snapshot_diff_fn(mission, eff_snap_id)
                        except Exception as diff_err:
                            logger.debug("Snapshot diff failed for %s: %s", mission_id, diff_err)

                    eval_kw: dict[str, Any] = {
                        "generator_summary": outcome.summary,
                        "deliverable_paths": outcome.deliverable_paths,
                        "completed_checks": outcome.completed_checks,
                        "verified_sources_count": outcome.verified_sources_count,
                        "diff_summary": diff_summary,
                        "recent_waves": recent_waves,
                    }
                    try:
                        if "verified_evidence" in inspect.signature(self._evaluator.evaluate_mission).parameters:
                            eval_kw["verified_evidence"] = outcome.verified_evidence
                    except (TypeError, ValueError) as sig_err:
                        logger.debug("Evaluator signature inspection skipped: %s", sig_err)
                    verdict = await self._evaluator.evaluate_mission(mission, **eval_kw)
                    eval_dict = verdict.to_dict()
                    if len(verdict.passed_items) > last_passed_contracts:
                        last_passed_contracts = len(verdict.passed_items)
                        eval_score_delta = True

                    if verdict.passed:
                        consecutive_eval_rejections = 0
                        last_eval_feedback = None
                    else:
                        consecutive_eval_rejections += 1
                        effective_completed = False
                        last_eval_feedback = verdict.remediation_brief or verdict.evaluator_mode
                        effective_summary = f"[Evaluator REJECTED #{consecutive_eval_rejections}] {last_eval_feedback}"
                        _record_mission_mast(
                            "FM_3_2",
                            effective_summary,
                            prevented=consecutive_eval_rejections < self._max_consecutive_eval_rejections,
                            mission_id=mission_id,
                            wave=next_wave,
                        )

                cur_passed_features, _ = update_mission_artifacts(
                    mission.criteria.workspace_root,
                    mission_id,
                    wave_number=next_wave,
                    status="EVAL_REJECTED" if (outcome.completed and not effective_completed) else "COMPLETED",
                    summary=effective_summary,
                    passed_items=eval_dict.get("passed_items") or (),
                    failed_items=eval_dict.get("failed_items") or (),
                    verified_evidence=outcome.verified_evidence,
                )
                is_trading = mission.archetype in _TRADING_ARCHETYPES
                if is_trading:
                    improved = outcome.best_score > mission.best_score
                else:
                    new_delivs = set(outcome.deliverable_paths) - set(mission.deliverable_paths)
                    feature_delta = cur_passed_features > prev_passed_features
                    has_ledger_pass = any(
                        isinstance(ev, dict) and ev.get("status") == "passed"
                        for ev in (outcome.verified_evidence or ())
                    )
                    has_checks = (
                        any(str(v).strip() for v in outcome.completed_checks.values())
                        if outcome.verified_evidence is None
                        else has_ledger_pass
                    )
                    improved = (
                        outcome.best_score > mission.best_score
                        or eval_score_delta
                        or feature_delta
                        or ws_changed
                        or bool(new_delivs)
                        or has_checks
                    )
                prev_passed_features = cur_passed_features
                prev_ws_digest = cur_ws_digest

                new_best = max(mission.best_score, outcome.best_score)
                new_no_imp = 0 if improved else mission.no_improvement_waves + 1

                await self._store.record_wave(
                    MissionWaveRecord(
                        mission_id=mission_id,
                        wave_number=next_wave,
                        status="EVAL_REJECTED" if (outcome.completed and not effective_completed) else "COMPLETED",
                        summary=effective_summary,
                        best_score_after=new_best,
                        trials_added=outcome.trials_added,
                        paid_cost_usd=outcome.paid_cost_usd,
                        free_tier_tokens=outcome.free_tier_tokens,
                        elapsed_seconds=elapsed_s,
                        started_at=wave_started_at,
                        evaluation_json=eval_dict,
                        snapshot_id=eff_snap_id,
                    )
                )

                if not effective_completed and consecutive_eval_rejections >= self._max_consecutive_eval_rejections:
                    paused = await self._store.update_mission_state(
                        mission_id,
                        status=MissionStatus.AWAITING_OPERATOR_DECISION,
                        current_wave=next_wave,
                        no_improvement_waves=new_no_imp,
                        best_score=new_best,
                        paid_cost_usd_delta=outcome.paid_cost_usd,
                        free_tier_tokens_delta=outcome.free_tier_tokens,
                        deliverable_paths=outcome.deliverable_paths or None,
                        summary_text=effective_summary,
                    )
                    final_rec = paused if paused is not None else mission
                    await self._notify(final_rec, "decision", effective_summary, outcome.deliverable_paths)
                    return final_rec

                if effective_completed and outcome.approval_record is not None:
                    await self._store.create_approval(outcome.approval_record)
                    target_status = MissionStatus.AWAITING_APPROVAL
                elif effective_completed:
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
                    summary_text=effective_summary,
                )
                mission = updated if updated is not None else mission

                if target_status == MissionStatus.AWAITING_APPROVAL:
                    await self._notify(mission, "approval", effective_summary, outcome.deliverable_paths)
                    return mission
                if target_status == MissionStatus.COMPLETED:
                    await self._notify(mission, "completed", effective_summary, outcome.deliverable_paths)
                    self._schedule_on_completed(mission)
                    return mission
                await self._notify(mission, "progress", effective_summary)
        finally:
            self._steering_queues.pop(mission_id, None)

    def _schedule_on_completed(self, mission: MissionRecord) -> None:
        if self._on_completed_fn is None:
            return
        cb = self._on_completed_fn

        async def _safe_run() -> None:
            try:
                await cb(mission)
            except Exception as exc:
                logger.debug("Post-completion mission hook skipped for %s: %s", mission.mission_id, exc)

        task = asyncio.create_task(_safe_run(), name=f"mission-complete-hook-{mission.mission_id}")
        self._post_completion_tasks.add(task)
        task.add_done_callback(self._post_completion_tasks.discard)
