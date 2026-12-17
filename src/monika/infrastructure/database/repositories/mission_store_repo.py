"""SQLAlchemy repository implementing MissionStorePort on canonical `missions` and `mission_events`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import threading
from typing import Optional, TypeVar

from sqlalchemy import desc, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from monika.domain.ports.mission_store_port import (
    ACTIVE_MISSION_STATUSES,
    RECOVERABLE_MISSION_STATUSES,
    ExperimentTrialRecord,
    MissionAcceptanceCriteria,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionWaveRecord,
)
from monika.infrastructure.database.models import Mission, MissionEvent
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Infrastructure.MissionStoreRepo")

_T = TypeVar("_T")
_MISSION_TABLES = ("missions", "mission_events")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _orm_to_mission(row: Mission) -> MissionRecord:
    return MissionRecord(
        mission_id=str(row.mission_id),
        goal=str(row.goal),
        goal_hash=str(row.goal_hash),
        archetype=MissionArchetype(str(row.archetype)),
        status=MissionStatus(str(row.status)),
        origin_channel=str(row.origin_channel),
        origin_chat_id=str(row.origin_chat_id),
        criteria=MissionAcceptanceCriteria.from_dict(json.loads(str(row.criteria_json))),
        budget=MissionBudgetPolicy.from_dict(json.loads(str(row.budget_json))),
        current_wave=int(row.current_wave),
        no_improvement_waves=int(row.no_improvement_waves),
        total_exploration_trials=int(row.total_exploration_trials),
        holdout_audit_count=int(row.holdout_audit_count),
        best_score=float(row.best_score),
        paid_cost_usd=float(row.paid_cost_usd),
        free_tier_tokens=int(row.free_tier_tokens),
        winning_profile_id=str(row.winning_profile_id) if row.winning_profile_id is not None else None,
        deliverable_paths=[str(p) for p in json.loads(str(row.deliverable_paths_json or "[]"))],
        summary_text=str(row.summary_text or ""),
        last_error=str(row.last_error) if row.last_error is not None else None,
        created_at=str(row.created_at),
        updated_at=str(row.updated_at),
    )


def _event_to_wave(row: MissionEvent) -> MissionWaveRecord:
    try:
        parsed = json.loads(str(row.payload_json or "{}"))
    except json.JSONDecodeError, TypeError, ValueError:
        parsed = {}
    payload = parsed if isinstance(parsed, dict) else {}
    raw_eval = payload.get("evaluation_json", {})
    eval_dict = dict(raw_eval) if isinstance(raw_eval, dict) else {}
    snap_raw = payload.get("snapshot_id")
    return MissionWaveRecord(
        mission_id=str(row.mission_id),
        wave_number=int(row.wave_number or 0),
        status=str(row.status or payload.get("status", "")),
        summary=str(payload.get("summary", "")),
        best_score_after=float(payload.get("best_score_after", 0.0)),
        trials_added=int(payload.get("trials_added", 0)),
        paid_cost_usd=float(payload.get("paid_cost_usd", 0.0)),
        free_tier_tokens=int(payload.get("free_tier_tokens", 0)),
        elapsed_seconds=float(payload.get("elapsed_seconds", 0.0)),
        started_at=str(payload.get("started_at", "")),
        finished_at=str(payload.get("finished_at", "")),
        evaluation_json=eval_dict,
        snapshot_id=str(snap_raw) if snap_raw is not None else None,
    )


def _event_to_experiment(row: MissionEvent) -> ExperimentTrialRecord:
    p = json.loads(str(row.payload_json or "{}"))
    return ExperimentTrialRecord(
        mission_id=str(row.mission_id),
        wave_number=int(row.wave_number or 0),
        param_hash=str(row.event_key or p.get("param_hash", "")),
        stage=str(row.stage or p.get("stage", "explore")),
        strategy_ids=[str(s) for s in p.get("strategy_ids", [])],
        symbols=[str(s) for s in p.get("symbols", [])],
        timeframe=str(p.get("timeframe", "")),
        score=float(row.sort_score if row.sort_score is not None else p.get("score", 0.0)),
        is_pf=float(p.get("is_pf", 0.0)),
        val_pf=float(p.get("val_pf", 0.0)),
        oos_pf=float(p["oos_pf"]) if p.get("oos_pf") is not None else None,
        trades_per_week=float(p.get("trades_per_week", 0.0)),
        profitable_weeks_pct=float(p.get("profitable_weeks_pct", 0.0)),
        max_drawdown_pct=float(row.drawdown_pct if row.drawdown_pct is not None else p.get("max_drawdown_pct", 0.0)),
        per_trade_sr=float(p.get("per_trade_sr", 0.0)),
        weekly_p_value=float(p.get("weekly_p_value", 1.0)),
        passed_gate=bool(row.passed_gate),
        failure_reasons=[str(r) for r in p.get("failure_reasons", [])],
        metrics_json=dict(p.get("metrics_json", {})),
        created_at=str(row.created_at),
    )


def _event_to_approval(row: MissionEvent) -> MissionApprovalRecord:
    p = json.loads(str(row.payload_json or "{}"))
    return MissionApprovalRecord(
        approval_id=str(row.event_key or p.get("approval_id", "")),
        mission_id=str(row.mission_id),
        action_type=str(p.get("action_type", "")),
        profile_id=str(p.get("profile_id", "")),
        target_mode=str(p.get("target_mode", "")),
        status=str(row.status or p.get("status", "PENDING")),
        payload=dict(p.get("payload", {})),
        hmac_signature=str(p.get("hmac_signature", "")),
        resolved_by=str(p["resolved_by"]) if p.get("resolved_by") is not None else None,
        resolution_note=str(p["resolution_note"]) if p.get("resolution_note") is not None else None,
        created_at=str(row.created_at),
        resolved_at=str(p["resolved_at"]) if p.get("resolved_at") is not None else None,
    )


class SqlAlchemyMissionStoreRepository:
    """Thread-safe SQLAlchemy repository implementing `MissionStorePort` on canonical DB or isolated SQLite."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._engine: Optional[Engine] = None
        self._factory: Optional[sessionmaker[Session]] = None
        self._ensure_initialized()

    def _ensure_initialized(self) -> sessionmaker[Session]:
        with self._lock:
            if self._factory is None:
                eng = get_sync_engine(self._db_path, isolated=self._db_path is not None)
                ensure_tables_sync(eng, _MISSION_TABLES)
                self._engine = eng
                self._factory = create_sync_session_factory(eng)
            return self._factory

    def _exec_sync(self, fn: Callable[[Session], _T]) -> _T:
        with self._lock:
            factory = self._ensure_initialized()
            with factory() as sess:
                try:
                    res = fn(sess)
                    sess.commit()
                    return res
                except Exception:
                    sess.rollback()
                    raise

    async def _run(self, fn: Callable[[Session], _T]) -> _T:
        return await asyncio.to_thread(self._exec_sync, fn)

    def close(self) -> None:
        with self._lock:
            if self._engine is not None and self._db_path is not None:
                try:
                    self._engine.dispose()
                except Exception as exc:
                    logger.debug("MissionStore engine dispose skipped: %s", exc)
            self._engine = None
            self._factory = None

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        d = record.to_dict()
        crit_json = json.dumps(d.pop("criteria"))
        budg_json = json.dumps(d.pop("budget"))
        deliv_json = json.dumps(d.pop("deliverable_paths"))

        def _op(sess: Session) -> MissionRecord:
            sess.add(
                Mission(
                    mission_id=record.mission_id,
                    goal=record.goal,
                    goal_hash=record.goal_hash,
                    archetype=record.archetype.value,
                    status=record.status.value,
                    origin_channel=record.origin_channel,
                    origin_chat_id=record.origin_chat_id,
                    criteria_json=crit_json,
                    budget_json=budg_json,
                    current_wave=record.current_wave,
                    no_improvement_waves=record.no_improvement_waves,
                    total_exploration_trials=record.total_exploration_trials,
                    holdout_audit_count=record.holdout_audit_count,
                    best_score=record.best_score,
                    paid_cost_usd=record.paid_cost_usd,
                    free_tier_tokens=record.free_tier_tokens,
                    winning_profile_id=record.winning_profile_id,
                    deliverable_paths_json=deliv_json,
                    summary_text=record.summary_text,
                    last_error=record.last_error,
                    created_at=record.created_at,
                    updated_at=record.updated_at,
                )
            )
            return record

        return await self._run(_op)

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        def _op(sess: Session) -> MissionRecord | None:
            row = sess.get(Mission, mission_id)
            return _orm_to_mission(row) if row is not None else None

        return await self._run(_op)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        active_vals = tuple(s.value for s in sorted(ACTIVE_MISSION_STATUSES, key=lambda x: x.value))

        def _op(sess: Session) -> MissionRecord | None:
            row = sess.execute(
                select(Mission)
                .where(Mission.goal_hash == goal_hash, Mission.status.in_(active_vals))
                .order_by(desc(Mission.created_at))
                .limit(1)
            ).scalar_one_or_none()
            return _orm_to_mission(row) if row is not None else None

        return await self._run(_op)

    async def list_missions(
        self, *, statuses: Sequence[MissionStatus] | None = None, limit: int = 25
    ) -> list[MissionRecord]:
        if statuses is not None and len(statuses) == 0:
            return []

        def _op(sess: Session) -> list[MissionRecord]:
            stmt = select(Mission)
            if statuses is not None:
                stmt = stmt.where(Mission.status.in_([s.value for s in statuses]))
            stmt = stmt.order_by(desc(Mission.created_at), desc(Mission.mission_id)).limit(limit)
            rows = sess.execute(stmt).scalars().all()
            return [_orm_to_mission(r) for r in rows]

        return await self._run(_op)

    async def list_recoverable_missions(self) -> list[MissionRecord]:
        recoverable = tuple(s.value for s in sorted(RECOVERABLE_MISSION_STATUSES, key=lambda x: x.value))

        def _op(sess: Session) -> list[MissionRecord]:
            rows = (
                sess.execute(
                    select(Mission)
                    .where(Mission.status.in_(recoverable))
                    .order_by(Mission.created_at.asc(), Mission.mission_id.asc())
                )
                .scalars()
                .all()
            )
            return [_orm_to_mission(r) for r in rows]

        return await self._run(_op)

    async def update_mission_state(
        self,
        mission_id: str,
        *,
        status: MissionStatus | None = None,
        current_wave: int | None = None,
        no_improvement_waves: int | None = None,
        best_score: float | None = None,
        paid_cost_usd_delta: float = 0.0,
        free_tier_tokens_delta: int = 0,
        winning_profile_id: str | None = None,
        deliverable_paths: Sequence[str] | None = None,
        summary_text: str | None = None,
        last_error: str | None = None,
    ) -> MissionRecord | None:
        def _op(sess: Session) -> MissionRecord | None:
            row = sess.get(Mission, mission_id)
            if row is None:
                return None
            row.updated_at = _utc_now_iso()
            if status is not None:
                row.status = status.value
            if current_wave is not None:
                row.current_wave = current_wave
            if no_improvement_waves is not None:
                row.no_improvement_waves = no_improvement_waves
            if best_score is not None:
                row.best_score = best_score
            if winning_profile_id is not None:
                row.winning_profile_id = winning_profile_id
            if deliverable_paths is not None:
                row.deliverable_paths_json = json.dumps(list(deliverable_paths))
            if summary_text is not None:
                row.summary_text = summary_text
            if last_error is not None:
                row.last_error = last_error
            if paid_cost_usd_delta != 0.0:
                row.paid_cost_usd = float(row.paid_cost_usd) + float(paid_cost_usd_delta)
            if free_tier_tokens_delta != 0:
                row.free_tier_tokens = int(row.free_tier_tokens) + int(free_tier_tokens_delta)
            return _orm_to_mission(row)

        return await self._run(_op)

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
    ) -> MissionRecord | None:
        def _op(sess: Session) -> MissionRecord | None:
            row = sess.get(Mission, mission_id)
            if row is None:
                return None
            current = MissionBudgetPolicy.from_dict(json.loads(str(row.budget_json)))
            extended = MissionBudgetPolicy(
                max_waves=min(100, current.max_waves + max(0, extra_waves)),
                max_wall_clock_hours=min(48.0, current.max_wall_clock_hours + max(0.0, extra_hours)),
                max_paid_cost_usd=min(100.0, current.max_paid_cost_usd + max(0.0, extra_paid_cost_usd)),
                max_no_improvement_waves=current.max_no_improvement_waves,
                max_holdout_audits=min(15, current.max_holdout_audits + max(0, extra_holdout_audits)),
                wave_timeout_seconds=current.wave_timeout_seconds,
            )
            if row.status == MissionStatus.AWAITING_OPERATOR_DECISION.value:
                row.status = MissionStatus.QUEUED.value
            row.budget_json = json.dumps(extended.to_dict())
            row.no_improvement_waves = 0
            row.updated_at = _utc_now_iso()
            return _orm_to_mission(row)

        return await self._run(_op)

    async def record_wave(self, wave: MissionWaveRecord) -> None:
        payload = asdict(wave)
        payload["evaluation_json"] = payload.get("evaluation_json") or {}

        def _op(sess: Session) -> None:
            sess.add(
                MissionEvent(
                    mission_id=wave.mission_id,
                    event_kind="wave",
                    event_key=None,
                    wave_number=wave.wave_number,
                    stage=None,
                    status=wave.status,
                    consumed=0,
                    passed_gate=0,
                    sort_score=wave.best_score_after,
                    drawdown_pct=None,
                    payload_json=json.dumps(payload, default=str),
                    created_at=wave.finished_at or wave.started_at or _utc_now_iso(),
                )
            )

        await self._run(_op)

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[MissionWaveRecord]:
        def _op(sess: Session) -> list[MissionWaveRecord]:
            rows = (
                sess.execute(
                    select(MissionEvent)
                    .where(MissionEvent.mission_id == mission_id, MissionEvent.event_kind == "wave")
                    .order_by(MissionEvent.wave_number.asc(), MissionEvent.id.asc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return [_event_to_wave(r) for r in rows]

        return await self._run(_op)

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]:
        d = asdict(trial)

        def _op(sess: Session) -> tuple[bool, int]:
            ev = MissionEvent(
                mission_id=trial.mission_id,
                event_kind="experiment",
                event_key=trial.param_hash,
                wave_number=trial.wave_number,
                stage=trial.stage,
                status=None,
                consumed=0,
                passed_gate=1 if trial.passed_gate else 0,
                sort_score=trial.score,
                drawdown_pct=trial.max_drawdown_pct,
                payload_json=json.dumps(d, default=str),
                created_at=trial.created_at,
            )
            try:
                with sess.begin_nested():
                    sess.add(ev)
                    sess.flush()
            except IntegrityError:
                m_row = sess.get(Mission, trial.mission_id)
                return (False, int(m_row.total_exploration_trials) if m_row is not None else 0)
            m_row = sess.get(Mission, trial.mission_id)
            if m_row is not None and trial.stage == "explore":
                m_row.total_exploration_trials = int(m_row.total_exploration_trials) + 1
                m_row.updated_at = _utc_now_iso()
            return (True, int(m_row.total_exploration_trials) if m_row is not None else 0)

        return await self._run(_op)

    async def list_experiments(
        self, mission_id: str, *, stage: str | None = None, limit: int = 50
    ) -> list[ExperimentTrialRecord]:
        def _op(sess: Session) -> list[ExperimentTrialRecord]:
            stmt = select(MissionEvent).where(
                MissionEvent.mission_id == mission_id, MissionEvent.event_kind == "experiment"
            )
            if stage is not None:
                stmt = stmt.where(MissionEvent.stage == stage)
            rows = sess.execute(stmt.order_by(MissionEvent.id.asc()).limit(limit)).scalars().all()
            return [_event_to_experiment(r) for r in rows]

        return await self._run(_op)

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[ExperimentTrialRecord]:
        def _op(sess: Session) -> list[ExperimentTrialRecord]:
            rows = (
                sess.execute(
                    select(MissionEvent).where(
                        MissionEvent.mission_id == mission_id, MissionEvent.event_kind == "experiment"
                    )
                )
                .scalars()
                .all()
            )
            records = [_event_to_experiment(r) for r in rows]
            records.sort(
                key=lambda rec: (
                    1 if rec.passed_gate else 0,
                    float(
                        rec.oos_pf if rec.oos_pf is not None else (rec.val_pf if rec.val_pf is not None else rec.is_pf)
                    ),
                    float(rec.score),
                    -float(rec.max_drawdown_pct),
                ),
                reverse=True,
            )
            return records[:limit]

        return await self._run(_op)

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        def _op(sess: Session) -> tuple[bool, int, int]:
            row = sess.get(Mission, mission_id)
            if row is None:
                return (False, 0, 0)
            current = int(row.holdout_audit_count)
            max_allowed = MissionBudgetPolicy.from_dict(json.loads(str(row.budget_json))).max_holdout_audits
            if current >= max_allowed:
                return (False, current, max_allowed)
            new_count = current + 1
            row.holdout_audit_count = new_count
            row.updated_at = _utc_now_iso()
            return (True, new_count, max_allowed)

        return await self._run(_op)

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        now_iso = _utc_now_iso()

        def _op(sess: Session) -> int:
            ev = MissionEvent(
                mission_id=mission_id,
                event_kind="steering",
                event_key=None,
                consumed=0,
                passed_gate=0,
                payload_json=json.dumps({"instruction": instruction, "actor": actor}),
                created_at=now_iso,
            )
            sess.add(ev)
            sess.flush()
            return int(ev.id or 0)

        return await self._run(_op)

    async def pop_pending_steering_events(self, mission_id: str) -> list[MissionSteeringEvent]:
        def _op(sess: Session) -> list[MissionSteeringEvent]:
            rows = (
                sess.execute(
                    select(MissionEvent)
                    .where(
                        MissionEvent.mission_id == mission_id,
                        MissionEvent.event_kind == "steering",
                        MissionEvent.consumed == 0,
                    )
                    .order_by(MissionEvent.id.asc())
                )
                .scalars()
                .all()
            )
            events: list[MissionSteeringEvent] = []
            for r in rows:
                r.consumed = 1
                p = json.loads(str(r.payload_json or "{}"))
                events.append(
                    MissionSteeringEvent(
                        event_id=int(r.id),
                        mission_id=str(r.mission_id),
                        instruction=str(p.get("instruction", "")),
                        actor=str(p.get("actor", "operator")),
                        consumed=True,
                        created_at=str(r.created_at),
                    )
                )
            return events

        return await self._run(_op)

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        d = asdict(approval)

        def _op(sess: Session) -> MissionApprovalRecord:
            sess.add(
                MissionEvent(
                    mission_id=approval.mission_id,
                    event_kind="approval",
                    event_key=approval.approval_id,
                    status=approval.status,
                    consumed=0,
                    passed_gate=0,
                    payload_json=json.dumps(d, default=str),
                    created_at=approval.created_at,
                )
            )
            return approval

        return await self._run(_op)

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None:
        def _op(sess: Session) -> MissionApprovalRecord | None:
            row = sess.execute(
                select(MissionEvent).where(
                    MissionEvent.event_kind == "approval",
                    MissionEvent.event_key == approval_id,
                )
            ).scalar_one_or_none()
            return _event_to_approval(row) if row is not None else None

        return await self._run(_op)

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]:
        def _op(sess: Session) -> list[MissionApprovalRecord]:
            stmt = select(MissionEvent).where(
                MissionEvent.event_kind == "approval",
                MissionEvent.status == "PENDING",
            )
            if mission_id is not None:
                stmt = stmt.where(MissionEvent.mission_id == mission_id)
            rows = (
                sess.execute(stmt.order_by(MissionEvent.created_at.asc(), MissionEvent.event_key.asc())).scalars().all()
            )
            return [_event_to_approval(r) for r in rows]

        return await self._run(_op)

    async def resolve_approval(
        self, approval_id: str, *, status: str, resolved_by: str, resolution_note: str = ""
    ) -> MissionApprovalRecord | None:
        def _op(sess: Session) -> MissionApprovalRecord | None:
            row = sess.execute(
                select(MissionEvent).where(
                    MissionEvent.event_kind == "approval",
                    MissionEvent.event_key == approval_id,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            p = json.loads(str(row.payload_json or "{}"))
            p["status"] = status
            p["resolved_by"] = resolved_by
            p["resolution_note"] = resolution_note
            p["resolved_at"] = _utc_now_iso()
            row.status = status
            row.payload_json = json.dumps(p, default=str)
            return _event_to_approval(row)

        return await self._run(_op)


SQLiteMissionStoreRepo = SqlAlchemyMissionStoreRepository

__all__ = ["SQLiteMissionStoreRepo", "SqlAlchemyMissionStoreRepository"]
