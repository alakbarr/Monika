"""Shared SignalArbitrator constants and edge_registry isolation guard."""

from __future__ import annotations

import logging
from typing import Any, Mapping

from monika.application.analysis.arbitration.arbitration_weights import ArbitrationResult
from monika.core.risk.sleeve_policy import CORE_QUANT_ISOLATED_STRATEGIES, SLEEVE_POLICIES, get_sleeve_policy

logger = logging.getLogger("TradingAgent.SignalArbitrator")

_PANIC_DIP_CHOP_EXEMPT: frozenset[str] = frozenset(
    sid for sid, pol in SLEEVE_POLICIES.items() if pol.prompt_pack_id == "equity_mr"
)

_COUNCIL_ISOLATED_SOURCES: frozenset[str] = frozenset({"macro_regime_council", "llm_stage2"})


def should_isolate_quant_from_council(
    *,
    decision_mode: str,
    quant_strat_id: str,
    llm_decision: Mapping[str, Any] | None,
) -> bool:
    """Return True when a deterministic quant signal must be isolated from council/stage2 LLM noise."""
    if llm_decision is None:
        return False
    l_dir = str(llm_decision.get("decision") or "wait").strip().lower()
    if decision_mode == "quant_profile":
        return (
            l_dir == "wait"
            or str(llm_decision.get("decision_source") or "").strip().lower() in _COUNCIL_ISOLATED_SOURCES
        )
    src = str(llm_decision.get("decision_source") or "").strip().lower()
    norm_id = quant_strat_id.strip().lower()
    pol = get_sleeve_policy(norm_id)
    is_isolated = norm_id in CORE_QUANT_ISOLATED_STRATEGIES or (pol is not None and pol.is_isolated_core)
    return src in _COUNCIL_ISOLATED_SOURCES and is_isolated


def evaluate_isolated_quant_safety(
    *,
    symbol: str,
    quant_strat_id: str,
    q_meta: Mapping[str, Any],
    vix_level: float,
    quarantined_ids: frozenset[str] | set[str],
    isolating_council: bool = True,
    is_paper: bool = False,
) -> ArbitrationResult | None:
    """Enforce mandatory safety gates (quarantine, incubation; plus VIX>=35 & decay when isolating council)."""
    if isolating_council and vix_level >= 35.0:
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="defensive_override",
            arbitration_reason=f"Arbitrator suppressed isolated quant signal: extreme VIX={vix_level:.1f} >= 35.0.",
            meta={"strategy_id": quant_strat_id, "vix_level": vix_level},
        )
    if quant_strat_id in quarantined_ids or bool(q_meta.get("is_quarantined", False)):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="quarantine_suppression",
            arbitration_reason=f"Quant strategy {quant_strat_id} is quarantined due to empirical negative expectancy.",
            meta={"strategy_id": quant_strat_id},
        )
    if bool(q_meta.get("is_incubating", False)):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="incubation_gate",
            arbitration_reason=f"Quant strategy {quant_strat_id} is incubating (not live-ready) — standalone execution blocked.",
            meta={"strategy_id": quant_strat_id, "is_incubating": True},
        )
    if not isolating_council:
        return None
    try:
        from monika.application.analysis.strategies.decay_monitor import (
            get_strategy_decay_monitor,
            safe_call_decay,
        )

        decay_mon = get_strategy_decay_monitor()
        if not safe_call_decay(decay_mon.is_tradeable, quant_strat_id, is_paper=is_paper):
            return ArbitrationResult(
                symbol=symbol,
                decision="avoid",
                confidence=0.0,
                risk_multiplier=0.0,
                selected_source="decay_quarantine",
                arbitration_reason=f"Quant strategy {quant_strat_id} is quarantined/decayed by StrategyDecayMonitor.",
                meta={"quarantined_strategy": quant_strat_id},
            )
    except Exception as dec_err:
        logger.debug("[%s] Decay monitor check in isolated quant guard non-fatal: %s", symbol, dec_err)
    return None


__all__ = [
    "_PANIC_DIP_CHOP_EXEMPT",
    "evaluate_isolated_quant_safety",
    "should_isolate_quant_from_council",
]
