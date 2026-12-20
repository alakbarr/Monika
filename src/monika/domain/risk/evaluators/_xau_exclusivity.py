"""Exclusive XAUUSD mutual-exclusion guard between metals_donchian_trend and london_gold_breakout."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.risk.evaluators._council_risk_helpers import _extract_entry_fields, check_index_overlap_policy

XAU_EXCLUSIVE_STRATEGIES: frozenset[str] = frozenset(
    {
        "metals_donchian_trend",
        "london_gold_breakout",
    }
)


def check_xau_metals_exclusivity(
    entries: Iterable[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    default_symbol: str = "",
) -> tuple[bool, str]:
    """Reject concurrent XAUUSD entries across metals_donchian_trend and london_gold_breakout."""
    canon_sym = canonical_symbol(symbol)
    if canon_sym != "XAUUSD":
        return True, "xau_exclusivity_na"

    req_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    if req_slot not in XAU_EXCLUSIVE_STRATEGIES:
        return True, "xau_exclusivity_non_sleeve"

    eff_default_sym = default_symbol or symbol
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry, default_symbol=eff_default_sym)
        if canonical_symbol(e_sym) != "XAUUSD":
            continue
        e_slot = resolve_effective_strategy_slot(e_strat, e_dec)
        if e_slot in XAU_EXCLUSIVE_STRATEGIES:
            return (
                False,
                f"Exclusive XAUUSD metals sleeve conflict: {e_slot} already holds open/pending XAUUSD (blocking {req_slot})",
            )
    return True, "xau_exclusivity_ok"


def check_overlap_and_xau_exclusivity(
    entries: list[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    risk_cfg: dict[str, Any] | None = None,
    entries_already_symbol_filtered: bool = False,
) -> tuple[bool, str]:
    """Run index overlap policy followed by exclusive XAUUSD metals sleeve guard."""
    ok_ov, reason_ov = check_index_overlap_policy(
        entries,
        symbol=symbol,
        source_strategy_id=source_strategy_id,
        decision_source=decision_source,
        risk_cfg=risk_cfg,
        entries_already_symbol_filtered=entries_already_symbol_filtered,
    )
    if not ok_ov:
        return False, reason_ov
    return check_xau_metals_exclusivity(
        entries,
        symbol=symbol,
        source_strategy_id=source_strategy_id,
        decision_source=decision_source,
        default_symbol=symbol if entries_already_symbol_filtered else "",
    )


__all__ = ["XAU_EXCLUSIVE_STRATEGIES", "check_overlap_and_xau_exclusivity", "check_xau_metals_exclusivity"]
