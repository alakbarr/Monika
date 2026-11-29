"""Concordant-signal pooling mixin for SignalArbitrator."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

if TYPE_CHECKING:
    from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator


from monika.application.analysis.arbitration.arbitration_weights import (
    ArbitrationResult,
    compute_empirical_arbitrator_weights,
)

logger = logging.getLogger("TradingAgent.SignalArbitrator")


async def _arbitration_concordant__resolve_concordant_signal(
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
    llm_decision: Optional[Dict[str, Any]],
    boost_conf: float,
    concordant_risk_mult: float,
    max_risk_mult: float,
    use_bayesian: bool,
    q_pretrade_profile: Optional[str],
    _get_q: Callable[..., Any],
    kwargs: Dict[str, Any],
) -> ArbitrationResult:
    llm_decision = llm_decision or {}
    from monika.application.calibration.confidence_calibrator import get_calibrated_confidence

    # Kalibrasi kepercayaan LLM sebelum pooling dengan probabilitas quant
    l_calibrated = await get_calibrated_confidence(session, l_conf) if session else l_conf

    # Dynamically scale boost_conf based on empirical concordance quality if enabled
    use_dynamic_boost = bool(self.arbitration_cfg.get("dynamic_bayesian_boost", False))
    dynamic_boost = boost_conf
    if use_dynamic_boost and session:
        if l_calibrated >= 0.70 and q_conf >= 0.70:
            dynamic_boost = min(0.08, dynamic_boost + 0.02)
        elif l_calibrated < 0.55:
            dynamic_boost = max(0.02, dynamic_boost - 0.02)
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
    open_positions = kwargs.get("open_positions") or (ctx.get("open_positions", []) if isinstance(ctx, dict) else [])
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
            from monika.core.risk.ev_rr_policy import resolve_effective_min_rr_float
            from monika.core.risk.quant_scorecard import is_macro_council_source
            from monika.domain.execution.bracket_optimizer import BracketOptimizer

            llm_src_slot = str((llm_decision or {}).get("source_strategy_id") or "")
            llm_dec_src = str((llm_decision or {}).get("decision_source") or "")
            is_council_llm = level_source == "llm" and is_macro_council_source(llm_src_slot, llm_dec_src)
            eff_min_rr = resolve_effective_min_rr_float(
                getattr(self, "settings", {}) or {},
                source_strategy_id=llm_src_slot if is_council_llm else None,
            )
            enforce_buf = bool(self.arbitration_cfg.get("enforce_structural_buffer", False))
            b_opt = BracketOptimizer(default_min_rr=eff_min_rr)
            opt_b = b_opt.optimize(
                symbol=symbol,
                direction=q_dir,
                entry_price=float(entry_p),
                stop_loss=float(sl_p),
                take_profit=float(tp_p),
                atr=atr_val if atr_val > 0 else None,
                min_rr=eff_min_rr,
                enforce_structural_buffer=enforce_buf,
                preserve_exact_bracket=is_council_llm,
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
