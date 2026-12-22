# ==============================================================================
# File: domain/risk/evaluators/intelligence_checks.py
# ==============================================================================

"""
TimesFM expectancy, analysis quality scores, evidence gate, and mandate checks for RiskGate.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
)
from monika.core.risk.ev_rr_policy import resolve_effective_min_rr
from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    MACRO_COUNCIL_SLOT,
    evaluate_analysis_scorecard,
    extract_macro_council_scorecard,
    extract_quant_scorecard,
    is_concordant_source,
    is_macro_council_source,
    is_quantitative_source,
)
from monika.domain.risk.evaluators.base import RiskEvaluatorBase
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)


def _fmt_quantile_price(val: float, ref_price: float) -> str:
    """Format quantile price with appropriate decimal places based on reference price magnitude."""
    abs_ref = abs(ref_price)
    if abs_ref < 10.0:
        return f"{val:.5f}"
    elif abs_ref < 500.0:
        return f"{val:.3f}"
    else:
        return f"{val:.2f}"


class RiskIntelligenceChecks(RiskEvaluatorBase):
    """Model intelligence, forecast expectancy, and evidence gate validation evaluator."""

    async def check_timesfm_expectancy(
        self,
        session: Any,
        symbol: str,
        direction: str,
        sizing: SizingResult,
        is_backtest: bool = False,
        proposal: Any | None = None,
    ) -> tuple[bool, str]:
        """Validasi ekspektansi probabilistik menggunakan kuantil TimesFM 3.0 tanpa dependensi ML engine."""
        from monika.core.config.risk_defaults import get_timesfm_config

        tfm_cfg = get_timesfm_config(getattr(self._host(), "settings", None))
        if not tfm_cfg.get("enabled", True) or not tfm_cfg.get("expectancy_gate", {}).get("enabled", True):
            return True, "TimesFM expectancy gate disabled"

        _raw_pmeta = getattr(proposal, "metadata", None)
        p_meta: dict[str, Any] = _raw_pmeta if isinstance(_raw_pmeta, dict) else {}
        _raw_ptmeta = getattr(proposal, "_trade_meta", None)
        p_tmeta: dict[str, Any] = _raw_ptmeta if isinstance(_raw_ptmeta, dict) else {}
        p_strat = str(
            getattr(proposal, "source_strategy_id", None)
            or p_meta.get("source_strategy_id")
            or p_tmeta.get("source_strategy_id")
            or (proposal.get("source_strategy_id") if isinstance(proposal, dict) else "")
            or ""
        ).strip()
        from monika.core.risk.sleeve_policy import SLEEVE_POLICIES

        p_strat_norm = p_strat.lower()
        default_swing_exempt = tuple(
            sorted(
                {p.strategy_id for p in SLEEVE_POLICIES.values() if p.timesfm_expectancy_exempt}
                | {"cta_d1_trend", MACRO_COUNCIL_SLOT}
            )
        )
        cfg_swing_exempt = tfm_cfg.get("expectancy_gate", {}).get("swing_exempt_strategies")
        swing_exempt = (
            tuple(str(s).strip().lower() for s in cfg_swing_exempt if str(s).strip())
            + ((MACRO_COUNCIL_SLOT,) if MACRO_COUNCIL_SLOT not in cfg_swing_exempt else ())
            if cfg_swing_exempt is not None
            else default_swing_exempt
        )
        if p_strat_norm and p_strat_norm in swing_exempt:
            return True, f"TimesFM H1 24h cone bypassed for swing strategy ({p_strat})"

        try:
            from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe

            tf_lookup = resolve_timesfm_timeframe(p_strat)
            q: dict[str, Any] | None = None
            if p_meta:
                meta_fc = p_meta.get("timesfm_forecast")
                if isinstance(meta_fc, dict) and not meta_fc.get("is_fallback", False):
                    q = meta_fc.get("quantiles")
                    meta_tf = meta_fc.get("timeframe")
                    if isinstance(meta_tf, str) and meta_tf.strip():
                        tf_lookup = meta_tf.strip().upper()
                if not q and not p_meta.get("timesfm_is_fallback", False):
                    q = p_meta.get("timesfm_quantiles")
                    meta_tf = p_meta.get("timesfm_timeframe")
                    if isinstance(meta_tf, str) and meta_tf.strip():
                        tf_lookup = meta_tf.strip().upper()

            if not q:
                if is_backtest:
                    return True, "TimesFM expectancy check skipped in backtest mode (no forecast metadata)"
                repo = self._resolve_risk_provider(session)
                if repo is not None:
                    max_age = float(tfm_cfg.get("cache_ttl_hours", 8.0))
                    raw_fc = await repo.get_latest_timesfm_forecast(
                        symbol=symbol, timeframe=tf_lookup, max_age_hours=max_age, session=session
                    )
                    if isinstance(raw_fc, dict) and raw_fc and not raw_fc.get("is_fallback", False):
                        nested_q = raw_fc.get("quantiles")
                        q = nested_q if isinstance(nested_q, dict) else raw_fc

            if not q:
                return True, "No fresh TimesFM forecast available — gate bypassed"

            entry = sizing.entry_price
            tp = sizing.take_profit
            sl = sizing.stop_loss

            if not sl or sl <= 0 or entry <= 0:
                return False, "TimesFM expectancy check failed: invalid entry or stop loss price (fail-closed)"
            if not tp:
                return True, "TimesFM expectancy check skipped: no explicit TP (trailing stop mode)"

            exp_gate_cfg = tfm_cfg.get("expectancy_gate", {})
            noise_buffer_ratio = float(exp_gate_cfg.get("noise_cone_buffer_ratio", 0.2))

            horizon_hours: float | None = None
            if proposal is not None:
                meta = getattr(proposal, "metadata", None)
                if isinstance(meta, dict):
                    horizon_hours = meta.get("horizon_hours") or meta.get("expected_holding_hours")
                    if horizon_hours is None and meta.get("holding_period"):
                        hp = str(meta["holding_period"]).lower()
                        if "scalp" in hp:
                            horizon_hours = 2.0
                        elif "intraday" in hp or "day" in hp:
                            horizon_hours = 6.0
                        elif "swing" in hp:
                            horizon_hours = 24.0

                if horizon_hours is None:
                    hp_attr = getattr(proposal, "holding_period", None)
                    if hp_attr:
                        hp_str = str(hp_attr).lower()
                        if "scalp" in hp_str:
                            horizon_hours = 2.0
                        elif "intraday" in hp_str or "day" in hp_str:
                            horizon_hours = 6.0
                        elif "swing" in hp_str:
                            horizon_hours = 24.0

                if horizon_hours is None:
                    reval = getattr(proposal, "reevaluation_trigger", None)
                    if isinstance(reval, str) and reval.strip():
                        try:
                            import json

                            reval_dict = json.loads(reval)
                            if isinstance(reval_dict, dict) and "bars" in reval_dict:
                                horizon_hours = float(reval_dict["bars"])
                        except Exception as exc:
                            logger.debug("Ignoring malformed reevaluation_trigger JSON: %s", exc)

                if horizon_hours is None:
                    adr_tp = getattr(proposal, "adr_tp_pct_used", None)
                    if adr_tp is not None and 0.0 < float(adr_tp) <= 0.6:
                        horizon_hours = 6.0

            hours_per_bar_map = {
                "M1": 1.0 / 60.0,
                "M5": 5.0 / 60.0,
                "M15": 0.25,
                "M30": 0.5,
                "H1": 1.0,
                "H4": 4.0,
                "D1": 24.0,
                "W1": 168.0,
            }
            hours_per_bar = hours_per_bar_map.get(str(tf_lookup).upper(), 1.0)

            def _get_step_val(q_list: list[Any]) -> float:
                if not q_list or not isinstance(q_list, list):
                    return float("nan")
                if horizon_hours is not None:
                    horizon_steps = float(horizon_hours) / hours_per_bar
                    idx = max(0, min(int(round(horizon_steps)) - 1, len(q_list) - 1))
                    val = float(q_list[idx])
                else:
                    default_intraday = int(exp_gate_cfg.get("default_horizon_steps", 6))
                    idx = max(0, min(default_intraday - 1, len(q_list) - 1))
                    val = float(q_list[idx])
                return val

            if direction.lower() == "buy":
                if "q90" in q and q["q90"]:
                    q90 = float(q["q90"][-1])
                    if not math.isfinite(q90) or q90 <= 0.0:
                        return False, "TimesFM expectancy check failed: non-finite Q90 quantile (fail-closed)"
                    if tp > (q90 * 1.02):
                        return (
                            False,
                            f"Proposed TP ({tp}) exceeds TimesFM Q90 ceiling ({_fmt_quantile_price(q90, tp)}) by >2%. Mathematical expectancy negative.",
                        )
                if "q30" in q and q["q30"] and "q10" in q and q["q10"]:
                    q30 = _get_step_val(q["q30"])
                    q10 = _get_step_val(q["q10"])
                    if not math.isfinite(q30) or not math.isfinite(q10):
                        return False, "TimesFM expectancy check failed: non-finite Q10/Q30 quantiles (fail-closed)"
                    if sl > q30 and (entry - sl) < max(0.0, entry - q10) * noise_buffer_ratio:
                        return (
                            False,
                            f"Proposed SL ({sl}) is inside high-probability noise cone (> Q30 {_fmt_quantile_price(q30, sl)}).",
                        )
            elif direction.lower() == "sell":
                if "q10" in q and q["q10"]:
                    q10 = float(q["q10"][-1])
                    if not math.isfinite(q10) or q10 <= 0.0:
                        return False, "TimesFM expectancy check failed: non-finite Q10 quantile (fail-closed)"
                    if tp < (q10 * 0.98):
                        return (
                            False,
                            f"Proposed TP ({tp}) falls below TimesFM Q10 floor ({_fmt_quantile_price(q10, tp)}) by >2%. Mathematical expectancy negative.",
                        )
                if "q70" in q and q["q70"] and "q90" in q and q["q90"]:
                    q70 = _get_step_val(q["q70"])
                    q90 = _get_step_val(q["q90"])
                    if not math.isfinite(q70) or not math.isfinite(q90):
                        return False, "TimesFM expectancy check failed: non-finite Q70/Q90 quantiles (fail-closed)"
                    if sl < q70 and (sl - entry) < max(0.0, q90 - entry) * noise_buffer_ratio:
                        return (
                            False,
                            f"Proposed SL ({sl}) is inside high-probability noise cone (< Q70 {_fmt_quantile_price(q70, sl)}).",
                        )

            return True, "TimesFM expectancy passed (target within Q10-Q90 cone)"
        except Exception as e:
            logger.error(f"[{symbol}] TimesFM expectancy check error (fail-closed): {e}")
            return False, f"TimesFM expectancy check failed (fail-closed): {e}"

    async def check_analysis_quality_scores(
        self, analysis: Any, session: Any | None = None, as_of: Any | None = None
    ) -> tuple[bool, str]:
        """Validate that analysis has required quality scores before execution."""
        if analysis is None:
            return (False, "No analysis object provided")

        settings = self._host_settings()
        decision_source = str(getattr(analysis, "decision_source", "") or "")
        trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
        min_confidence = float(trading_cfg.get("auto_execute_min_confidence", DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE))
        source_strategy_id = getattr(analysis, "source_strategy_id", None)
        eff_slot = (
            MACRO_COUNCIL_SLOT if is_macro_council_source(source_strategy_id, decision_source) else source_strategy_id
        )
        min_rr_ratio = float(resolve_effective_min_rr(settings, source_strategy_id=eff_slot))
        min_confluence = int(trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE))

        if session and getattr(analysis, "symbol", None):
            try:
                import inspect

                from monika.domain.ports import (
                    get_default_adaptive_risk_policy,
                    get_default_unified_threshold_calculator,
                )

                eff_thresh = None
                reason = ""
                unified_calc = get_default_unified_threshold_calculator()
                if unified_calc is not None:
                    sig_u = inspect.signature(unified_calc)
                    u_kwargs: dict[str, Any] = {}
                    if "as_of" in sig_u.parameters:
                        u_kwargs["as_of"] = as_of
                    if "is_backtest" in sig_u.parameters:
                        u_kwargs["is_backtest"] = as_of is not None
                    if "source_strategy_id" in sig_u.parameters:
                        u_kwargs["source_strategy_id"] = getattr(analysis, "source_strategy_id", None)
                    eff_thresh, reason = await unified_calc(session, analysis.symbol, settings, **u_kwargs)
                else:
                    policy = get_default_adaptive_risk_policy(settings)
                    if policy is not None:
                        sig = inspect.signature(policy.get_effective_threshold)
                        if "as_of" in sig.parameters:
                            eff_thresh, reason = await policy.get_effective_threshold(
                                session, analysis.symbol, as_of=as_of
                            )
                        else:
                            eff_thresh, reason = await policy.get_effective_threshold(session, analysis.symbol)
                if eff_thresh is not None:
                    min_confluence = int(eff_thresh)
                    logger.debug(f"[{analysis.symbol}] RiskGate unified threshold: {eff_thresh} ({reason})")
            except Exception as e:
                logger.debug(f"Unified threshold lookup in RiskGate non-fatal: {e}")

        council_scorecard = extract_macro_council_scorecard(analysis)
        passed, reason = evaluate_analysis_scorecard(
            decision_source=decision_source,
            quant_scorecard=extract_quant_scorecard(analysis),
            confluence_score=getattr(analysis, "confluence_score", None),
            priced_in_score=getattr(analysis, "priced_in_score", None),
            min_confidence=min_confidence,
            min_rr_ratio=min_rr_ratio,
            min_confluence=min_confluence,
            macro_council_scorecard=council_scorecard,
        )
        if not passed:
            return False, reason

        if is_macro_council_source(source_strategy_id, decision_source):
            analysis_direction = str(getattr(analysis, "decision", "") or "").lower()
            sc_dir = str((council_scorecard or {}).get("direction", "")).lower()
            if analysis_direction in ("buy", "sell") and sc_dir and analysis_direction != sc_dir:
                return (
                    False,
                    f"macro_council_scorecard direction {sc_dir} does not match analysis decision "
                    f"{analysis_direction}. Execution blocked.",
                )
            return True, f"macro_regime_council_signal_passed ({reason})"

        if is_quantitative_source(decision_source):
            scorecard = extract_quant_scorecard(analysis) or {}
            confidence_raw = getattr(analysis, "confidence", None)
            if isinstance(confidence_raw, bool) or not isinstance(confidence_raw, (int, float, str)):
                return False, f"{decision_source or 'quantitative'} signal confidence is missing/non-finite."
            try:
                confidence = float(confidence_raw)
            except TypeError, ValueError:
                return False, f"{decision_source or 'quantitative'} signal confidence is missing/non-finite."
            if not math.isfinite(confidence) or confidence < min_confidence:
                return (
                    False,
                    f"{decision_source or 'quantitative'} signal confidence {confidence_raw} < {min_confidence:.2f}.",
                )

            analysis_direction = str(getattr(analysis, "decision", "") or "").lower()
            scorecard_direction = str(scorecard.get("direction", "")).lower()
            if analysis_direction in ("buy", "sell") and analysis_direction != scorecard_direction:
                return (
                    False,
                    f"quant_scorecard direction {scorecard_direction} does not match analysis decision "
                    f"{analysis_direction}. Execution blocked.",
                )

            return True, (f"{decision_source or 'quantitative'}_quantitative_signal_passed ({reason})")

        return True, reason

    async def check_edge_status_not_paused(self, session: Any, is_backtest: bool = False) -> tuple[bool, str]:
        if is_backtest:
            return (True, "ok")
        if session is None:
            return (False, "edge_status_unverifiable_no_session")

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return (False, "edge_status_unverifiable_no_provider")

        cfg_val = await repo.get_system_config_value("trading_paused", default=None, session=session)
        if isinstance(cfg_val, str) and cfg_val.split(":", 1)[0].strip().lower() == "true":
            reason = (
                cfg_val.split(":", 1)[1] if ":" in cfg_val else "No statistical edge detected (EdgeTracker auto-pause)"
            )
            return (False, f"EdgeTracker auto-pause active: {reason}")
        return (True, "ok")

    async def check_evidence_gate(
        self,
        session: Any,
        symbol: str,
        analysis: Any | None = None,
        is_backtest: bool = False,
    ) -> tuple[bool, str]:
        """Subsystem 5: Strategy Evidence Store Gate."""
        if is_backtest:
            return True, "Evidence gate skipped for backtest"

        if analysis is None:
            return False, "Evidence gate rejected: analysis is missing (fail-closed)."

        try:
            from monika.domain.ports import get_default_evidence_store

            dec_source = getattr(analysis, "decision_source", None)
            strat_id = getattr(analysis, "source_strategy_id", None) or getattr(analysis, "strategy_id", None)

            if not is_quantitative_source(dec_source) and not is_concordant_source(dec_source):
                if (
                    not strat_id
                    or strat_id in ("general", "default", AI_DISCRETIONARY_SLOT)
                    or str(strat_id).startswith("ENGINE_")
                    or "POI_" in str(strat_id)
                ):
                    return True, "Evidence gate: discretionary analysis permitted without quant backtest"

            regime = (
                getattr(analysis, "market_regime_at_analysis", None)
                or getattr(analysis, "market_regime", "UNKNOWN")
                or "UNKNOWN"
            )

            ev_store = get_default_evidence_store()
            if ev_store is None:
                return False, "Evidence gate rejected: evidence store unavailable (fail-closed)."

            try:
                is_valid, reason = ev_store.validate_strategy_for_trade(strat_id, regime, symbol=symbol)
            except TypeError:
                is_valid, reason = ev_store.validate_strategy_for_trade(strat_id, regime)
            if not is_valid:
                return False, f"EvidenceStore rejected trade: {reason}"
        except Exception as e:
            logger.warning(f"[{symbol}] Evidence gate check failed: {e}")
            return False, f"evidence_gate_check_failed: {e}"

        return True, "Strategy passed regime evidence verification"

    async def check_bounded_mandate(
        self,
        session: Any,
        symbol: str,
        sizing: Any,
        as_of: Any | None = None,
        simulated_positions: list[Any] | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """Subsystem 7: Bounded Mandate Contract Gate."""
        from monika.domain.risk.approval_hub import get_approval_hub

        hub = get_approval_hub()

        if not hub.has_mandate_policy():
            return True, "No operator mandate registered; mandate enforcement dormant"

        open_count = len(simulated_positions) if simulated_positions is not None else 0
        current_daily_dd_pct: float | None = None
        if simulated_positions is None and session:
            try:
                repo = self._resolve_risk_provider(session)
                if repo is None:
                    return False, "Bounded mandate check failed (RiskDataProvider unavailable)"
                open_count = int(await repo.count_open_positions(is_paper=is_paper, session=session) or 0)
                if hasattr(repo, "get_recent_drawdown"):
                    dd_val = await repo.get_recent_drawdown(is_paper=bool(is_paper), session=session)
                    if isinstance(dd_val, (int, float)) and math.isfinite(float(dd_val)) and float(dd_val) >= 0.0:
                        current_daily_dd_pct = float(dd_val)
            except Exception as e:
                logger.error(f"Bounded mandate position count query failed (fail-closed): {e}", exc_info=True)
                return False, f"Bounded mandate check failed (open positions query error): {e}"

        raw_rpct = getattr(sizing, "risk_percent", None)
        try:
            risk_pct = float(raw_rpct) if raw_rpct is not None else 1.0
        except TypeError, ValueError:
            risk_pct = float("nan")
        if not math.isfinite(risk_pct) or risk_pct < 0:
            return False, f"Bounded mandate rejected: non-finite risk_percent={raw_rpct!r}"

        raw_lev = getattr(sizing, "leverage", None)
        if raw_lev is None:
            leverage = 1.0
        elif isinstance(raw_lev, (int, float)):
            leverage = float(raw_lev)
        else:
            leverage = 1.0
        if not math.isfinite(leverage) or leverage <= 0:
            return False, f"Bounded mandate rejected: non-finite leverage={raw_lev!r}"

        check_ts = None
        if as_of is not None:
            check_ts = as_of.timestamp() if hasattr(as_of, "timestamp") else float(as_of)

        return hub.validate_mandate(
            symbol=symbol,
            risk_pct=risk_pct,
            current_positions=open_count,
            leverage=leverage,
            as_of=check_ts,
            current_daily_drawdown_pct=current_daily_dd_pct,
        )

    # Backward-compatible aliases (until R5.4)
    _check_timesfm_expectancy = check_timesfm_expectancy
    _check_analysis_quality_scores = check_analysis_quality_scores
    _check_edge_status_not_paused = check_edge_status_not_paused
    _check_evidence_gate = check_evidence_gate
    _check_bounded_mandate = check_bounded_mandate


RiskIntelligenceChecksMixin = RiskIntelligenceChecks

__all__ = ["RiskIntelligenceChecks", "RiskIntelligenceChecksMixin"]
