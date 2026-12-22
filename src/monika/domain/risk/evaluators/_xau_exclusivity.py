"""Exclusive XAUUSD mutual-exclusion guard between metals_donchian_trend and london_gold_breakout."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.core.risk.sleeve_policy import SLEEVE_POLICIES
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.risk.evaluators._council_risk_helpers import (
    _extract_entry_fields,
    check_index_overlap_policy,
    classify_engine_leg,
)

XAU_EXCLUSIVE_STRATEGIES: frozenset[str] = frozenset(
    p.strategy_id for p in SLEEVE_POLICIES.values() if p.engine_leg == "quant_metals"
)
US_EQUITY_LONG_STRATEGIES: frozenset[str] = frozenset(
    p.strategy_id
    for p in SLEEVE_POLICIES.values()
    if p.engine_leg == "us_equity" and p.strategy_id != "equity_gap_fade_bear_short"
)
US_EQUITY_SHORT_STRATEGIES: frozenset[str] = frozenset({"equity_gap_fade_bear_short"})


def check_xau_metals_exclusivity(
    entries: Iterable[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    default_symbol: str = "",
) -> tuple[bool, str]:
    """Reject concurrent XAUUSD entries across metals sleeves and bidirectionally between Quant and AI Council."""
    canon_sym = canonical_symbol(symbol)
    if canon_sym != "XAUUSD":
        return True, "xau_exclusivity_na"

    req_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol)
    if req_leg not in ("quant_metals", "ai_council"):
        return True, "xau_exclusivity_non_sleeve"

    eff_default_sym = default_symbol or symbol
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry, default_symbol=eff_default_sym)
        if canonical_symbol(e_sym) != "XAUUSD":
            continue
        e_slot = resolve_effective_strategy_slot(e_strat, e_dec)
        e_leg = classify_engine_leg(e_strat, e_dec, symbol=e_sym)
        if req_leg == "quant_metals" and e_leg in ("quant_metals", "ai_council"):
            return (
                False,
                f"Exclusive XAUUSD metals conflict: {e_slot or e_leg} already holds open/pending XAUUSD "
                f"(blocking {req_slot or req_leg})",
            )
        if req_leg == "ai_council" and e_leg == "quant_metals":
            return (
                False,
                f"Exclusive XAUUSD cross-track conflict: {e_slot or e_leg} already holds open/pending XAUUSD "
                f"(blocking {req_slot or req_leg})",
            )
    return True, "xau_exclusivity_ok"


def check_us_equity_opposite_exclusivity(
    entries: Iterable[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    default_symbol: str = "",
) -> tuple[bool, str]:
    """Reject simultaneous long and short US equity sleeves on the same symbol even when allow_hedging=True."""
    req_slot = resolve_effective_strategy_slot(source_strategy_id, decision_source)
    if req_slot in US_EQUITY_LONG_STRATEGIES:
        opposing = US_EQUITY_SHORT_STRATEGIES
    elif req_slot in US_EQUITY_SHORT_STRATEGIES:
        opposing = US_EQUITY_LONG_STRATEGIES
    else:
        return True, "us_equity_exclusivity_na"

    canon_sym = canonical_symbol(symbol)
    eff_default_sym = default_symbol or symbol
    for entry in entries:
        e_sym, e_strat, e_dec = _extract_entry_fields(entry, default_symbol=eff_default_sym)
        if canonical_symbol(e_sym) != canon_sym:
            continue
        e_slot = resolve_effective_strategy_slot(e_strat, e_dec)
        if e_slot in opposing:
            return (
                False,
                f"Exclusive US equity opposite-direction conflict on {canon_sym}: "
                f"{e_slot} already open/pending (blocking {req_slot})",
            )
    return True, "us_equity_exclusivity_ok"


def check_overlap_and_xau_exclusivity(
    entries: list[Any],
    *,
    symbol: str,
    source_strategy_id: str | None = None,
    decision_source: str | None = None,
    risk_cfg: dict[str, Any] | None = None,
    entries_already_symbol_filtered: bool = False,
) -> tuple[bool, str]:
    """Run index overlap policy, XAUUSD exclusivity, and US equity opposite-direction exclusivity."""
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
    ok_xau, reason_xau = check_xau_metals_exclusivity(
        entries,
        symbol=symbol,
        source_strategy_id=source_strategy_id,
        decision_source=decision_source,
        default_symbol=symbol if entries_already_symbol_filtered else "",
    )
    if not ok_xau:
        return False, reason_xau
    return check_us_equity_opposite_exclusivity(
        entries,
        symbol=symbol,
        source_strategy_id=source_strategy_id,
        decision_source=decision_source,
        default_symbol=symbol if entries_already_symbol_filtered else "",
    )


__all__ = [
    "US_EQUITY_LONG_STRATEGIES",
    "US_EQUITY_SHORT_STRATEGIES",
    "XAU_EXCLUSIVE_STRATEGIES",
    "check_overlap_and_xau_exclusivity",
    "check_us_equity_opposite_exclusivity",
    "check_xau_metals_exclusivity",
]
