"""Pure phase helpers shared by _edge_strategy_evaluators and EdgeStrategyRunner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from monika.application.analysis.strategies.base_strategy import EdgeSignal

US_EQ_LONG_IDS: frozenset[str] = frozenset({"connors_rsi2_equity", "equity_intraday_gap_fade"})
US_EQ_SHORT_IDS: frozenset[str] = frozenset({"equity_gap_fade_bear_short"})


def resolve_signal_regime(
    leg_meta: Mapping[str, Any] | None,
    regime_dict: Mapping[str, Any] | None,
) -> str:
    """Resolve canonical regime label from leg metadata, falling back to runner regime_dict then UNKNOWN."""
    raw_leg = leg_meta.get("regime") if isinstance(leg_meta, Mapping) else None
    if isinstance(raw_leg, str) and raw_leg.strip():
        return raw_leg.strip()
    raw_ctx = regime_dict.get("regime") if isinstance(regime_dict, Mapping) else None
    if isinstance(raw_ctx, str) and raw_ctx.strip():
        return raw_ctx.strip()
    return "UNKNOWN"


def attach_signal_regime(
    leg_meta: dict[str, Any] | None,
    regime_dict: Mapping[str, Any] | None,
) -> str:
    """Ensure ``leg_meta['regime']`` is populated when missing and return the resolved regime string."""
    regime_label = resolve_signal_regime(leg_meta, regime_dict)
    if isinstance(leg_meta, dict) and not (isinstance(leg_meta.get("regime"), str) and leg_meta["regime"].strip()):
        leg_meta["regime"] = regime_label
    return regime_label


def partition_us_equity_conflicts(
    candidates: Sequence[EdgeSignal],
) -> tuple[list[EdgeSignal], list[str]]:
    """Suppress opposite-direction US equity LONG vs SHORT candidates in the same symbol batch."""
    batch_sids = {c.strategy_id for c in candidates}
    if (batch_sids & US_EQ_LONG_IDS) and (batch_sids & US_EQ_SHORT_IDS):
        filtered = [c for c in candidates if c.strategy_id not in (US_EQ_LONG_IDS | US_EQ_SHORT_IDS)]
        return filtered, sorted(batch_sids)
    return list(candidates), []


def compute_candidate_direction_weights(
    buy_candidates: Sequence[EdgeSignal],
    sell_candidates: Sequence[EdgeSignal],
    decay_mon: Any,
    *,
    monitoring_states: tuple[str, ...],
    decayed_states: tuple[str, ...],
    default_state: str,
) -> tuple[float, float, float, float]:
    """Return `(w_buy, w_sell, buy_ratio, sell_ratio)` using decay-health multipliers."""

    def _weight(sig: EdgeSignal) -> float:
        health = decay_mon.get_health(sig.strategy_id)
        state_val = str(getattr(health.state, "value", default_state)).lower()
        multiplier = 1.0
        if state_val in monitoring_states:
            multiplier = 0.8
        elif state_val in decayed_states:
            multiplier = 0.5
        return float(sig.confidence or 0.5) * multiplier

    w_buy = sum(_weight(c) for c in buy_candidates)
    w_sell = sum(_weight(c) for c in sell_candidates)
    total_w = w_buy + w_sell
    if total_w > 0.0:
        return w_buy, w_sell, w_buy / total_w, w_sell / total_w
    return w_buy, w_sell, 0.5, 0.5


def filter_orthogonal_priority_dedup(ranked: Sequence[EdgeSignal]) -> list[EdgeSignal]:
    """Enforce S1 > S5 priority and one signal per strategy_id within an orthogonal multi-sleeve batch."""
    present_sids = {c.strategy_id for c in ranked}
    filtered = (
        [c for c in ranked if c.strategy_id != "equity_intraday_gap_fade"]
        if ("connors_rsi2_equity" in present_sids and "equity_intraday_gap_fade" in present_sids)
        else list(ranked)
    )
    out: list[EdgeSignal] = []
    seen_sids: set[str] = set()
    for sig_item in filtered:
        if sig_item.strategy_id not in seen_sids:
            seen_sids.add(sig_item.strategy_id)
            out.append(sig_item)
    return out


__all__ = [
    "US_EQ_LONG_IDS",
    "US_EQ_SHORT_IDS",
    "attach_signal_regime",
    "compute_candidate_direction_weights",
    "filter_orthogonal_priority_dedup",
    "partition_us_equity_conflicts",
    "resolve_signal_regime",
]
