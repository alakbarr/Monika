"""Conflict-resolution logic for SignalArbitrator when Quant and LLM diverge."""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator


from monika.application.analysis.arbitration._arbitration_constants import _PANIC_DIP_CHOP_EXEMPT
from monika.application.analysis.arbitration.arbitration_weights import ArbitrationResult
from monika.core.risk.sleeve_policy import CORE_QUANT_ISOLATED_STRATEGIES, get_sleeve_policy
from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe

logger = logging.getLogger("TradingAgent.SignalArbitrator")


async def _lookup_timesfm_skew_for_conflict(
    settings: dict[str, Any],
    session: Any,
    symbol: str,
    quant_strat_id: str,
    raw_skew: Any,
) -> float:
    if raw_skew is None and session:
        try:
            from monika.domain.ports.runtime_ports import get_timesfm_engine

            TimesFMEngine = get_timesfm_engine()
            if TimesFMEngine is not None:
                tfm_engine = TimesFMEngine(settings)
                tfm_tf = resolve_timesfm_timeframe(quant_strat_id)
                tfm_max_age = 18.0 if tfm_tf == "D1" else 8.0
                tfm_fc = await tfm_engine.get_latest_forecast(
                    session, symbol, timeframe=tfm_tf, max_age_hours=tfm_max_age
                )
                if tfm_fc and not tfm_fc.get("is_fallback", False):
                    raw_skew = tfm_fc.get("quantile_skew", 0.0)
        except Exception as tfm_err:
            logger.debug(f"[{symbol}] TimesFM lookup in arbitrator failed (non-fatal): {tfm_err}")
    if raw_skew is not None:
        try:
            f_skew = float(raw_skew)
            if math.isfinite(f_skew):
                return f_skew
        except ValueError, TypeError:
            return 0.0
    return 0.0


async def _arbitration_conflicts__resolve_signal_conflict(
    self: "SignalArbitrator",
    *,
    session: Any,
    symbol: str,
    quant_signal: Any,
    quant_strat_id: str,
    q_dir: str,
    q_conf: float,
    l_dir: str,
    l_conf: float,
    l_calibrated: float,
    w_q: float,
    w_l: float,
    vix_level: float,
    vix_defensive_thresh: float,
    market_regime: str,
    q_pretrade_profile: Optional[str],
    regime_info: Any,
    llm_decision: Optional[Dict[str, Any]],
    min_q_trend_override: float,
    quant_priority_risk_mult: float,
    _get_q: Any,
    kwargs: Dict[str, Any],
) -> ArbitrationResult:
    """Resolve directional conflict between quantitative strategy and LLM decision."""
    llm_decision = llm_decision or {}
    # 1. High VIX / Defensive Override (only on extreme VIX or explicit avoid)
    if vix_level >= 35.0 or (vix_level > vix_defensive_thresh and l_dir == "avoid"):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="defensive_override",
            arbitration_reason=f"Arbitrator suppressed signal: Defensive stance during elevated uncertainty (VIX={vix_level:.1f}, LLM={l_dir}).",
            meta={"quant_signal": q_dir, "llm_signal": l_dir},
        )

    # 2. Multi-Regime Strategy Precedence
    is_trending_regime = market_regime in (
        "strong_trend",
        "trend",
        "trending_bullish",
        "trending_bearish",
        "breakout_expansion",
    )
    is_ranging_regime = market_regime in (
        "ranging",
        "range",
        "mean_reverting",
        "choppy",
        "weak_trend",
        "squeeze_consolidation",
    )
    strat_id = quant_strat_id.lower()
    q_tags = set(
        getattr(quant_signal, "tags", []) or (quant_signal.get("tags", []) if isinstance(quant_signal, dict) else [])
    )
    q_tags_lower = {str(t).lower() for t in q_tags}

    is_trend_strat = any(k in strat_id for k in ["donchian", "trend", "breakout", "momentum", "expansion"]) or any(
        t in q_tags_lower
        for t in ["trend", "breakout", "momentum", "expansion", "donchian_breakout", "volume_expansion"]
    )
    is_mean_rev_strat = any(k in strat_id for k in ["reversion", "bollinger", "range", "oscillator", "rsi"]) or any(
        t in q_tags_lower
        for t in ["mean_reversion", "atr_exhaustion", "reversal", "bullish_reversal", "bearish_reversal"]
    )

    q_meta_dict = quant_signal.get("meta", {}) if isinstance(quant_signal, dict) else getattr(quant_signal, "meta", {})
    is_trend_aligned_pullback = bool(isinstance(q_meta_dict, dict) and q_meta_dict.get("trend_aligned_pullback"))

    # 2. Defensive: Counter-trend mean reversion in a strong trending regime is STRICTLY PROHIBITED
    if is_trending_regime and is_mean_rev_strat and not is_trend_aligned_pullback:
        logger.warning(
            f"[{symbol}] Suppressing counter-trend mean-reversion strategy {quant_strat_id} "
            f"during strong trending regime ({market_regime}). LLM decision was {l_dir}."
        )
        return ArbitrationResult(
            symbol=symbol,
            decision="wait",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="regime_protection",
            arbitration_reason=f"Arbitrator suppressed {quant_strat_id}: Counter-trend mean reversion is prohibited during {market_regime}.",
            meta={"quant_signal": q_dir, "llm_signal": l_dir, "market_regime": market_regime},
        )

    # 3. TimesFM 3.0 Statistical Arbiter Check & Skew Lookup
    tfm_skew = await _lookup_timesfm_skew_for_conflict(
        self.settings, session, symbol, quant_strat_id, kwargs.get("timesfm_skew")
    )

    tfm_confirms = (q_dir == "buy" and tfm_skew >= 0.20) or (q_dir == "sell" and tfm_skew <= -0.20)
    tfm_opposes = (q_dir == "buy" and tfm_skew < -0.15) or (q_dir == "sell" and tfm_skew > 0.15)

    # If TimesFM strongly opposes Quant, suppress to avoid false breakout
    if (q_dir == "buy" and tfm_skew < -0.30) or (q_dir == "sell" and tfm_skew > 0.30):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="statistical_suppression",
            arbitration_reason=f"Arbitrator suppressed signal: Quant {q_dir.upper()} contradicted by TimesFM statistical skew ({tfm_skew:.2f}) and LLM {l_dir}.",
            meta={"quant_signal": q_dir, "tfm_skew": tfm_skew, "llm_signal": l_dir},
        )

    # 3. Strategy Health & Incubation Gate (Decay Monitor)
    q_meta = quant_signal.get("meta", {}) if isinstance(quant_signal, dict) else getattr(quant_signal, "meta", {})
    _explicit_incubating = bool(q_meta.get("is_incubating", False)) if isinstance(q_meta, dict) else False
    if not _explicit_incubating and "incubating" in quant_strat_id.lower():
        _explicit_incubating = True
    is_incubating = _explicit_incubating

    q_norm_id = quant_strat_id.strip().lower()
    q_policy = get_sleeve_policy(q_norm_id)
    is_orthogonal_core = (
        q_pretrade_profile in ("equity_d1_mr", "index_d1_ibs", "metals_m15_brk", "metals_h4_don20", "london_gold_brk")
        or (isinstance(q_meta, dict) and bool(q_meta.get("macro_gate_exempt")))
        or q_norm_id in CORE_QUANT_ISOLATED_STRATEGIES
        or (q_policy is not None and q_policy.is_isolated_core)
        or q_norm_id == "asia_brk_metals"
    )
    is_validated_orthogonal = False
    if is_orthogonal_core and not _explicit_incubating:
        try:
            from monika.application.analysis.strategies.base_strategy import StrategyTier
            from monika.application.analysis.strategies.registry import StrategyRegistry
            from monika.domain.ports import get_default_evidence_store

            q_tier = StrategyRegistry.get_tier(quant_strat_id, symbol=symbol)
            if q_tier == StrategyTier.VALIDATED:
                is_validated_orthogonal = True
            elif q_tier != StrategyTier.QUARANTINED:
                ev_store = get_default_evidence_store()
                if ev_store is not None:
                    try:
                        ev_ok, _ = ev_store.is_strategy_eligible_to_trade(quant_strat_id, symbol=symbol)
                    except TypeError:
                        ev_ok, _ = ev_store.is_strategy_eligible_to_trade(quant_strat_id)
                    is_validated_orthogonal = bool(ev_ok)
        except Exception:
            is_validated_orthogonal = False

    # If strategy is incubating, it cannot override LLM wait or avoid
    if is_incubating and l_dir in ("avoid", "wait"):
        return ArbitrationResult(
            symbol=symbol,
            decision=l_dir,
            confidence=l_conf,
            risk_multiplier=0.0,
            selected_source="llm",
            arbitration_reason=f"Quant strategy {quant_strat_id} is incubating (not live-ready) — cannot override LLM {l_dir}.",
            meta={"is_incubating": True, "suppressed_quant_signal": q_dir},
        )

    try:
        from monika.application.analysis.strategies.decay_monitor import (
            get_strategy_decay_monitor,
            safe_call_decay,
        )
        from monika.core.config.trading_mode import resolve_trading_mode

        is_paper = resolve_trading_mode(getattr(self, "settings", None)).is_paper
        decay_mon = get_strategy_decay_monitor()
        is_explicitly_tracked = bool(safe_call_decay(decay_mon.is_monitored, quant_strat_id, is_paper=is_paper))
        if not safe_call_decay(decay_mon.is_tradeable, quant_strat_id, is_paper=is_paper):
            return ArbitrationResult(
                symbol=symbol,
                decision=l_dir if l_dir in ("buy", "sell", "wait", "avoid") else "avoid",
                confidence=l_conf if l_dir in ("buy", "sell") else 0.0,
                risk_multiplier=0.0,
                selected_source="decay_quarantine",
                arbitration_reason=f"Quant strategy {quant_strat_id} is quarantined/decayed by StrategyDecayMonitor.",
                meta={"quarantined_strategy": quant_strat_id},
            )
        if is_explicitly_tracked and not is_validated_orthogonal:
            if hasattr(decay_mon, "is_live_ready"):
                is_incubating = is_incubating or (
                    not safe_call_decay(decay_mon.is_live_ready, quant_strat_id, is_paper=is_paper)
                )
            else:
                strat_health = safe_call_decay(decay_mon.get_health, quant_strat_id, is_paper=is_paper)
                if not strat_health.is_incubation_passed:
                    is_incubating = True
    except Exception as dec_err:
        logger.debug(f"[{symbol}] Decay monitor check in arbitrator non-fatal: {dec_err}")

    # Re-check if decay monitor flagged strategy as incubating
    if is_incubating and l_dir in ("avoid", "wait"):
        return ArbitrationResult(
            symbol=symbol,
            decision=l_dir,
            confidence=l_conf,
            risk_multiplier=0.0,
            selected_source="llm",
            arbitration_reason=f"Quant strategy {quant_strat_id} is incubating (not live-ready) — cannot override LLM {l_dir}.",
            meta={"is_incubating": True, "suppressed_quant_signal": q_dir},
        )

    # 4a. If LLM actively rejected ("avoid"), protect active rejection from quant override
    if l_dir == "avoid" and q_dir in ("buy", "sell"):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="llm",
            arbitration_reason="LLM actively rejected asset (avoid) — quant override blocked for safety.",
            meta={"llm_signal": "avoid", "blocked_quant_signal": q_dir},
        )

    # 4b. Volatile Chop Protection: If market is in volatile chop, block quant signal when LLM is waiting/avoiding
    if self._is_volatile_chop(market_regime, regime_info) and not (
        strat_id in _PANIC_DIP_CHOP_EXEMPT and not is_incubating
    ):
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="chop_block_suppression",
            arbitration_reason=f"Arbitrator suppressed signal: Volatile chop regime detected ({market_regime}). Quant execution blocked while LLM is in {l_dir} stance.",
            meta={"quant_signal": q_dir, "llm_signal": l_dir, "market_regime": market_regime},
        )

    # 4c. Strong Trend / Breakout Regime -> Graduated Trend Quant strategy precedence
    llm_rationale = str(llm_decision.get("rationale", "") or "").lower()
    exhaustion_keywords = (
        "exhausted",
        "exhaustion",
        "session close",
        "session closed",
        "high spread",
        "spread too wide",
        "overextended",
    )
    has_llm_exhaustion = any(k in llm_rationale for k in exhaustion_keywords) or (
        "adr" in llm_rationale and any(k in llm_rationale for k in ("%", "exceed", "full", "limit", "cap", "reach"))
    )

    if (
        is_trending_regime
        and not is_incubating
        and q_conf >= min_q_trend_override
        and is_trend_strat
        and not is_mean_rev_strat
        and not has_llm_exhaustion
        and tfm_confirms
    ):
        return ArbitrationResult(
            symbol=symbol,
            decision=q_dir,
            confidence=q_conf,
            risk_multiplier=quant_priority_risk_mult,  # Caution scaling
            selected_source="quant",
            arbitration_reason=f"Quant strategy {quant_strat_id} prioritized over LLM during verified {market_regime} regime.",
            entry_price=_get_q("entry_price"),
            stop_loss=_get_q("stop_loss"),
            take_profit=_get_q("take_profit"),
            meta={"quant_precedence": True, "overridden_llm_decision": l_dir, "market_regime": market_regime},
        )

    # 4e. Ranging / Mean-Reverting Regime -> Graduated Mean Reversion Quant strategy precedence
    if (
        is_ranging_regime
        and not is_incubating
        and q_conf >= 0.70
        and is_mean_rev_strat
        and l_dir == "wait"
        and not has_llm_exhaustion
        and tfm_confirms
    ):
        return ArbitrationResult(
            symbol=symbol,
            decision=q_dir,
            confidence=q_conf,
            risk_multiplier=round(quant_priority_risk_mult * 0.9, 2),
            selected_source="quant",
            arbitration_reason=f"Mean-reversion strategy {quant_strat_id} executed in ranging regime with TimesFM confirmation while LLM is neutral.",
            entry_price=_get_q("entry_price"),
            stop_loss=_get_q("stop_loss"),
            take_profit=_get_q("take_profit"),
            meta={"quant_precedence": True, "overridden_llm_decision": l_dir, "market_regime": market_regime},
        )

    # 4f. If LLM is waiting ("wait") and Quant has active valid signal:
    if l_dir == "wait" and q_dir in ("buy", "sell"):
        can_override_wait = (
            not is_incubating
            and not has_llm_exhaustion
            and (tfm_confirms or (is_validated_orthogonal and not tfm_opposes))
        )
        if can_override_wait:
            effective_mult = min(0.90, quant_priority_risk_mult + 0.15)
            override_note = (
                f"with TimesFM directional confirmation (skew={tfm_skew:+.2f})."
                if tfm_confirms
                else f"as EvidenceStore-validated orthogonal strategy (TimesFM skew={tfm_skew:+.2f})."
            )
            return ArbitrationResult(
                symbol=symbol,
                decision=q_dir,
                confidence=q_conf,
                risk_multiplier=round(effective_mult, 2),
                selected_source="quant",
                arbitration_reason=f"Quant signal {quant_strat_id} executed while LLM is in {l_dir} {override_note}",
                entry_price=_get_q("entry_price"),
                stop_loss=_get_q("stop_loss"),
                take_profit=_get_q("take_profit"),
                meta={"quant_precedence": True, "overridden_llm_decision": l_dir, "timesfm_skew": tfm_skew},
            )
        else:
            if has_llm_exhaustion:
                reason = f"LLM wait stance preserved: LLM identified market exhaustion / high risk in rationale."
            elif tfm_opposes:
                reason = (
                    f"LLM wait stance preserved: Quant {quant_strat_id} contradicts TimesFM skew ({tfm_skew:+.2f})."
                )
            else:
                reason = f"LLM wait stance preserved: Quant {quant_strat_id} lacks TimesFM directional confirmation (|skew| >= 0.20 required, actual={tfm_skew:+.2f})."
            return ArbitrationResult(
                symbol=symbol,
                decision="wait",
                confidence=l_conf,
                risk_multiplier=0.0,
                selected_source="llm",
                arbitration_reason=reason,
                meta={
                    "preserved_llm_decision": "wait",
                    "suppressed_quant_signal": q_dir,
                    "timesfm_skew": tfm_skew,
                    "has_exhaustion": has_llm_exhaustion,
                },
            )

    # 5. Direct conflict in ranging / mixed market -> Resolve via Conviction Delta or TimesFM
    if abs(tfm_skew) >= 0.20:
        tfm_favors = "buy" if tfm_skew > 0 else "sell"
        favored_source = "quant" if q_dir == tfm_favors else ("llm" if l_dir == tfm_favors else None)
        if favored_source == "quant" and is_incubating:
            # FR-3.5: Incubating quant strategy cannot override conflicting LLM stance
            return ArbitrationResult(
                symbol=symbol,
                decision="avoid",
                confidence=0.0,
                risk_multiplier=0.0,
                selected_source="incubation_conflict_suppression",
                arbitration_reason=f"Quant strategy {quant_strat_id} is incubating — forbidden from overriding conflicting LLM {l_dir.upper()}.",
                meta={
                    "quant_signal": q_dir,
                    "llm_signal": l_dir,
                    "is_incubating": True,
                    "timesfm_skew": tfm_skew,
                },
            )
        if favored_source:
            fav_entry = _get_q("entry_price") if favored_source == "quant" else llm_decision.get("entry_price")
            fav_sl = _get_q("stop_loss") if favored_source == "quant" else llm_decision.get("stop_loss")
            fav_tp = _get_q("take_profit") if favored_source == "quant" else llm_decision.get("take_profit")
            fav_conf = q_conf if favored_source == "quant" else l_conf
            base_risk = (
                quant_priority_risk_mult
                if favored_source == "quant"
                else float(llm_decision.get("risk_multiplier", 1.0) or 1.0)
            )
            return ArbitrationResult(
                symbol=symbol,
                decision=tfm_favors,
                confidence=round(fav_conf * 0.95, 2),
                risk_multiplier=round(base_risk * 0.85, 2),
                selected_source=f"timesfm_tie_break_{favored_source}",
                arbitration_reason=f"TimesFM 3.0 statistical skew ({tfm_skew:+.2f}) resolved conflict in favor of {favored_source.upper()} {tfm_favors.upper()}.",
                entry_price=fav_entry,
                stop_loss=fav_sl,
                take_profit=fav_tp,
                meta={"conflict_resolved": True, "timesfm_skew": tfm_skew, "favored_confidence": fav_conf},
            )

    # Conviction delta resolution: higher conviction source takes precedence with damped risk
    if l_conf >= (q_conf + 0.10) and l_dir in ("buy", "sell"):
        return ArbitrationResult(
            symbol=symbol,
            decision=l_dir,
            confidence=l_conf,
            risk_multiplier=0.75,
            selected_source="llm_conviction_precedence",
            arbitration_reason=f"LLM higher conviction ({l_conf:.2f}) took precedence over conflicting Quant ({q_conf:.2f}) with risk damping 0.75x.",
            entry_price=llm_decision.get("entry_price"),
            stop_loss=llm_decision.get("stop_loss"),
            take_profit=llm_decision.get("take_profit"),
            meta={"quant_signal": q_dir, "llm_signal": l_dir, "conviction_resolved": True},
        )

    return ArbitrationResult(
        symbol=symbol,
        decision="avoid",
        confidence=0.0,
        risk_multiplier=0.0,
        selected_source="conflict_suppression",
        arbitration_reason=(
            f"Direct direction conflict ({q_dir.upper()} vs {l_dir.upper()}) in {market_regime} market "
            f"without TimesFM directional confirmation (skew={tfm_skew:+.2f}). Trade avoided to preserve capital."
        ),
        meta={
            "quant_signal": q_dir,
            "llm_signal": l_dir,
            "market_regime": market_regime,
            "timesfm_skew": tfm_skew,
        },
    )
