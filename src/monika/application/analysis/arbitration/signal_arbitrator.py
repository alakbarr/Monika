"""
SignalArbitrator: Arbitrase Sinyal Terpusat antara Quant Strategies dan LLM Debate.
"""

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import is_ai_discretionary_source

logger = logging.getLogger("TradingAgent.SignalArbitrator")


@dataclass
class ArbitrationResult:
    symbol: str
    decision: str  # buy | sell | avoid | wait
    confidence: float
    risk_multiplier: float
    selected_source: str  # quant | llm | concordant | defensive_override | conflict_suppression
    arbitration_reason: str
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def final_direction(self) -> str:
        return self.decision

    @property
    def final_confidence(self) -> float:
        return self.confidence

    @property
    def reasoning(self) -> str:
        return self.arbitration_reason

    @property
    def conflict_detected(self) -> bool:
        return bool(self.meta.get("conflict_detected", False))


class SignalArbitrator:
    """
    Arbitrator terpusat untuk menengahi proposal sinyal dari Quant Strategies
    dan keputusan LLM Debate demi mencegah double-execution dan tabrakan arah.
    """

    def __init__(self, settings: Optional[dict] = None, arbitration_cfg: Optional[dict] = None):
        self.settings = settings or {}
        trading_cfg = self.settings.get("trading", {})
        self.arbitration_cfg = (
            arbitration_cfg or trading_cfg.get("signal_arbitration") or trading_cfg.get("arbitration") or {}
        )

    async def _log_arbitration_telemetry(
        self,
        symbol: str,
        quant_signal: Any,
        llm_dir: str,
        llm_conf: float,
        regime: Any,
        res: ArbitrationResult,
    ) -> None:
        """Helper for arbitration telemetry logging."""
        q_dir = getattr(quant_signal, "direction", None) or (
            quant_signal.get("direction") if isinstance(quant_signal, dict) else None
        )
        logger.info(
            f"[{symbol}] Arbitration telemetry: source={res.selected_source}, decision={res.decision}, "
            f"conf={res.confidence}, quant={q_dir}, llm={llm_dir} ({llm_conf}), regime={regime}"
        )

    async def arbitrate(
        self,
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
                    pass
            if sharpe is not None:
                try:
                    sharpe_val = float(sharpe)
                    if sharpe_val < 1.40:
                        sub_baseline_reasons.append(f"Sharpe {sharpe_val:.2f} below minimum threshold 1.40")
                    elif 1.40 <= sharpe_val <= 1.60:
                        is_borderline = True
                        borderline_reasons.append(f"Sharpe {sharpe_val:.2f} in borderline band [1.40, 1.60]")
                except ValueError, TypeError:
                    pass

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
                res.arbitration_reason += f" [Borderline Buffer Guard: {' & '.join(borderline_reasons)} -> risk damped 0.60x to {new_mult:.2f}]"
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
                pass

        # Populate prices from kwargs into res if not already set on res
        if res.entry_price is None and kwargs.get("entry_price") is not None:
            res.entry_price = kwargs.get("entry_price")
        if res.stop_loss is None:
            res.stop_loss = kwargs.get("sl_price") if kwargs.get("sl_price") is not None else kwargs.get("stop_loss")
        if res.take_profit is None:
            res.take_profit = (
                kwargs.get("tp_price") if kwargs.get("tp_price") is not None else kwargs.get("take_profit")
            )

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
                from monika.infrastructure.database.event_store import TradingEventStore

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

    @staticmethod
    def _is_chop_blocked(regime_info: Optional[Any]) -> bool:
        return (
            bool(regime_info.get("volatility_chop", {}).get("chop_block", False))
            if isinstance(regime_info, dict)
            else False
        )

    @classmethod
    def _is_volatile_chop(cls, market_regime: str, regime_info: Optional[Any]) -> bool:
        return market_regime in ("volatile_chop", "chop", "turbulent_chop") or cls._is_chop_blocked(regime_info)

    async def _do_arbitrate(
        self,
        session,
        symbol: str,
        quant_signal: Optional[Any] = None,
        llm_decision: Optional[Dict[str, Any]] = None,
        vix_level: float = 15.0,
        regime_info: Optional[Any] = None,
        **kwargs,
    ) -> ArbitrationResult:
        """
        Mengevaluasi sinyal kuantitatif dan keputusan LLM secara terintegrasi.
        """
        from monika.application.analysis.strategies.registry import StrategyRegistry

        now = clock.now()
        market_regime = "ranging"
        if isinstance(regime_info, dict):
            market_regime = (regime_info.get("regime", "ranging") or "ranging").lower()
        elif isinstance(regime_info, str):
            market_regime = regime_info.lower()
        elif "market_regime" in kwargs:
            market_regime = str(kwargs["market_regime"]).lower()

        if quant_signal is None and kwargs.get("quant_signals"):
            q_list = kwargs["quant_signals"]
            if isinstance(q_list, list) and q_list:
                quant_signal = q_list[0]

        def _get_q(field: str, default: Any = None) -> Any:
            if quant_signal is None:
                return default
            if isinstance(quant_signal, dict):
                return quant_signal.get(field, default)
            return getattr(quant_signal, field, default)

        quant_dir = str(_get_q("direction", "") or "").lower()
        quant_strat_id = str(_get_q("strategy_id", "unknown") or "unknown")
        try:
            _raw_q_conf = float(_get_q("confidence", 0.0) or 0.0)
        except ValueError, TypeError:
            _raw_q_conf = 0.0
        quant_is_valid = bool(
            quant_signal is not None and _get_q("valid", True) and quant_dir in ("buy", "sell") and _raw_q_conf > 0.0
        )

        q_meta_top = _get_q("meta", {})
        q_pretrade_profile = q_meta_top.get("pretrade_profile") if isinstance(q_meta_top, dict) else None
        decision_mode = str(self.settings.get("trading", {}).get("decision_mode") or "").lower()

        # Volatile Chop Protection: Proteksi modal holistik seragam di awal sebelum skenario concordant / conflict
        chop_block = self._is_chop_blocked(regime_info)
        is_volatile_chop = self._is_volatile_chop(market_regime, regime_info)
        if is_volatile_chop and (quant_is_valid or llm_decision is not None):
            l_dir_raw = str(llm_decision.get("decision", "wait")).lower() if llm_decision else "wait"
            logger.warning(
                f"[{symbol}] Volatile chop regime detected ({market_regime}, chop_block={chop_block}). "
                f"Suppressing all directional execution (Quant={quant_dir}, LLM={l_dir_raw}) -> AVOID."
            )
            res = ArbitrationResult(
                symbol=symbol,
                decision="avoid",
                confidence=0.0,
                risk_multiplier=0.0,
                selected_source="chop_block_suppression",
                arbitration_reason=f"Arbitrator suppressed signal: Volatile chop regime detected ({market_regime}). Quant execution blocked while LLM is in {l_dir_raw} stance.",
                meta={
                    "quant_signal": quant_dir,
                    "llm_signal": l_dir_raw,
                    "market_regime": market_regime,
                    "chop_block": chop_block,
                },
            )
            await self._log_arbitration_telemetry(symbol, quant_signal, l_dir_raw, 0.0, market_regime, res)
            return res

        # 1. Hanya sinyal Quant yang valid tersedia (atau decision_mode=quant_profile dengan LLM netral)
        l_dir_for_profile = (
            str(llm_decision.get("decision", "wait")).lower() if isinstance(llm_decision, dict) else "wait"
        )
        quant_profile_bypass_llm = decision_mode == "quant_profile" and l_dir_for_profile == "wait"
        if quant_is_valid and (llm_decision is None or quant_profile_bypass_llm):
            q_meta = (_get_q("meta", {}) or {}) if isinstance(_get_q("meta", {}), dict) else {}

            # Guard: Quarantined strategies cannot execute standalone
            if quant_strat_id in StrategyRegistry.QUARANTINED_STRATEGY_IDS or bool(q_meta.get("is_quarantined", False)):
                return ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.0,
                    risk_multiplier=0.0,
                    selected_source="quarantine_suppression",
                    arbitration_reason=f"Quant strategy {quant_strat_id} is quarantined due to empirical negative expectancy.",
                    meta={"strategy_id": quant_strat_id},
                )

            # Guard: Incubating or ungraduated synthesized alphas cannot execute standalone
            is_incubating = bool(q_meta.get("is_incubating", False))
            if is_incubating:
                return ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.0,
                    risk_multiplier=0.0,
                    selected_source="incubation_gate",
                    arbitration_reason=f"Quant strategy {quant_strat_id} is incubating (not live-ready) — standalone execution blocked.",
                    meta={"strategy_id": quant_strat_id, "is_incubating": True},
                )

            direction = quant_dir

            # High VIX defense
            risk_mult = float((_get_q("meta", {}) or {}).get("size_multiplier", 1.0) or 1.0)
            if vix_level > 25.0:
                risk_mult *= 0.5
                reason = (
                    f"Quant {quant_strat_id} single signal approved (high VIX {vix_level:.1f} penalty applied: 0.5x)"
                )
            else:
                reason = f"Quant {quant_strat_id} single signal approved"

            return ArbitrationResult(
                symbol=symbol,
                decision=direction,
                confidence=round(_raw_q_conf, 4),
                risk_multiplier=round(risk_mult, 2),
                selected_source="quant",
                arbitration_reason=reason,
                entry_price=_get_q("entry_price"),
                stop_loss=_get_q("stop_loss"),
                take_profit=_get_q("take_profit"),
                meta={"strategy_id": quant_strat_id},
            )

        # 1b. Sinyal Quant non-direksional/invalid tanpa keputusan LLM
        if quant_signal is not None and not quant_is_valid and llm_decision is None:
            return ArbitrationResult(
                symbol=symbol,
                decision="avoid",
                confidence=0.0,
                risk_multiplier=0.0,
                selected_source="quant",
                arbitration_reason="Quant signal non-directional or invalid",
            )

        # 2. Hanya keputusan LLM yang tersedia (atau sinyal Quant tidak valid)
        if llm_decision is not None and not quant_is_valid:
            direction = str(llm_decision.get("decision", "avoid")).lower()
            raw_c = llm_decision.get("confidence")
            try:
                conf = float(raw_c) if isinstance(raw_c, (int, float, str)) and str(raw_c).strip() != "" else 0.0
                if math.isnan(conf) or math.isinf(conf):
                    conf = 0.0
            except ValueError, TypeError:
                conf = 0.0

            raw_r = llm_decision.get("risk_multiplier")
            try:
                risk_mult = (
                    float(raw_r)
                    if isinstance(raw_r, (int, float, str)) and str(raw_r).strip() != ""
                    else (1.0 if raw_r is None else 0.0)
                )
                if math.isnan(risk_mult) or math.isinf(risk_mult):
                    risk_mult = 0.0
            except ValueError, TypeError:
                risk_mult = 0.0

            if direction not in ("buy", "sell", "wait", "avoid"):
                logger.warning(
                    f"[{symbol}] Invalid or errored LLM state (LLM={direction.upper()}). Failing closed -> AVOID."
                )
                res = ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.0,
                    risk_multiplier=0.0,
                    selected_source="fail_closed_llm_error",
                    arbitration_reason=f"Fail-closed: LLM analysis returned '{direction}'.",
                    meta={"conflict_detected": False, "llm_signal": direction},
                )
                await self._log_arbitration_telemetry(symbol, quant_signal, direction, conf, market_regime, res)
                return res

            if direction in ("buy", "sell") and (conf <= 0.0 or risk_mult <= 0.0):
                logger.warning(
                    f"[{symbol}] LLM directional trade '{direction}' has non-positive confidence ({conf}) or risk_multiplier ({risk_mult}). Failing closed -> AVOID."
                )
                res = ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.0,
                    risk_multiplier=0.0,
                    selected_source="fail_closed_zero_conviction",
                    arbitration_reason=f"Fail-closed: LLM directional signal '{direction}' has zero or missing confidence/risk_multiplier.",
                    meta={"conflict_detected": False, "llm_signal": direction, "raw_confidence": conf},
                )
                await self._log_arbitration_telemetry(symbol, quant_signal, direction, 0.0, market_regime, res)
                return res

            return ArbitrationResult(
                symbol=symbol,
                decision=direction,
                confidence=conf,
                risk_multiplier=risk_mult,
                selected_source="llm",
                arbitration_reason=f"LLM decision single signal approved: {llm_decision.get('rationale', '')[:100]}",
                entry_price=llm_decision.get("entry_price"),
                stop_loss=llm_decision.get("stop_loss"),
                take_profit=llm_decision.get("take_profit"),
                meta={"llm_source": llm_decision.get("decision_source", "llm_debate")},
            )

        # 3. Keduanya tersedia: Periksa keselarasan (Concordance vs Conflict)
        if quant_is_valid and llm_decision is not None:
            q_dir = quant_dir
            l_dir = str(llm_decision.get("decision", "avoid")).lower()

            q_conf = round(_raw_q_conf, 4)
            if math.isnan(q_conf) or math.isinf(q_conf):
                q_conf = 0.0

            raw_lc = llm_decision.get("confidence")
            try:
                l_conf = float(raw_lc) if isinstance(raw_lc, (int, float, str)) and str(raw_lc).strip() != "" else 0.0
                if math.isnan(l_conf) or math.isinf(l_conf):
                    l_conf = 0.0
            except ValueError, TypeError:
                l_conf = 0.0

            if l_dir not in ("buy", "sell", "wait", "avoid"):
                logger.warning(
                    f"[{symbol}] Invalid or errored LLM state (LLM={l_dir.upper()} vs Quant={q_dir.upper()}). "
                    f"Failing closed -> AVOID."
                )
                res = ArbitrationResult(
                    symbol=symbol,
                    decision="avoid",
                    confidence=0.0,
                    risk_multiplier=0.0,
                    selected_source="fail_closed_llm_error",
                    arbitration_reason=(
                        f"Fail-closed: LLM analysis returned '{l_dir}', blocking unverified "
                        f"Quant={q_dir.upper()} promotion."
                    ),
                    meta={"conflict_detected": True, "llm_signal": l_dir, "quant_signal": q_dir},
                )
                await self._log_arbitration_telemetry(symbol, quant_signal, l_dir, l_conf, market_regime, res)
                return res

            boost_conf = float(
                self.arbitration_cfg.get(
                    "concordant_boost_conf", self.arbitration_cfg.get("concordant_boost_confidence", 0.05)
                )
            )
            concordant_risk_mult = float(self.arbitration_cfg.get("concordant_risk_multiplier", 1.0))
            max_risk_mult = float(self.arbitration_cfg.get("max_risk_multiplier", 1.25))
            quant_priority_risk_mult = float(self.arbitration_cfg.get("quant_priority_risk_multiplier", 0.70))
            min_q_trend_override = float(self.arbitration_cfg.get("min_quant_confidence_for_trend_override", 0.75))
            vix_defensive_thresh = float(self.arbitration_cfg.get("vix_defensive_override_threshold", 25.0))
            use_bayesian = bool(self.arbitration_cfg.get("empirical_joint_pooling", True))

            # Skenario A: Sinyal Searah (Concordant Agreement)
            if q_dir in ("buy", "sell") and q_dir == l_dir:
                from monika.application.calibration.confidence_calibrator import get_calibrated_confidence

                # Kalibrasi kepercayaan LLM sebelum pooling dengan probabilitas quant
                l_calibrated = await get_calibrated_confidence(session, l_conf) if session else l_conf

                # Dynamically scale boost_conf based on empirical concordance quality if enabled
                use_dynamic_boost = bool(self.arbitration_cfg.get("dynamic_bayesian_boost", False))
                dynamic_boost = boost_conf
                if use_dynamic_boost and session:
                    try:
                        if l_calibrated >= 0.70 and q_conf >= 0.70:
                            dynamic_boost = min(0.08, dynamic_boost + 0.02)
                        elif l_calibrated < 0.55:
                            dynamic_boost = max(0.02, dynamic_boost - 0.02)
                    except Exception:
                        pass
                boost_conf = dynamic_boost

                if use_bayesian:
                    # Calibrated Linear Opinion Pool with Dynamic Empirical Brier Weights
                    def_wq = float(self.arbitration_cfg.get("quant_weight", 0.45))
                    def_wl = float(self.arbitration_cfg.get("llm_weight", 0.55))
                    use_dynamic = bool(self.arbitration_cfg.get("dynamic_brier_weighting", True))

                    if use_dynamic and session:
                        w_q, w_l = await compute_empirical_arbitrator_weights(session, def_wq, def_wl, symbol=symbol)
                    else:
                        w_q, w_l = def_wq, def_wl

                    w_sum = w_q + w_l
                    combined_p = ((w_q * q_conf) + (w_l * l_calibrated)) / max(1e-4, w_sum)
                    combined_conf = min(0.90, round(combined_p + boost_conf, 2))
                else:
                    raw_mean_conf = (q_conf + l_calibrated) / 2.0
                    combined_conf = min(0.90, round(raw_mean_conf + boost_conf, 2))

                # Turnover / Reversal Friction Penalty (Enhancement 11)
                turnover_penalty = 0.0
                ctx = kwargs.get("context")
                open_positions = kwargs.get("open_positions") or (
                    ctx.get("open_positions", []) if isinstance(ctx, dict) else []
                )
                if isinstance(open_positions, list):
                    for p in open_positions:
                        if isinstance(p, dict) and p.get("symbol") == symbol:
                            pos_dir = str(p.get("direction", "")).lower()
                            if pos_dir and pos_dir != q_dir:
                                turnover_penalty = max(turnover_penalty, 0.04)
                if turnover_penalty > 0:
                    combined_conf = max(0.40, round(combined_conf - turnover_penalty, 2))

                use_dynamic_mult = bool(self.arbitration_cfg.get("dynamic_concordant_multiplier", True))
                if use_dynamic_mult and session:
                    concordant_risk_mult = await self._get_empirical_concordant_multiplier(
                        session, default_mult=concordant_risk_mult, max_mult=max_risk_mult
                    )

                boosted_risk = min(
                    max_risk_mult, round(float(llm_decision.get("risk_multiplier") or 1.0) * concordant_risk_mult, 2)
                )

                # ATR Gap Guard & Optimal Risk:Reward Level Selection (AX1-08)
                llm_entry = float(llm_decision.get("entry_price") or 0.0)
                llm_sl = float(llm_decision.get("adjusted_sl") or llm_decision.get("stop_loss") or 0.0)
                llm_tp = float(llm_decision.get("adjusted_tp") or llm_decision.get("take_profit") or 0.0)

                quant_entry = float(_get_q("entry_price", 0.0) or 0.0)
                quant_sl = float(_get_q("stop_loss", 0.0) or 0.0)
                quant_tp = float(_get_q("take_profit", 0.0) or 0.0)

                quant_meta = _get_q("meta", {}) or {}
                atr_val = float(quant_meta.get("atr") or llm_decision.get("atr") or 0.0)
                if atr_val <= 0 and quant_entry > 0 and quant_sl > 0:
                    atr_val = abs(quant_entry - quant_sl) / 1.5

                entry_p, sl_p, tp_p = llm_entry or quant_entry, llm_sl or quant_sl, llm_tp or quant_tp
                level_source = "llm"

                if llm_entry > 0 and quant_entry > 0:
                    # In concordant agreement, prioritize LLM structural levels when LLM provides valid geometry
                    # and confidence is decisive (>= 0.60).
                    if l_conf >= 0.60 and llm_entry > 0 and llm_sl > 0 and llm_tp > 0:
                        entry_p, sl_p, tp_p = llm_entry, llm_sl, llm_tp
                        level_source = "llm"
                    else:
                        entry_gap = abs(llm_entry - quant_entry)
                        gap_threshold = (0.5 * atr_val) if atr_val > 0 else (0.005 * quant_entry)

                        if entry_gap > gap_threshold:
                            llm_risk = abs(llm_entry - llm_sl) if (llm_entry and llm_sl) else 0.0
                            llm_reward = abs(llm_tp - llm_entry) if (llm_entry and llm_tp) else 0.0
                            llm_rr = (llm_reward / llm_risk) if llm_risk > 0 else 0.0

                            quant_risk = abs(quant_entry - quant_sl) if (quant_entry and quant_sl) else 0.0
                            quant_reward = abs(quant_tp - quant_entry) if (quant_entry and quant_tp) else 0.0
                            quant_rr = (quant_reward / quant_risk) if quant_risk > 0 else 0.0

                            if quant_rr >= llm_rr or entry_gap > (gap_threshold * 2.0):
                                entry_p, sl_p, tp_p = quant_entry, quant_sl, quant_tp
                                level_source = "quant"
                                logger.info(
                                    f"[{symbol}] Concordant ATR gap guard: gap={entry_gap:.5f} > {gap_threshold:.5f}. "
                                    f"Selected Quant levels with optimal R:R ({quant_rr:.2f} vs LLM {llm_rr:.2f})."
                                )
                            else:
                                entry_p, sl_p, tp_p = llm_entry, llm_sl, llm_tp
                                level_source = "llm"

                if entry_p and sl_p and tp_p:
                    try:
                        from monika.domain.execution.bracket_optimizer import BracketOptimizer

                        enforce_buf = bool(self.arbitration_cfg.get("enforce_structural_buffer", False))
                        b_opt = BracketOptimizer()
                        opt_b = b_opt.optimize(
                            symbol=symbol,
                            direction=q_dir,
                            entry_price=float(entry_p),
                            stop_loss=float(sl_p),
                            take_profit=float(tp_p),
                            atr=atr_val if atr_val > 0 else None,
                            enforce_structural_buffer=enforce_buf,
                        )
                        if not opt_b.valid:
                            return ArbitrationResult(
                                symbol=symbol,
                                decision="wait",
                                confidence=0.0,
                                risk_multiplier=0.0,
                                selected_source="wait",
                                arbitration_reason=f"Concordant signal rejected by BracketOptimizer: {opt_b.rejection_reason}",
                                entry_price=None,
                                stop_loss=None,
                                take_profit=None,
                                meta={"bracket_rejection": opt_b.rejection_reason},
                            )
                        entry_p, sl_p, tp_p = opt_b.entry_price, opt_b.stop_loss, opt_b.take_profit
                    except Exception as b_err:
                        logger.warning(f"[{symbol}] Concordant BracketOptimizer fail-closed: {b_err}")
                        return ArbitrationResult(
                            symbol=symbol,
                            decision="wait",
                            confidence=0.0,
                            risk_multiplier=0.0,
                            selected_source="wait",
                            arbitration_reason=f"Concordant signal rejected (BracketOptimizer error): {b_err}",
                            entry_price=None,
                            stop_loss=None,
                            take_profit=None,
                        )

                return ArbitrationResult(
                    symbol=symbol,
                    decision=q_dir,
                    confidence=combined_conf,
                    risk_multiplier=boosted_risk,
                    selected_source="concordant",
                    arbitration_reason=f"Concordant agreement: Quant {quant_strat_id} & LLM both signal {q_dir.upper()} (Linear pool={combined_conf:.0%}, levels={level_source}).",
                    entry_price=entry_p,
                    stop_loss=sl_p,
                    take_profit=tp_p,
                    meta={
                        "quant_strategy": quant_strat_id,
                        "llm_concordance": True,
                        "calibrated_conf": l_calibrated,
                        "level_source": level_source,
                        "dynamic_boost": boost_conf,
                    },
                )

            # Skenario B: Konflik Arah (Misal: Quant BUY vs LLM SELL / AVOID)
            logger.warning(
                f"[{symbol}] Signal conflict detected: Quant={q_dir.upper()} ({quant_strat_id}) vs LLM={l_dir.upper()}"
            )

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
            is_ranging_regime = market_regime in ("ranging", "mean_reverting", "choppy")
            strat_id = quant_strat_id.lower()
            q_tags = set(
                getattr(quant_signal, "tags", [])
                or (quant_signal.get("tags", []) if isinstance(quant_signal, dict) else [])
            )
            q_tags_lower = {str(t).lower() for t in q_tags}

            is_trend_strat = any(
                k in strat_id for k in ["donchian", "trend", "breakout", "momentum", "expansion"]
            ) or any(
                t in q_tags_lower
                for t in ["trend", "breakout", "momentum", "expansion", "donchian_breakout", "volume_expansion"]
            )
            is_mean_rev_strat = any(
                k in strat_id for k in ["reversion", "bollinger", "range", "oscillator", "rsi"]
            ) or any(
                t in q_tags_lower
                for t in ["mean_reversion", "atr_exhaustion", "reversal", "bullish_reversal", "bearish_reversal"]
            )

            q_meta_dict = (
                quant_signal.get("meta", {}) if isinstance(quant_signal, dict) else getattr(quant_signal, "meta", {})
            )
            is_trend_aligned_pullback = bool(
                isinstance(q_meta_dict, dict) and q_meta_dict.get("trend_aligned_pullback")
            )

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
            raw_skew = kwargs.get("timesfm_skew")
            if raw_skew is None and session:
                try:
                    from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

                    tfm_engine = TimesFMEngine(self.settings)
                    tfm_fc = await tfm_engine.get_latest_forecast(session, symbol, timeframe="H1", max_age_hours=8.0)
                    if tfm_fc and not tfm_fc.get("is_fallback", False):
                        raw_skew = tfm_fc.get("quantile_skew", 0.0)
                except Exception as tfm_err:
                    logger.debug(f"[{symbol}] TimesFM lookup in arbitrator failed (non-fatal): {tfm_err}")

            tfm_skew = 0.0
            if raw_skew is not None:
                try:
                    f_skew = float(raw_skew)
                    if not (math.isnan(f_skew) or math.isinf(f_skew)):
                        tfm_skew = f_skew
                except ValueError, TypeError:
                    tfm_skew = 0.0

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
            q_meta = (
                quant_signal.get("meta", {}) if isinstance(quant_signal, dict) else getattr(quant_signal, "meta", {})
            )
            _explicit_incubating = bool(q_meta.get("is_incubating", False)) if isinstance(q_meta, dict) else False
            if not _explicit_incubating and "incubating" in quant_strat_id.lower():
                _explicit_incubating = True
            is_incubating = _explicit_incubating

            is_orthogonal_core = (
                q_pretrade_profile in ("equity_d1_mr", "metals_m15_brk", "metals_h4_don20", "london_gold_brk")
                or (isinstance(q_meta, dict) and bool(q_meta.get("macro_gate_exempt")))
                or quant_strat_id
                in ("london_gold_breakout", "asia_brk_metals", "metals_donchian_trend", "connors_rsi2_equity")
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
                from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor

                decay_mon = get_strategy_decay_monitor()
                is_explicitly_tracked = decay_mon.is_monitored(quant_strat_id)
                if not decay_mon.is_tradeable(quant_strat_id):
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
                        is_incubating = is_incubating or (not decay_mon.is_live_ready(quant_strat_id))
                    else:
                        strat_health = decay_mon.get_health(quant_strat_id)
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
            if self._is_volatile_chop(market_regime, regime_info):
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
                "adr" in llm_rationale
                and any(k in llm_rationale for k in ("%", "exceed", "full", "limit", "cap", "reach"))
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
                        reason = (
                            f"LLM wait stance preserved: LLM identified market exhaustion / high risk in rationale."
                        )
                    elif is_incubating:
                        reason = f"Quant strategy {quant_strat_id} is incubating — cannot override LLM wait."
                    elif tfm_opposes:
                        reason = f"LLM wait stance preserved: Quant {quant_strat_id} contradicts TimesFM skew ({tfm_skew:+.2f})."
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
            elif q_conf >= (l_conf + 0.10) and q_dir in ("buy", "sell") and tfm_confirms and not is_incubating:
                return ArbitrationResult(
                    symbol=symbol,
                    decision=q_dir,
                    confidence=q_conf,
                    risk_multiplier=round(quant_priority_risk_mult * 0.80, 2),
                    selected_source="quant_conviction_precedence",
                    arbitration_reason=(
                        f"Quant strategy ({quant_strat_id}) conviction ({q_conf:.2f}) took precedence over "
                        f"conflicting LLM ({l_conf:.2f}) with risk damping and TimesFM confirmation "
                        f"(skew={tfm_skew:+.2f})."
                    ),
                    entry_price=_get_q("entry_price"),
                    stop_loss=_get_q("stop_loss"),
                    take_profit=_get_q("take_profit"),
                    meta={
                        "quant_signal": q_dir,
                        "llm_signal": l_dir,
                        "conviction_resolved": True,
                        "timesfm_skew": tfm_skew,
                    },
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

        # 4. Tidak ada sinyal
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="none",
            arbitration_reason="No signals provided for arbitration.",
        )

    async def _get_empirical_concordant_multiplier(
        self, session, default_mult: float = 1.15, max_mult: float = 1.25
    ) -> float:
        """
        Dynamically scale concordant risk multiplier based on rolling win rate of past concordant trades.
        If empirical edge is strong (win rate >= 65%, N >= 15), scale up to max_mult (1.25x).
        If empirical edge is weak (< 50%), dampen to 1.0x (no extra leverage boost).
        """
        if session is None:
            return default_mult

        try:
            from sqlalchemy import select

            from monika.infrastructure.database.models import PaperTradeRecord, TradeOutcome

            # Query up to 30 recent concordant closed trades
            stmt = (
                select(PaperTradeRecord)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.decision_source == "concordant")
                .order_by(PaperTradeRecord.closed_at.desc())
                .limit(30)
            )
            records = (await session.execute(stmt)).scalars().all()
            if len(records) < 15:
                stmt_live = (
                    select(TradeOutcome)
                    .where(TradeOutcome.decision_source == "concordant")
                    .order_by(TradeOutcome.closed_at.desc())
                    .limit(30)
                )
                live_records = (await session.execute(stmt_live)).scalars().all()
                all_records = list(records) + list(live_records)
            else:
                all_records = list(records)

            if len(all_records) < 15:
                return default_mult

            wins = sum(
                1
                for r in all_records
                if getattr(r, "exit_reason", "") == "tp_hit"
                or (getattr(r, "pnl_pct", None) is not None and r.pnl_pct > 0)
                or getattr(r, "was_profitable", False)
            )
            win_rate = wins / len(all_records)

            if win_rate >= 0.65:
                return min(max_mult, round(1.0 + (win_rate * 0.38), 2))
            elif win_rate >= 0.50:
                return default_mult
            else:
                # Dampen risk multiplier when concordant win rate is poor
                return 1.00
        except Exception as e:
            logger.debug(f"Error computing empirical concordant multiplier: {e}")
            return default_mult


async def compute_empirical_arbitrator_weights(
    session,
    default_quant: float = 0.45,
    default_llm: float = 0.55,
    lookback_limit: int = 30,
    decay_factor: float = 0.94,
    symbol: Optional[str] = None,
    as_of: Optional[datetime] = None,
) -> tuple[float, float]:
    """
    Menghitung bobot empiris dinamis untuk Quant vs LLM berbasis inverse Brier Score (1 - Brier)
    dari trade historis tertutup dengan pembobotan peluruhan waktu (recency decay) dan streak penalty.
    Clamps bobot pada rentang aman [0.20, 0.80].
    Fallback ke (default_quant, default_llm) jika sampel < 10.
    """
    if not session:
        return default_quant, default_llm
    try:
        from sqlalchemy import select

        from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord

        stmt = (
            select(PaperTradeRecord, AssetAnalysis)
            .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
        )
        if as_of is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
        stmt = stmt.order_by(PaperTradeRecord.closed_at.desc()).limit(lookback_limit)

        exec_res = await session.execute(stmt)
        records = exec_res.all() if hasattr(exec_res, "all") else []
        if len(records) < 10:
            return default_quant, default_llm

        brier_llm_list = []
        brier_quant_list = []
        recent_llm_outcomes = []
        recent_quant_outcomes = []

        clean_sym = symbol.strip().upper() if symbol else None

        for idx, item in enumerate(records):
            rec = item[0] if isinstance(item, (tuple, list)) else item
            ana = item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else None

            is_win = (
                1.0
                if (
                    getattr(rec, "exit_reason", None) == "tp_hit" or (getattr(rec, "pnl_pct", None) and rec.pnl_pct > 0)
                )
                else 0.0
            )

            # Exponential recency decay (idx 0 is most recent)
            rec_w = float(decay_factor**idx)
            # Extra weight if symbol matches
            rec_sym = (getattr(rec, "symbol", "") or "").strip().upper()
            if clean_sym and rec_sym == clean_sym:
                rec_w *= 1.4

            # LLM Brier extraction
            if ana and getattr(ana, "confidence", None) is not None:
                try:
                    conf_l = float(ana.confidence)
                    if not (math.isnan(conf_l) or math.isinf(conf_l)):
                        err_sq = (conf_l - is_win) ** 2
                        brier_llm_list.append((err_sq, rec_w))
                        if len(recent_llm_outcomes) < 5:
                            recent_llm_outcomes.append(is_win)
                except ValueError, TypeError:
                    pass

            # Quant Brier extraction: only evaluate when explicit quant source is available
            rec_src = getattr(rec, "decision_source", "") or ""
            ana_strat = getattr(ana, "source_strategy_id", None) if ana else None
            has_quant_src = not is_ai_discretionary_source(ana_strat, rec_src) and (
                rec_src in ("quant", "strategy_runner", "concordant") or ana_strat is not None
            )
            if has_quant_src:
                q_conf = None
                if ana and getattr(ana, "strategy_confidence", None) is not None:
                    try:
                        c_val = getattr(ana, "strategy_confidence")
                        if c_val is not None:
                            f_c = float(c_val)
                            if not (math.isnan(f_c) or math.isinf(f_c)):
                                q_conf = f_c
                    except ValueError, TypeError:
                        q_conf = None
                elif getattr(rec, "confidence", None) is not None and rec_src in ("quant", "strategy_runner"):
                    try:
                        f_c = float(getattr(rec, "confidence"))
                        if not (math.isnan(f_c) or math.isinf(f_c)):
                            q_conf = f_c
                    except ValueError, TypeError:
                        q_conf = None

                if q_conf is not None:
                    err_sq = (q_conf - is_win) ** 2
                    brier_quant_list.append((err_sq, rec_w))
                    if len(recent_quant_outcomes) < 5:
                        recent_quant_outcomes.append(is_win)

        # Weighted mean Brier calculations
        if len(brier_llm_list) >= 8:
            sum_weighted_err = sum(err * w for err, w in brier_llm_list)
            sum_weights = sum(w for _, w in brier_llm_list)
            mean_brier_llm = sum_weighted_err / max(1e-6, sum_weights)
        else:
            mean_brier_llm = 0.25

        if len(brier_quant_list) >= 8:
            sum_weighted_err = sum(err * w for err, w in brier_quant_list)
            sum_weights = sum(w for _, w in brier_quant_list)
            mean_brier_quant = sum_weighted_err / max(1e-6, sum_weights)
        else:
            mean_brier_quant = 0.25

        # Streak adjustments: penalty for 3 consecutive losses
        llm_streak_mult = 1.0
        if len(recent_llm_outcomes) >= 3 and all(w == 0.0 for w in recent_llm_outcomes[:3]):
            llm_streak_mult = 0.88  # 12% penalty on losing streak
        elif len(recent_llm_outcomes) >= 3 and all(w == 1.0 for w in recent_llm_outcomes[:3]):
            llm_streak_mult = 1.08  # 8% reward on winning streak

        quant_streak_mult = 1.0
        if len(recent_quant_outcomes) >= 3 and all(w == 0.0 for w in recent_quant_outcomes[:3]):
            quant_streak_mult = 0.88
        elif len(recent_quant_outcomes) >= 3 and all(w == 1.0 for w in recent_quant_outcomes[:3]):
            quant_streak_mult = 1.08

        acc_q = max(0.01, (1.0 - mean_brier_quant) * quant_streak_mult)
        acc_l = max(0.01, (1.0 - mean_brier_llm) * llm_streak_mult)

        total_acc = acc_q + acc_l
        raw_w_q = acc_q / max(1e-6, total_acc)

        clamped_w_q = max(0.20, min(0.80, raw_w_q))
        clamped_w_l = round(1.0 - clamped_w_q, 4)
        return round(clamped_w_q, 4), clamped_w_l
    except Exception as e:
        logger.debug(f"Dynamic arbitrator weight computation fallback: {e}")
        return default_quant, default_llm
