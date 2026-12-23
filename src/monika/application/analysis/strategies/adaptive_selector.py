"""2-Stage Adaptive Runtime Selector, BUY-vs-SELL Conflict Arbitration & Graceful Drain Policy."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Literal

from monika.application.analysis.strategies.catalog_store import (
    CatalogEntry,
    CatalogLifecycleState,
    compute_abs_return_corr,
)
from monika.domain.risk.umre_regime import AssetRegime, MacroStressState, UmreSnapshot, compute_2layer_regime_weight


@dataclass(frozen=True, slots=True)
class RosterSelection:
    """Selected strategy entry with its computed 2-layer regime weight."""

    entry: CatalogEntry
    regime_weight: float
    weight_reason: str


@dataclass(frozen=True, slots=True)
class CandidateTradeSignal:
    """Directional signal emitted by an active roster strategy for a single symbol."""

    strategy_id: str
    symbol: str
    direction: Literal["BUY", "SELL"]
    weighted_conviction: float


@dataclass(frozen=True, slots=True)
class ConflictArbitrationResult:
    """Deterministic outcome of BUY-vs-SELL arbitration on a single symbol (0 self-hedging)."""

    winner: CandidateTradeSignal | None
    action: Literal["EXECUTE", "CANCEL_CONFLICT", "NO_SIGNAL"]
    reason: str


@dataclass(frozen=True, slots=True)
class GracefulDrainAction:
    """Deterministic position-drain action on regime flip (0 panic market close, 0 orphan)."""

    allow_new_entries: bool
    move_sl_to_breakeven: bool
    trail_multiplier: float
    reason: str


def materialize_orthogonal_roster(
    catalog: Sequence[CatalogEntry],
    snapshot: UmreSnapshot,
    *,
    top_k: int = 12,
    max_pair_corr: float = 0.40,
    min_crisis_hedges: int = 2,
    timesfm_vol_ratio: float = 1.0,
) -> list[RosterSelection]:
    """Stage 1: Materialize Top-K orthogonal active strategies on bar/regime transition."""
    scored: list[RosterSelection] = []
    for entry in catalog:
        if entry.state not in (CatalogLifecycleState.ACTIVE_TIER1, CatalogLifecycleState.PROBATION_HALF):
            continue
        cell_n, cell_raw = entry.regime_cells.get(snapshot.asset_regime, (0, 0.0))
        w, reason = compute_2layer_regime_weight(
            asset_regime=snapshot.asset_regime,
            macro_stress=snapshot.macro_stress,
            cell_n=cell_n,
            cell_raw_weight=cell_raw,
            global_weight=entry.global_weight,
            crisis_hedge=entry.crisis_hedge,
            timesfm_vol_ratio=timesfm_vol_ratio,
        )
        if entry.state == CatalogLifecycleState.PROBATION_HALF:
            w = round(w * 0.50, 4)
        if w > 0.0:
            scored.append(RosterSelection(entry=entry, regime_weight=w, weight_reason=reason))

    scored.sort(key=lambda s: (s.regime_weight * s.entry.pf_2x, s.entry.dsr), reverse=True)

    selected: list[RosterSelection] = []

    def _is_orthogonal(cand: RosterSelection) -> bool:
        return all(
            compute_abs_return_corr(cand.entry.return_vector, existing.entry.return_vector) <= max_pair_corr
            for existing in selected
        )

    # First guarantee up to min_crisis_hedges orthogonal crisis-hedge strategies
    for cand in scored:
        if len(selected) >= min(min_crisis_hedges, top_k):
            break
        if cand.entry.crisis_hedge and _is_orthogonal(cand):
            selected.append(cand)

    # Fill remaining slots up to top_k with highest-scoring orthogonal strategies
    chosen_ids = {s.entry.strategy_id for s in selected}
    for cand in scored:
        if len(selected) >= top_k:
            break
        if cand.entry.strategy_id in chosen_ids:
            continue
        if _is_orthogonal(cand):
            selected.append(cand)
            chosen_ids.add(cand.entry.strategy_id)

    return selected


def arbitrate_symbol_signals(
    signals: Sequence[CandidateTradeSignal],
    *,
    dominance_gap: float = 0.15,
) -> ConflictArbitrationResult:
    """Stage 2: Resolve BUY-vs-SELL conflicts on the same symbol (gap < 15% cancels both; 0 self-hedging)."""
    valid = [s for s in signals if math.isfinite(s.weighted_conviction) and s.weighted_conviction > 0.0]
    if not valid:
        return ConflictArbitrationResult(winner=None, action="NO_SIGNAL", reason="no_valid_signals")

    buys = [s for s in valid if s.direction == "BUY"]
    sells = [s for s in valid if s.direction == "SELL"]
    if not sells:
        best_buy = max(buys, key=lambda s: s.weighted_conviction)
        return ConflictArbitrationResult(winner=best_buy, action="EXECUTE", reason="unanimous_buy")
    if not buys:
        best_sell = max(sells, key=lambda s: s.weighted_conviction)
        return ConflictArbitrationResult(winner=best_sell, action="EXECUTE", reason="unanimous_sell")

    best_buy = max(buys, key=lambda s: s.weighted_conviction)
    best_sell = max(sells, key=lambda s: s.weighted_conviction)
    total = best_buy.weighted_conviction + best_sell.weighted_conviction
    gap = abs(best_buy.weighted_conviction - best_sell.weighted_conviction) / total
    if gap < dominance_gap:
        return ConflictArbitrationResult(
            winner=None,
            action="CANCEL_CONFLICT",
            reason=f"conflict_canceled(gap={gap:.3f}<{dominance_gap:.2f})",
        )
    winner = best_buy if best_buy.weighted_conviction > best_sell.weighted_conviction else best_sell
    return ConflictArbitrationResult(
        winner=winner,
        action="EXECUTE",
        reason=f"conflict_resolved({winner.direction},gap={gap:.3f})",
    )


def evaluate_graceful_drain(
    *,
    position_r: float,
    asset_regime: AssetRegime,
    macro_stress: MacroStressState,
    regime_is_toxic: bool,
) -> GracefulDrainAction:
    """Compute non-panic graceful drain policy when an active strategy becomes deactivated/toxic."""
    if not regime_is_toxic and macro_stress != "DEGRADED_DEFENSIVE":
        return GracefulDrainAction(
            allow_new_entries=True,
            move_sl_to_breakeven=False,
            trail_multiplier=1.0,
            reason="regime_healthy",
        )
    r_val = float(position_r) if math.isfinite(position_r) else 0.0
    move_be = r_val >= 0.80
    extreme = asset_regime in ("VOL_SHOCK", "CRISIS_LIQUIDATION") or macro_stress in ("CRISIS", "DEGRADED_DEFENSIVE")
    trail_mult = 0.75 if extreme else 1.0
    return GracefulDrainAction(
        allow_new_entries=False,
        move_sl_to_breakeven=move_be,
        trail_multiplier=trail_mult,
        reason=f"graceful_drain(be={move_be},trail={trail_mult})",
    )
