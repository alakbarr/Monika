"""
SignalArbitrator: Arbitrase Sinyal Terpusat antara Quant Strategies dan LLM Debate.
"""

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator


import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import is_ai_discretionary_source

logger = logging.getLogger("TradingAgent.SignalArbitrator")

from monika.application.analysis.arbitration.arbitration_weights import ArbitrationResult


async def _arbitration_entry_arbitrate(
    self: "SignalArbitrator",
    session,
    symbol: str,
    quant_signal: Optional[Any] = None,
    llm_decision: Optional[Dict[str, Any]] = None,
    vix_level: float = 15.0,
    regime_info: Optional[Any] = None,
    **kwargs,
) -> ArbitrationResult:
    try:
        res = await self._do_arbitrate(
            session=session,
            symbol=symbol,
            quant_signal=quant_signal,
            llm_decision=llm_decision,
            vix_level=vix_level,
            regime_info=regime_info,
            **kwargs,
        )
    except Exception as e:
        logger.critical(
            f"[{symbol}] SignalArbitrator unhandled exception: {e}. Enforcing FAIL-CLOSED -> AVOID.",
            exc_info=True,
        )
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="fail_closed_exception",
            arbitration_reason=f"Fail-closed unhandled arbitrator error: {e}",
            meta={"exception": str(e)},
        )

    # Borderline Buffer Band Guard (Subsystem 3: 0.60x risk multiplier for borderline strategies)
    if res.decision in ("buy", "sell") and res.risk_multiplier > 0:
        q_meta = {}
        if quant_signal is not None:
            if isinstance(quant_signal, dict):
                q_meta = quant_signal.get("meta", {}) or {}
            elif hasattr(quant_signal, "meta") and isinstance(quant_signal.meta, dict):
                q_meta = quant_signal.meta

        wfe = None
        sharpe = None
        if isinstance(q_meta, dict):
            wfe = q_meta.get("wfe") or q_meta.get("walk_forward_efficiency")
            sharpe = q_meta.get("sharpe") or q_meta.get("sharpe_ratio")
        if wfe is None:
            wfe = kwargs.get("wfe")
        if sharpe is None:
            sharpe = kwargs.get("sharpe")

        if wfe is not None and not isinstance(wfe, (int, float, str)):
            wfe = None
        if sharpe is not None and not isinstance(sharpe, (int, float, str)):
            sharpe = None

        is_borderline = False
        borderline_reasons = []
        sub_baseline_reasons = []
        if wfe is not None:
            try:
                wfe_val = float(wfe)
                if wfe_val < 0.55:
                    sub_baseline_reasons.append(f"WFE {wfe_val:.2f} below minimum threshold 0.55")
                elif 0.55 <= wfe_val <= 0.65:
                    is_borderline = True
                    borderline_reasons.append(f"WFE {wfe_val:.2f} in borderline band [0.55, 0.65]")
            except ValueError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")
        if sharpe is not None:
            try:
                sharpe_val = float(sharpe)
                if sharpe_val < 1.40:
                    sub_baseline_reasons.append(f"Sharpe {sharpe_val:.2f} below minimum threshold 1.40")
                elif 1.40 <= sharpe_val <= 1.60:
                    is_borderline = True
                    borderline_reasons.append(f"Sharpe {sharpe_val:.2f} in borderline band [1.40, 1.60]")
            except ValueError, TypeError:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if sub_baseline_reasons:
            old_mult = res.risk_multiplier
            new_mult = round(old_mult * 0.25, 2)
            res.risk_multiplier = new_mult
            res.arbitration_reason += f" [Sub-Baseline Buffer Guard: {' & '.join(sub_baseline_reasons)} -> risk damped 0.25x to {new_mult:.2f}]"
            if not isinstance(res.meta, dict):
                res.meta = {}
            res.meta["borderline_buffer_guard"] = {
                "applied": True,
                "sub_baseline": True,
                "reasons": sub_baseline_reasons,
                "original_risk_multiplier": old_mult,
                "damped_risk_multiplier": new_mult,
            }
        elif is_borderline:
            old_mult = res.risk_multiplier
            new_mult = round(old_mult * 0.60, 2)
            res.risk_multiplier = new_mult
            res.arbitration_reason += (
                f" [Borderline Buffer Guard: {' & '.join(borderline_reasons)} -> risk damped 0.60x to {new_mult:.2f}]"
            )
            if not isinstance(res.meta, dict):
                res.meta = {}
            res.meta["borderline_buffer_guard"] = {
                "applied": True,
                "sub_baseline": False,
                "reasons": borderline_reasons,
                "original_risk_multiplier": old_mult,
                "damped_risk_multiplier": new_mult,
            }

    # Alpha Factor Engine Confirmation / Penalty
    alpha_score = kwargs.get("alpha_score") or kwargs.get("composite_alpha_score")
    if alpha_score is None and kwargs.get("alpha_result") is not None:
        alpha_res = kwargs["alpha_result"]
        alpha_score = getattr(alpha_res, "composite_alpha_score", None)

    if alpha_score is not None and res.decision in ("buy", "sell") and res.risk_multiplier > 0:
        try:
            a_score = float(alpha_score)
            if not isinstance(res.meta, dict):
                res.meta = {}
            res.meta["alpha_factor_score"] = a_score

            # Concordant Factor Flow Confirmation
            if (res.decision == "buy" and a_score >= 0.20) or (res.decision == "sell" and a_score <= -0.20):
                res.confidence = min(0.95, round(res.confidence + 0.03, 2))
                res.arbitration_reason += f" [Alpha Factor Confirmed: {a_score:+.2f} (+3% conf)]"
                res.meta["alpha_factor_concordance"] = True
            # Conflicting Factor Flow Penalty
            elif (res.decision == "buy" and a_score <= -0.30) or (res.decision == "sell" and a_score >= 0.30):
                old_rm = res.risk_multiplier
                new_rm = round(old_rm * 0.85, 2)
                res.risk_multiplier = new_rm
                res.arbitration_reason += (
                    f" [Alpha Factor Divergence: {a_score:+.2f} -> risk damped 0.85x to {new_rm:.2f}]"
                )
                res.meta["alpha_factor_concordance"] = False
        except ValueError, TypeError:
            logging.getLogger("monika.suppressed").debug("suppressed")

    # Populate prices from kwargs into res if not already set on res
    if res.entry_price is None and kwargs.get("entry_price") is not None:
        res.entry_price = kwargs.get("entry_price")
    if res.stop_loss is None:
        res.stop_loss = kwargs.get("sl_price") if kwargs.get("sl_price") is not None else kwargs.get("stop_loss")
    if res.take_profit is None:
        res.take_profit = kwargs.get("tp_price") if kwargs.get("tp_price") is not None else kwargs.get("take_profit")

    def _parse_safe_price(val: Any) -> float:
        if val is None:
            return 0.0
        if isinstance(val, (int, float)):
            try:
                f = float(val)
                return f if not (math.isnan(f) or math.isinf(f)) else 0.0
            except ValueError, TypeError:
                return 0.0
        if isinstance(val, str):
            cleaned = val.replace("$", "").replace(",", "").strip()
            try:
                f = float(cleaned)
                return f if not (math.isnan(f) or math.isinf(f)) else 0.0
            except ValueError, TypeError:
                return 0.0
        return 0.0

    # Financial Fortress: Physical Directional Geometry Sanity Guard
    if res.decision in ("buy", "sell"):
        e_p = _parse_safe_price(res.entry_price)
        sl_p = _parse_safe_price(res.stop_loss)
        tp_p = _parse_safe_price(res.take_profit)
        geom_violation = None
        if e_p <= 0 or sl_p <= 0:
            geom_violation = (
                f"Missing/non-positive geometry: Entry Price ({e_p:.5f}) and Stop Loss ({sl_p:.5f}) "
                "must both be strictly positive for actionable buy/sell."
            )
        else:
            if res.decision == "buy" and sl_p >= e_p:
                geom_violation = f"BUY Stop Loss ({sl_p:.5f}) >= Entry Price ({e_p:.5f})"
            elif res.decision == "sell" and sl_p <= e_p:
                geom_violation = f"SELL Stop Loss ({sl_p:.5f}) <= Entry Price ({e_p:.5f})"
            if not geom_violation and tp_p > 0:
                if res.decision == "buy" and tp_p <= e_p:
                    geom_violation = f"BUY Take Profit ({tp_p:.5f}) <= Entry Price ({e_p:.5f})"
                elif res.decision == "sell" and tp_p >= e_p:
                    geom_violation = f"SELL Take Profit ({tp_p:.5f}) >= Entry Price ({e_p:.5f})"

        if geom_violation:
            logger.error(
                f"[{symbol}] Physical geometry violation detected: {geom_violation}. "
                f"Failing closed -> AVOID (source={res.selected_source})."
            )
            res.decision = "avoid"
            res.confidence = 0.0
            res.risk_multiplier = 0.0
            res.selected_source = "fail_closed_geometry_violation"
            res.arbitration_reason = f"Fail-closed: {geom_violation}"
            if not isinstance(res.meta, dict):
                res.meta = {}
            res.meta["geometry_violation"] = geom_violation

    if session is not None:
        try:
            from monika.domain.ports.runtime_ports import get_trading_event_store

            TradingEventStore = get_trading_event_store()
            if TradingEventStore is not None:
                await TradingEventStore.emit(
                    session=session,
                    event_type="analysis.arbitration.result",
                    payload={
                        "symbol": symbol,
                        "decision": res.decision,
                        "selected_source": res.selected_source,
                        "confidence": res.confidence,
                        "risk_multiplier": res.risk_multiplier,
                        "reason": res.arbitration_reason,
                    },
                    correlation_id=str(kwargs.get("cycle_id", f"arb_{symbol}")),
                    actor="signal_arbitrator",
                )
        except Exception as e:
            logger.warning(f"[{symbol}] Failed to emit arbitration event telemetry: {e}")
    return res


def _arbitration_entry__is_chop_blocked(regime_info: Optional[Any]) -> bool:
    return (
        bool(regime_info.get("volatility_chop", {}).get("chop_block", False))
        if isinstance(regime_info, dict)
        else False
    )


def _arbitration_entry__is_volatile_chop(
    cls: type["SignalArbitrator"], market_regime: str, regime_info: Optional[Any]
) -> bool:
    return market_regime in ("volatile_chop", "chop", "turbulent_chop") or cls._is_chop_blocked(regime_info)
