"""StrategyCatalogStore: 7-State Lifecycle, Persistent Welford N_trials Ledger & Clone Dedup Gate.

Composed separately from ``StrategyRegistry`` (which sits at 772/800 LOC) to respect modularity ceilings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Any

import numpy as np

from monika.core.risk.sleeve_policy import QUANT_SLEEVE_IDS


class CatalogLifecycleState(str, Enum):
    """Strict 7-state lifecycle state machine (RETIRED is immutable terminal)."""

    DRAFT = "DRAFT"
    IS_CERTIFIED = "IS_CERTIFIED"
    PAPER_INCUBATING = "PAPER_INCUBATING"
    ACTIVE_TIER1 = "ACTIVE_TIER1"
    RESERVE_TIER2 = "RESERVE_TIER2"
    PROBATION_HALF = "PROBATION_HALF"
    REMEDIATION_SANDBOX = "REMEDIATION_SANDBOX"
    RETIRED = "RETIRED"


_ALLOWED_TRANSITIONS: Mapping[CatalogLifecycleState, frozenset[CatalogLifecycleState]] = {
    CatalogLifecycleState.DRAFT: frozenset({CatalogLifecycleState.IS_CERTIFIED, CatalogLifecycleState.RETIRED}),
    CatalogLifecycleState.IS_CERTIFIED: frozenset(
        {CatalogLifecycleState.PAPER_INCUBATING, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.PAPER_INCUBATING: frozenset(
        {CatalogLifecycleState.ACTIVE_TIER1, CatalogLifecycleState.RESERVE_TIER2, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.ACTIVE_TIER1: frozenset(
        {CatalogLifecycleState.RESERVE_TIER2, CatalogLifecycleState.PROBATION_HALF, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.RESERVE_TIER2: frozenset(
        {CatalogLifecycleState.ACTIVE_TIER1, CatalogLifecycleState.PROBATION_HALF, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.PROBATION_HALF: frozenset(
        {CatalogLifecycleState.ACTIVE_TIER1, CatalogLifecycleState.REMEDIATION_SANDBOX, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.REMEDIATION_SANDBOX: frozenset(
        {CatalogLifecycleState.PAPER_INCUBATING, CatalogLifecycleState.RETIRED}
    ),
    CatalogLifecycleState.RETIRED: frozenset(),
}


def can_transition_state(src: CatalogLifecycleState, dst: CatalogLifecycleState) -> bool:
    """Return True iff transitioning ``src -> dst`` is permitted by the 7-state lifecycle machine."""
    return dst in _ALLOWED_TRANSITIONS.get(src, frozenset())


@dataclass
class TrialLedgerState:
    """Online Welford cross-trial Sharpe Ratio variance ledger (prevents data-snooping amnesia)."""

    family: str
    cumulative_trials: int = 0
    sr_mean: float = 0.0
    sr_m2: float = 0.0

    def record_trial(self, trial_sr: float) -> None:
        if not math.isfinite(trial_sr):
            return
        self.cumulative_trials += 1
        delta = trial_sr - self.sr_mean
        self.sr_mean += delta / float(self.cumulative_trials)
        delta2 = trial_sr - self.sr_mean
        self.sr_m2 += delta * delta2

    def empirical_sr_std(self, *, floor: float = 0.04) -> float:
        if self.cumulative_trials < 2:
            return floor
        var = max(0.0, self.sr_m2 / float(self.cumulative_trials - 1))
        return max(floor, math.sqrt(var))


@dataclass(frozen=True, slots=True)
class PaperIncubationTelemetry:
    """Paper-incubation parity metrics required before ACTIVE_TIER1 / RESERVE_TIER2 promotion."""

    paper_trades: int
    incubation_days: int
    realized_slippage_bps: float
    assumed_slippage_bps: float
    paper_pf: float
    runtime_errors: int


def evaluate_paper_promotion_gate(
    strategy_id: str,
    telemetry: PaperIncubationTelemetry,
) -> tuple[bool, str]:
    """Enforce PAPER_INCUBATING quantitative parity gate (FR-5.3 exempts Core HF9 from deadlock)."""
    if strategy_id in QUANT_SLEEVE_IDS:
        return True, "core_hf9_fr53_exempt"
    if telemetry.runtime_errors > 0:
        return False, f"paper_runtime_errors={telemetry.runtime_errors}"
    if telemetry.paper_trades < 15 and telemetry.incubation_days < 30:
        return False, f"insufficient_incubation(trades={telemetry.paper_trades}/15,days={telemetry.incubation_days}/30)"
    if (
        not math.isfinite(telemetry.realized_slippage_bps)
        or not math.isfinite(telemetry.assumed_slippage_bps)
        or telemetry.assumed_slippage_bps <= 0.0
    ):
        return False, "invalid_slippage_telemetry_fail_closed"
    if telemetry.realized_slippage_bps > (1.50 * telemetry.assumed_slippage_bps):
        return (
            False,
            f"slippage_breach({telemetry.realized_slippage_bps:.2f}>{1.50 * telemetry.assumed_slippage_bps:.2f}bps)",
        )
    if not math.isfinite(telemetry.paper_pf) or telemetry.paper_pf < 0.90:
        return False, f"paper_pf_below_floor({telemetry.paper_pf:.2f}<0.90)"
    return True, "paper_parity_passed"


@dataclass
class CatalogEntry:
    """In-memory / DB-backed strategy catalog record."""

    strategy_id: str
    family: str
    state: CatalogLifecycleState
    dsr: float
    pf_2x: float
    crisis_hedge: bool = False
    payoff_profile: str = "HIGH_SKEW_TREND"
    return_vector: tuple[float, ...] = ()
    regime_cells: dict[str, tuple[int, float]] = field(default_factory=dict)
    global_weight: float = 1.0


def compute_abs_return_corr(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute absolute Pearson correlation between two aligned return vectors (fail-closed 0.0 if too short)."""
    n = min(len(vec_a), len(vec_b))
    if n < 5:
        return 0.0
    a = np.asarray(vec_a[:n], dtype=np.float64)
    b = np.asarray(vec_b[:n], dtype=np.float64)
    mask = np.isfinite(a) & np.isfinite(b)
    a, b = a[mask], b[mask]
    if a.size < 5:
        return 0.0
    sa, sb = float(np.std(a)), float(np.std(b))
    if sa <= 1e-12 or sb <= 1e-12:
        return 0.0
    corr = float(np.corrcoef(a, b)[0, 1])
    return abs(corr) if math.isfinite(corr) else 0.0


class StrategyCatalogStore:
    """Composed SSOT store managing catalog entries, Welford N_trials ledgers, and |corr|>0.75 clone dedup."""

    def __init__(self, *, clone_corr_threshold: float = 0.75) -> None:
        self._clone_corr_threshold = float(clone_corr_threshold)
        self._entries: dict[str, CatalogEntry] = {}
        self._ledgers: dict[str, TrialLedgerState] = {}

    def record_discovery_trial(self, family: str, trial_sr: float) -> TrialLedgerState:
        ledger = self._ledgers.setdefault(family, TrialLedgerState(family=family))
        ledger.record_trial(trial_sr)
        return ledger

    def get_ledger(self, family: str) -> TrialLedgerState:
        return self._ledgers.setdefault(family, TrialLedgerState(family=family))

    def register_certified_candidate(self, candidate: CatalogEntry) -> tuple[bool, str]:
        """Insert candidate with |corr|>0.75 clone deduplication (strictly superior PF_2x replaces clone)."""
        for existing_id, existing in list(self._entries.items()):
            if existing.state == CatalogLifecycleState.RETIRED:
                continue
            corr = compute_abs_return_corr(candidate.return_vector, existing.return_vector)
            if corr > self._clone_corr_threshold:
                if candidate.pf_2x > existing.pf_2x * 1.05:
                    existing.state = CatalogLifecycleState.RETIRED
                    self._entries[candidate.strategy_id] = candidate
                    return True, f"replaced_clone({existing_id},corr={corr:.2f})"
                return False, f"clone_rejected({existing_id},corr={corr:.2f})"
        self._entries[candidate.strategy_id] = candidate
        return True, "registered_unique"

    def transition(self, strategy_id: str, target_state: CatalogLifecycleState) -> tuple[bool, str]:
        entry = self._entries.get(strategy_id)
        if entry is None:
            return False, f"unknown_strategy({strategy_id})"
        if not can_transition_state(entry.state, target_state):
            return False, f"illegal_transition({entry.state.value}->{target_state.value})"
        entry.state = target_state
        return True, f"transitioned({target_state.value})"

    def promote_from_paper(
        self,
        strategy_id: str,
        telemetry: PaperIncubationTelemetry,
        *,
        target_tier: CatalogLifecycleState = CatalogLifecycleState.ACTIVE_TIER1,
    ) -> tuple[bool, str]:
        entry = self._entries.get(strategy_id)
        if entry is None:
            return False, f"unknown_strategy({strategy_id})"
        if entry.state != CatalogLifecycleState.PAPER_INCUBATING:
            return False, f"not_in_paper_incubating({entry.state.value})"
        ok_gate, reason = evaluate_paper_promotion_gate(strategy_id, telemetry)
        if not ok_gate:
            return False, reason
        return self.transition(strategy_id, target_tier)

    def list_by_states(self, states: Sequence[CatalogLifecycleState]) -> list[CatalogEntry]:
        allowed = set(states)
        return [e for e in self._entries.values() if e.state in allowed]

    def get(self, strategy_id: str) -> CatalogEntry | None:
        return self._entries.get(strategy_id)

    def snapshot(self) -> dict[str, Any]:
        return {
            "total": len(self._entries),
            "by_state": {
                st.value: sum(1 for e in self._entries.values() if e.state == st) for st in CatalogLifecycleState
            },
            "ledgers": {
                fam: {"trials": lg.cumulative_trials, "sr_std": round(lg.empirical_sr_std(), 4)}
                for fam, lg in self._ledgers.items()
            },
        }

    def to_persisted_dict(self) -> dict[str, Any]:
        """Serialize full catalog entries & Welford N_trials ledgers for crash-safe DB persistence."""
        return {
            "entries": [
                {
                    "strategy_id": e.strategy_id,
                    "family": e.family,
                    "state": e.state.value,
                    "dsr": e.dsr,
                    "pf_2x": e.pf_2x,
                    "crisis_hedge": e.crisis_hedge,
                    "payoff_profile": e.payoff_profile,
                    "return_vector": list(e.return_vector),
                    "regime_cells": {k: [int(v[0]), float(v[1])] for k, v in e.regime_cells.items()},
                    "global_weight": e.global_weight,
                }
                for e in self._entries.values()
            ],
            "ledgers": {
                fam: {
                    "cumulative_trials": lg.cumulative_trials,
                    "sr_mean": lg.sr_mean,
                    "sr_m2": lg.sr_m2,
                }
                for fam, lg in self._ledgers.items()
            },
        }

    def load_persisted_dict(self, payload: Mapping[str, Any]) -> None:
        """Restore catalog entries & Welford N_trials ledgers atomically after restart."""
        raw_entries = payload.get("entries")
        if isinstance(raw_entries, list):
            for item in raw_entries:
                if not isinstance(item, Mapping):
                    continue
                sid = str(item.get("strategy_id") or "").strip()
                if not sid:
                    continue
                raw_cells = item.get("regime_cells")
                cells: dict[str, tuple[int, float]] = {}
                if isinstance(raw_cells, Mapping):
                    for rk, rv in raw_cells.items():
                        if isinstance(rv, (list, tuple)) and len(rv) >= 2:
                            cells[str(rk)] = (int(rv[0]), float(rv[1]))
                self._entries[sid] = CatalogEntry(
                    strategy_id=sid,
                    family=str(item.get("family") or "sat_trend"),
                    state=CatalogLifecycleState(str(item.get("state") or "DRAFT")),
                    dsr=float(item.get("dsr") or 0.0),
                    pf_2x=float(item.get("pf_2x") or 0.0),
                    crisis_hedge=bool(item.get("crisis_hedge", False)),
                    payoff_profile=str(item.get("payoff_profile") or "HIGH_SKEW_TREND"),
                    return_vector=tuple(float(x) for x in (item.get("return_vector") or ())),
                    regime_cells=cells,
                    global_weight=float(item.get("global_weight") or 1.0),
                )
        raw_ledgers = payload.get("ledgers")
        if isinstance(raw_ledgers, Mapping):
            for fam, ldata in raw_ledgers.items():
                if not isinstance(ldata, Mapping):
                    continue
                self._ledgers[str(fam)] = TrialLedgerState(
                    family=str(fam),
                    cumulative_trials=int(ldata.get("cumulative_trials") or 0),
                    sr_mean=float(ldata.get("sr_mean") or 0.0),
                    sr_m2=float(ldata.get("sr_m2") or 0.0),
                )
