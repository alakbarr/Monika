# ==============================================================================
# File: domain/ports/mission_store_port.py
# ==============================================================================

"""Pure domain port and typed DTO contracts for the Durable Multi-Wave Autonomous Mission Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import math
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


class MissionArchetype(str, Enum):
    """Canonical mission archetypes supported by AutonomousMissionService."""

    STRATEGY_DISCOVERY = "strategy_discovery"
    MT5_PERFORMANCE_AUDIT = "mt5_performance_audit"
    DEEP_RESEARCH_DELIVERABLE = "deep_research_deliverable"
    CODING_ENGINEERING = "coding_engineering"
    GENERAL_AUTONOMOUS = "general_autonomous"


class MissionStatus(str, Enum):
    """Durable lifecycle states for long-horizon autonomous missions."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    AWAITING_OPERATOR_DECISION = "AWAITING_OPERATOR_DECISION"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    HALTED_BY_ESTOP = "HALTED_BY_ESTOP"


ACTIVE_MISSION_STATUSES: frozenset[MissionStatus] = frozenset(
    {
        MissionStatus.QUEUED,
        MissionStatus.RUNNING,
        MissionStatus.PAUSED,
        MissionStatus.AWAITING_OPERATOR_DECISION,
        MissionStatus.AWAITING_APPROVAL,
    }
)

RECOVERABLE_MISSION_STATUSES: frozenset[MissionStatus] = frozenset(
    {
        MissionStatus.QUEUED,
        MissionStatus.RUNNING,
    }
)


def compute_goal_hash(goal: str, archetype: MissionArchetype | str) -> str:
    """Compute a deterministic normalized dedup hash for an autonomous mission goal."""
    arch_str = archetype.value if isinstance(archetype, MissionArchetype) else str(archetype).strip().lower()
    normalized = " ".join(str(goal or "").strip().lower().split())
    return hashlib.sha256(f"{arch_str}:{normalized}".encode("utf-8")).hexdigest()[:24]


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_float(val: Any, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        out = float(val)
    except TypeError, ValueError:
        return default
    return out if math.isfinite(out) else default


def _safe_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except TypeError, ValueError:
        return default


@dataclass(frozen=True)
class MissionBudgetPolicy:
    """Safety & plateau budget governor defaults (Owner Decision A1)."""

    max_waves: int = 12
    max_wall_clock_hours: float = 2.0
    max_paid_cost_usd: float = 5.0
    max_no_improvement_waves: int = 4
    max_holdout_audits: int = 5
    wave_timeout_seconds: float = 600.0

    def __post_init__(self) -> None:
        if self.max_waves < 1 or self.max_waves > 100:
            raise ValueError(f"max_waves must be in [1, 100], got {self.max_waves}")
        if not math.isfinite(self.max_wall_clock_hours) or not (0.05 <= self.max_wall_clock_hours <= 48.0):
            raise ValueError(f"max_wall_clock_hours must be in [0.05, 48.0], got {self.max_wall_clock_hours}")
        if not math.isfinite(self.max_paid_cost_usd) or not (0.0 <= self.max_paid_cost_usd <= 100.0):
            raise ValueError(f"max_paid_cost_usd must be in [0.0, 100.0], got {self.max_paid_cost_usd}")
        if self.max_no_improvement_waves < 1 or self.max_no_improvement_waves > 30:
            raise ValueError(f"max_no_improvement_waves must be in [1, 30], got {self.max_no_improvement_waves}")
        if self.max_holdout_audits < 1 or self.max_holdout_audits > 15:
            raise ValueError(f"max_holdout_audits must be in [1, 15], got {self.max_holdout_audits}")
        if not math.isfinite(self.wave_timeout_seconds) or not (10.0 <= self.wave_timeout_seconds <= 1800.0):
            raise ValueError(f"wave_timeout_seconds must be in [10.0, 1800.0], got {self.wave_timeout_seconds}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_waves": self.max_waves,
            "max_wall_clock_hours": self.max_wall_clock_hours,
            "max_paid_cost_usd": self.max_paid_cost_usd,
            "max_no_improvement_waves": self.max_no_improvement_waves,
            "max_holdout_audits": self.max_holdout_audits,
            "wave_timeout_seconds": self.wave_timeout_seconds,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> MissionBudgetPolicy:
        raw = data or {}
        return cls(
            max_waves=_safe_int(raw.get("max_waves"), 12),
            max_wall_clock_hours=_safe_float(raw.get("max_wall_clock_hours"), 2.0),
            max_paid_cost_usd=_safe_float(raw.get("max_paid_cost_usd"), 5.0),
            max_no_improvement_waves=_safe_int(raw.get("max_no_improvement_waves"), 4),
            max_holdout_audits=_safe_int(raw.get("max_holdout_audits"), 5),
            wave_timeout_seconds=_safe_float(raw.get("wave_timeout_seconds"), 600.0),
        )


@dataclass(frozen=True)
class MissionAcceptanceCriteria:
    """Deterministic completion contract across all 4 mission archetypes."""

    # Quantitative strategy/portfolio targets (8-Point Institutional Statistical Proof Gate)
    min_oos_profit_factor: float = 2.0
    min_trades_per_week: float = 10.0
    min_profitable_weeks_pct: float = 65.0
    max_drawdown_pct: float = 12.0
    max_weekly_drawdown_pct: float = 6.0
    max_consecutive_losing_weeks: int = 3
    max_cscv_pbo: float = 0.35
    min_is_to_oos_pf_ratio: float = 0.65
    min_dsr: float = 0.95
    max_fdr_q: float = 0.05
    min_pf_lcb_95: float = 1.25
    max_weekly_p_value: float = 0.01
    min_jackknife_pf: float = 1.20
    min_stressed_2x_pf: float = 1.25
    min_plateau_pf: float = 1.20
    min_half_oos_pf: float = 1.15
    max_single_symbol_share: float = 0.75
    max_risk_of_ruin_prob: float = 0.01
    max_rt_cost_ratio: float = 0.20
    min_oos_weeks: int = 16
    min_oos_trades: int = 150
    target_symbols: tuple[str, ...] = field(default_factory=tuple)
    target_timeframes: tuple[str, ...] = field(default_factory=lambda: ("M15", "H1"))

    # Deliverable & general/coding autonomous mission targets
    required_deliverable_extensions: tuple[str, ...] = field(default_factory=tuple)
    required_sections: tuple[str, ...] = field(default_factory=tuple)
    min_verified_sources: int = 0
    required_checks: tuple[str, ...] = field(default_factory=tuple)
    verification_commands: tuple[str, ...] = field(default_factory=tuple)
    contract_items: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    workspace_root: str = ""
    require_independent_evaluator: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_oos_profit_factor": self.min_oos_profit_factor,
            "min_trades_per_week": self.min_trades_per_week,
            "min_profitable_weeks_pct": self.min_profitable_weeks_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_weekly_drawdown_pct": self.max_weekly_drawdown_pct,
            "max_consecutive_losing_weeks": self.max_consecutive_losing_weeks,
            "max_cscv_pbo": self.max_cscv_pbo,
            "min_is_to_oos_pf_ratio": self.min_is_to_oos_pf_ratio,
            "min_dsr": self.min_dsr,
            "max_fdr_q": self.max_fdr_q,
            "min_pf_lcb_95": self.min_pf_lcb_95,
            "max_weekly_p_value": self.max_weekly_p_value,
            "min_jackknife_pf": self.min_jackknife_pf,
            "min_stressed_2x_pf": self.min_stressed_2x_pf,
            "min_plateau_pf": self.min_plateau_pf,
            "min_half_oos_pf": self.min_half_oos_pf,
            "max_single_symbol_share": self.max_single_symbol_share,
            "max_risk_of_ruin_prob": self.max_risk_of_ruin_prob,
            "max_rt_cost_ratio": self.max_rt_cost_ratio,
            "min_oos_weeks": self.min_oos_weeks,
            "min_oos_trades": self.min_oos_trades,
            "target_symbols": list(self.target_symbols),
            "target_timeframes": list(self.target_timeframes),
            "required_deliverable_extensions": list(self.required_deliverable_extensions),
            "required_sections": list(self.required_sections),
            "min_verified_sources": self.min_verified_sources,
            "required_checks": list(self.required_checks),
            "verification_commands": list(self.verification_commands),
            "contract_items": [dict(item) for item in self.contract_items],
            "workspace_root": self.workspace_root,
            "require_independent_evaluator": self.require_independent_evaluator,
        }

    @classmethod
    def _normalize_contract_items(cls, raw_items: Any) -> tuple[dict[str, Any], ...]:
        if not isinstance(raw_items, (list, tuple)):
            return ()
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_items, start=1):
            if isinstance(item, Mapping):
                desc = str(item.get("description") or item.get("title") or item.get("criterion") or "").strip()
                raw_id = str(item.get("id") or "").strip()
                if not desc and not raw_id:
                    continue
                item_id = raw_id or f"C{idx}"
                norm = dict(item)
                norm["id"] = item_id
                if desc:
                    norm["description"] = desc
                out.append(norm)
            else:
                text = str(item or "").strip()
                if text:
                    out.append({"id": f"C{idx}", "description": text})
        return tuple(out)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> MissionAcceptanceCriteria:
        raw = data or {}
        tfs = raw.get("target_timeframes")
        req_eval_raw = raw.get("require_independent_evaluator")
        req_eval = bool(req_eval_raw) if isinstance(req_eval_raw, bool) else True
        return cls(
            min_oos_profit_factor=_safe_float(raw.get("min_oos_profit_factor"), 2.0),
            min_trades_per_week=_safe_float(raw.get("min_trades_per_week"), 10.0),
            min_profitable_weeks_pct=_safe_float(raw.get("min_profitable_weeks_pct"), 65.0),
            max_drawdown_pct=_safe_float(raw.get("max_drawdown_pct"), 12.0),
            max_weekly_drawdown_pct=_safe_float(raw.get("max_weekly_drawdown_pct"), 6.0),
            max_consecutive_losing_weeks=_safe_int(raw.get("max_consecutive_losing_weeks"), 3),
            max_cscv_pbo=_safe_float(raw.get("max_cscv_pbo"), 0.35),
            min_is_to_oos_pf_ratio=_safe_float(raw.get("min_is_to_oos_pf_ratio"), 0.65),
            min_dsr=_safe_float(raw.get("min_dsr"), 0.95),
            max_fdr_q=_safe_float(raw.get("max_fdr_q"), 0.05),
            min_pf_lcb_95=_safe_float(raw.get("min_pf_lcb_95"), 1.25),
            max_weekly_p_value=_safe_float(raw.get("max_weekly_p_value"), 0.01),
            min_jackknife_pf=_safe_float(raw.get("min_jackknife_pf"), 1.20),
            min_stressed_2x_pf=_safe_float(raw.get("min_stressed_2x_pf"), 1.25),
            min_plateau_pf=_safe_float(raw.get("min_plateau_pf"), 1.20),
            min_half_oos_pf=_safe_float(raw.get("min_half_oos_pf"), 1.15),
            max_single_symbol_share=_safe_float(raw.get("max_single_symbol_share"), 0.75),
            max_risk_of_ruin_prob=_safe_float(raw.get("max_risk_of_ruin_prob"), 0.01),
            max_rt_cost_ratio=_safe_float(raw.get("max_rt_cost_ratio"), 0.20),
            min_oos_weeks=_safe_int(raw.get("min_oos_weeks"), 16),
            min_oos_trades=_safe_int(raw.get("min_oos_trades"), 150),
            target_symbols=tuple(str(s).strip().upper() for s in (raw.get("target_symbols") or ()) if str(s).strip()),
            target_timeframes=(
                tuple(str(t).strip().upper() for t in tfs if str(t).strip())
                if isinstance(tfs, (list, tuple)) and tfs
                else ("M15", "H1")
            ),
            required_deliverable_extensions=tuple(
                str(e).strip().lower() for e in (raw.get("required_deliverable_extensions") or ()) if str(e).strip()
            ),
            required_sections=tuple(str(s).strip() for s in (raw.get("required_sections") or ()) if str(s).strip()),
            min_verified_sources=max(0, _safe_int(raw.get("min_verified_sources"), 0)),
            required_checks=tuple(str(c).strip() for c in (raw.get("required_checks") or ()) if str(c).strip()),
            verification_commands=tuple(
                str(c).strip() for c in (raw.get("verification_commands") or ()) if str(c).strip()
            ),
            contract_items=cls._normalize_contract_items(raw.get("contract_items")),
            workspace_root=str(raw.get("workspace_root") or "").strip(),
            require_independent_evaluator=req_eval,
        )


@dataclass
class MissionRecord:
    """Durable top-level mission row persisted in missions.db."""

    mission_id: str
    goal: str
    goal_hash: str
    archetype: MissionArchetype
    status: MissionStatus
    origin_channel: str
    origin_chat_id: str
    criteria: MissionAcceptanceCriteria = field(default_factory=MissionAcceptanceCriteria)
    budget: MissionBudgetPolicy = field(default_factory=MissionBudgetPolicy)
    current_wave: int = 0
    no_improvement_waves: int = 0
    total_exploration_trials: int = 0
    holdout_audit_count: int = 0
    best_score: float = 0.0
    paid_cost_usd: float = 0.0
    free_tier_tokens: int = 0
    winning_profile_id: str | None = None
    deliverable_paths: list[str] = field(default_factory=list)
    summary_text: str = ""
    last_error: str | None = None
    created_at: str = field(default_factory=_iso_now)
    updated_at: str = field(default_factory=_iso_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "goal": self.goal,
            "goal_hash": self.goal_hash,
            "archetype": self.archetype.value,
            "status": self.status.value,
            "origin_channel": self.origin_channel,
            "origin_chat_id": self.origin_chat_id,
            "criteria": self.criteria.to_dict(),
            "budget": self.budget.to_dict(),
            "current_wave": self.current_wave,
            "no_improvement_waves": self.no_improvement_waves,
            "total_exploration_trials": self.total_exploration_trials,
            "holdout_audit_count": self.holdout_audit_count,
            "best_score": self.best_score,
            "paid_cost_usd": self.paid_cost_usd,
            "free_tier_tokens": self.free_tier_tokens,
            "winning_profile_id": self.winning_profile_id,
            "deliverable_paths": list(self.deliverable_paths),
            "summary_text": self.summary_text,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class MissionWaveRecord:
    """Checkpoint record for one completed or timed-out mission wave."""

    mission_id: str
    wave_number: int
    status: str
    summary: str
    best_score_after: float = 0.0
    trials_added: int = 0
    paid_cost_usd: float = 0.0
    free_tier_tokens: int = 0
    elapsed_seconds: float = 0.0
    started_at: str = field(default_factory=_iso_now)
    finished_at: str = field(default_factory=_iso_now)
    evaluation_json: dict[str, Any] = field(default_factory=dict)
    snapshot_id: str | None = None


@dataclass
class ExperimentTrialRecord:
    """Immutable audit record for one Stage-1 exploration or Stage-2 holdout trial."""

    mission_id: str
    wave_number: int
    param_hash: str
    stage: str  # "explore" | "sealed_holdout"
    strategy_ids: list[str]
    symbols: list[str]
    timeframe: str
    score: float
    is_pf: float = 0.0
    val_pf: float = 0.0
    oos_pf: float | None = None
    trades_per_week: float = 0.0
    profitable_weeks_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    per_trade_sr: float = 0.0
    weekly_p_value: float = 1.0
    passed_gate: bool = False
    failure_reasons: list[str] = field(default_factory=list)
    metrics_json: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_iso_now)


@dataclass
class MissionSteeringEvent:
    """Operator steering directive injected mid-mission."""

    event_id: int
    mission_id: str
    instruction: str
    actor: str
    consumed: bool = False
    created_at: str = field(default_factory=_iso_now)


@dataclass
class MissionApprovalRecord:
    """Durable cross-channel HITL approval record surviving daemon restarts."""

    approval_id: str
    mission_id: str
    action_type: str  # "activate_strategy_profile" | "rollback_strategy_profile"
    profile_id: str
    target_mode: str  # "PAPER" | "LIVE"
    status: str  # "PENDING" | "APPROVED" | "REJECTED" | "EXPIRED"
    payload: dict[str, Any] = field(default_factory=dict)
    hmac_signature: str = ""
    resolved_by: str | None = None
    resolution_note: str | None = None
    created_at: str = field(default_factory=_iso_now)
    resolved_at: str | None = None


@runtime_checkable
class MissionStorePort(Protocol):
    """Domain persistence protocol for autonomous missions (implemented by SQLite WAL repo)."""

    async def create_mission(self, record: MissionRecord) -> MissionRecord: ...

    async def get_mission(self, mission_id: str) -> MissionRecord | None: ...

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None: ...

    async def list_missions(
        self,
        *,
        statuses: Sequence[MissionStatus] | None = None,
        limit: int = 25,
    ) -> list[MissionRecord]: ...

    async def list_recoverable_missions(self) -> list[MissionRecord]: ...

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
    ) -> MissionRecord | None: ...

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
    ) -> MissionRecord | None: ...

    async def record_wave(self, wave: MissionWaveRecord) -> None: ...

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[MissionWaveRecord]: ...

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]: ...

    async def list_experiments(
        self,
        mission_id: str,
        *,
        stage: str | None = None,
        limit: int = 50,
    ) -> list[ExperimentTrialRecord]: ...

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[ExperimentTrialRecord]: ...

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]: ...

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int: ...

    async def pop_pending_steering_events(self, mission_id: str) -> list[MissionSteeringEvent]: ...

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord: ...

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None: ...

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]: ...

    async def resolve_approval(
        self,
        approval_id: str,
        *,
        status: str,
        resolved_by: str,
        resolution_note: str = "",
    ) -> MissionApprovalRecord | None: ...


__all__ = [
    "ACTIVE_MISSION_STATUSES",
    "ExperimentTrialRecord",
    "MissionAcceptanceCriteria",
    "MissionApprovalRecord",
    "MissionArchetype",
    "MissionBudgetPolicy",
    "MissionRecord",
    "MissionStatus",
    "MissionSteeringEvent",
    "MissionStorePort",
    "MissionWaveRecord",
    "RECOVERABLE_MISSION_STATUSES",
    "compute_goal_hash",
]
