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

_PANIC_DIP_CHOP_EXEMPT: frozenset[str] = frozenset(
    {"connors_rsi2_equity", "index_ibs_pullback", "equity_intraday_gap_fade"}
)

logger = logging.getLogger("TradingAgent.SignalArbitrator")


from monika.application.analysis.arbitration.arbitration_conflicts import (
    _arbitration_conflicts__resolve_signal_conflict,
)
from monika.application.analysis.arbitration.arbitration_weights import (
    ArbitrationResult,
    compute_empirical_arbitrator_weights,
)

from monika.application.analysis.arbitration.arbitration_concordant import (
    _arbitration_concordant__resolve_concordant_signal,
)


from monika.application.analysis.arbitration.arbitration_entry import (
    _arbitration_entry_arbitrate,
    _arbitration_entry__is_chop_blocked,
    _arbitration_entry__is_volatile_chop,
)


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

        # Volatile Chop Protection: Proteksi modal holistik seragam di awal (kecualikan sleeve quant deterministik non-incubating)
        chop_block = self._is_chop_blocked(regime_info)
        is_volatile_chop = self._is_volatile_chop(market_regime, regime_info)
        q_meta_chop = (_get_q("meta", {}) or {}) if isinstance(_get_q("meta", {}), dict) else {}
        is_det_quant_active = (
            quant_is_valid
            and quant_strat_id in _PANIC_DIP_CHOP_EXEMPT
            and not bool(q_meta_chop.get("is_incubating", False))
        )
        if is_volatile_chop and (quant_is_valid or llm_decision is not None) and not is_det_quant_active:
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

            # High VIX defense (only when dynamic VIX risk adjustment is enabled)
            risk_cfg_arb = self.settings.get("trading", {}).get("risk", {}) if isinstance(self.settings, dict) else {}
            risk_mult = float((_get_q("meta", {}) or {}).get("size_multiplier", 1.0) or 1.0)
            if vix_level > 25.0 and risk_cfg_arb.get("vix_risk_adjustment", True):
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
                return await self._resolve_concordant_signal(
                    session=session,
                    symbol=symbol,
                    quant_signal=quant_signal,
                    quant_strat_id=quant_strat_id,
                    q_dir=q_dir,
                    q_conf=q_conf,
                    l_dir=l_dir,
                    l_conf=l_conf,
                    llm_decision=llm_decision,
                    boost_conf=boost_conf,
                    concordant_risk_mult=concordant_risk_mult,
                    max_risk_mult=max_risk_mult,
                    use_bayesian=use_bayesian,
                    q_pretrade_profile=q_pretrade_profile,
                    _get_q=_get_q,
                    kwargs=kwargs,
                )

            l_calibrated = l_conf
            w_q = float(self.arbitration_cfg.get("quant_weight", 0.45))
            w_l = float(self.arbitration_cfg.get("llm_weight", 0.55))
            return await self._resolve_signal_conflict(
                session=session,
                symbol=symbol,
                quant_signal=quant_signal,
                quant_strat_id=quant_strat_id,
                q_dir=q_dir,
                q_conf=q_conf,
                l_dir=l_dir,
                l_conf=l_conf,
                l_calibrated=l_calibrated,
                w_q=w_q,
                w_l=w_l,
                vix_level=vix_level,
                vix_defensive_thresh=vix_defensive_thresh,
                market_regime=market_regime,
                q_pretrade_profile=q_pretrade_profile,
                regime_info=regime_info,
                llm_decision=llm_decision,
                min_q_trend_override=min_q_trend_override,
                quant_priority_risk_mult=quant_priority_risk_mult,
                _get_q=_get_q,
                kwargs=kwargs,
            )
        return ArbitrationResult(
            symbol=symbol,
            decision="avoid",
            confidence=0.0,
            risk_multiplier=0.0,
            selected_source="fail_closed_exhausted",
            arbitration_reason="Fail-closed: exhausted arbitration branches.",
            meta={},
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
            from types import SimpleNamespace

            from monika.domain.ports.analysis_repository import get_analysis_data_port

            port = get_analysis_data_port(session)
            if port is None:
                return default_mult
            raw_pt = await port.get_paper_trades(status="closed", limit=60)
            records = [SimpleNamespace(**r) for r in raw_pt if r.get("decision_source") == "concordant"][:30]
            if len(records) < 15:
                raw_to = await port.get_trade_outcomes(limit=60)
                live_records = [SimpleNamespace(**r) for r in raw_to if r.get("decision_source") == "concordant"][:30]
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

    async def arbitrate(self, *args: Any, **kwargs: Any) -> Any:
        return await _arbitration_entry_arbitrate(self, *args, **kwargs)

    @staticmethod
    def _is_chop_blocked(*args: Any, **kwargs: Any) -> Any:
        return _arbitration_entry__is_chop_blocked(*args, **kwargs)

    @classmethod
    def _is_volatile_chop(cls, *args: Any, **kwargs: Any) -> Any:
        return _arbitration_entry__is_volatile_chop(cls, *args, **kwargs)

    async def _resolve_signal_conflict(self, *args: Any, **kwargs: Any) -> Any:
        return await _arbitration_conflicts__resolve_signal_conflict(self, *args, **kwargs)

    async def _resolve_concordant_signal(self, *args: Any, **kwargs: Any) -> Any:
        return await _arbitration_concordant__resolve_concordant_signal(self, *args, **kwargs)
