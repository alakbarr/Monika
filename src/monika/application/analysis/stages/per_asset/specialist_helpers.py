# ==============================================================================
# File: analysis/stages/per_asset/specialist_pipeline.py
# ==============================================================================

import json
import logging
from typing import Any, Dict

import monika.core.primitives.clock as clock


def _get_clock():
    return clock


from monika.application.analysis.stages.per_asset.context_builder import (
    SPECIALIST_PROMPTS,
)
from monika.domain.ports.runtime_ports import (
    get_client_for_task,
)

logger = logging.getLogger("TradingAgent.PerAsset.SpecialistPipeline")

SENTIMENT_CONTRARIAN_DISCIPLINE = (
    "\n\nMANDATORY CONTRARIAN POSITIONING & CROWD EXHAUSTION SPECIALIST CALIBRATION:\n"
    "- You are a Contrarian Positioning & Crowd Exhaustion Specialist. Retail sentiment and news headlines chase "
    "recent price action and peak at exact Dealing Range extremes (pos > 0.65 Premium or pos < 0.35 Discount).\n"
    "- When headlines/retail are euphoric (bullish) after a rally into Premium (pos > 0.65) or priced_in_score >= 7, "
    "treat this as crowded long exhaustion (bearish or neutral), NOT trend-following bullish confirmation.\n"
    "- When headlines/retail are fearful/panicked (bearish) after a sell-off into Discount (pos < 0.35) or "
    "priced_in_score >= 7, treat this as crowded short exhaustion (bullish or neutral), NOT trend-following bearish confirmation.\n"
    "- Do NOT take contrarian stances against strong H4/D1 trends unless retail positioning is genuinely extreme "
    "(>= 72% one-sided long or short), Dealing Range position is at an extreme (pos > 0.65 or pos < 0.35), "
    "priced_in_score >= 7, or COT net positioning percentile is extreme (>= 85th or <= 15th).\n"
    "- When retail positioning is moderate (35%–68% long/short) in mid-range and COT is not at an extreme percentile, "
    'report directional_bias as "neutral" rather than fabricating a contrarian fade.'
)

if isinstance(SPECIALIST_PROMPTS, dict):
    if "technical" in SPECIALIST_PROMPTS:
        _tech_prompt_raw = str(SPECIALIST_PROMPTS["technical"])
        if "Ensure minimum 2:1 Reward-to-Risk" in _tech_prompt_raw:
            _tech_prompt_raw = _tech_prompt_raw.replace(
                "Ensure minimum 2:1 Reward-to-Risk",
                "Ensure minimum 1.50:1 Reward-to-Risk (matching intraday ADR bracket geometry)",
            )
        elif "1.50:1 Reward-to-Risk" not in _tech_prompt_raw:
            _tech_prompt_raw = (
                _tech_prompt_raw.rstrip()
                + "\n- Ensure minimum 1.50:1 Reward-to-Risk (matching intraday ADR bracket geometry)."
            )
        SPECIALIST_PROMPTS["technical"] = _tech_prompt_raw
    if "sentiment" in SPECIALIST_PROMPTS and "Contrarian Positioning & Crowd Exhaustion Specialist" not in str(
        SPECIALIST_PROMPTS["sentiment"]
    ):
        SPECIALIST_PROMPTS["sentiment"] = (
            str(SPECIALIST_PROMPTS["sentiment"]).rstrip() + SENTIMENT_CONTRARIAN_DISCIPLINE
        )


class _SpecialistPipelineHelpersComponent:
    """Mixin untuk eksekusi specialist debate pipeline dan verifikasi second opinion."""

    settings: Dict[str, Any]
    _specialist_weights_cache: Dict[str, Any]

    _SPECIALIST_KEY_MAP = {
        "technical": [
            "get_technical_indicators_D1",
            "get_technical_indicators_H4",
            "get_technical_indicators_H1",
            "get_atr_H4",
            "get_price_history_H4",
            "get_price_history_H1",
            "price_history_D1_recent",
            "get_swing_points_H4",
            "get_structure_breaks_H4",
            "get_smc_zones_H4",
            "get_fibonacci_levels_H4",
            "get_liquidity_sweep_context",
            "get_volume_profile_context",
            "get_volatility_regime_H4",
            "market_regime",
            "active_playbook_id",
            "playbook_screening",
            "structure_breaks_D1",
            "smc_zones_D1",
            "timesfm_forecast",
            "market_chronicle",
            "recent_lessons",
            "pattern_similarity",
            "user_chart_workspace",
        ],
        "sentiment": [
            "cot_report",
            "cot_signals",
            "retail_sentiment",
            "fxssi_sentiment",
            "binance_sentiment",
            "myfxbook_sentiment",
            "fear_greed_index",
            "funding_rate",
            "crypto_funding_rates",
            "etf_flows",
            "eia_inventory",
            "eia_oil_inventory",
            "oil_inventory",
            "recent_news",
            "priced_in_subscores",
            "get_fundamental_brief",
            "get_fibonacci_levels_H4",
            "dealing_range_pos",
            "orderbook_imbalance",
            "cvd",
            "volume_delta",
            "cvd_divergence",
            "market_chronicle",
            "recent_lessons",
            "market_regime",
            "user_market_intel",
        ],
        "macro": [
            "get_fundamental_brief",
            "get_dxy",
            "get_economic_calendar",
            "get_market_session",
            "get_macro_bias_score",
            "priced_in_subscores",
            "recent_news",
            "market_chronicle",
            "recent_lessons",
            "user_market_intel",
            "interest_rates",
            "get_interest_rates",
            "fedwatch_probabilities",
            "get_fedwatch_probabilities",
            "central_bank_expectations",
            "get_central_bank_expectations",
            "bond_yield_spreads",
            "get_bond_yield_spreads",
            "treasury_yields",
            "get_treasury_yields",
            "timesfm_forecast",
        ],
    }

    async def _get_specialist_reliability_cached(self, session) -> dict:
        """Full reliability dict per specialist: {trust_weight, chronically_unreliable, accuracy_pct, total}."""

        now = _get_clock().now()
        cache = self._specialist_weights_cache
        if cache["weights"] and cache["ts"] and (now - cache["ts"]).total_seconds() < 6 * 3600:
            return cache["weights"]
        try:
            from monika.application.analytics.specialist_tracker import compute_specialist_reliability

            data = await compute_specialist_reliability(session)
            specialists = data.get("specialists", {})
        except Exception as e:
            logger.debug(f"Specialist reliability fetch failed, using defaults: {e}")
            specialists = {}
        defaults = {
            "technical": {"trust_weight": 1.0, "chronically_unreliable": False},
            "sentiment": {"trust_weight": 0.7, "chronically_unreliable": False},
            "macro": {"trust_weight": 1.0, "chronically_unreliable": False},
        }
        final = {name: specialists.get(name, default) for name, default in defaults.items()}
        self._specialist_weights_cache = {"weights": final, "ts": now}
        return final

    async def _get_specialist_trust_weights(self, session) -> dict:
        """Helper to get just the trust weights for injection into context."""
        rel = await self._get_specialist_reliability_cached(session)
        return {name: metrics["trust_weight"] for name, metrics in rel.items()}

    async def _run_second_opinion_check(self, session, symbol: str, analysis) -> dict:
        try:
            secondary = get_client_for_task("stage2_per_asset_secondary", self.settings)

            factors = []
            try:
                factors = json.loads(analysis.confluence_factors_json) if analysis.confluence_factors_json else []
            except Exception as exc:
                logger.debug("SpecialistHelpers confluence_factors_json parse skipped: %s", exc)
            entry_zone = {}
            try:
                entry_zone = json.loads(analysis.entry_zone) if analysis.entry_zone else {}
            except Exception as exc:
                logger.debug("SpecialistHelpers entry_zone JSON parse skipped: %s", exc)
            entry_px = entry_zone.get("price") or analysis.price_at_analysis
            rr = None
            if entry_px and analysis.stop_loss and analysis.take_profit:
                sl_d = abs(entry_px - analysis.stop_loss)
                tp_d = abs(entry_px - analysis.take_profit)
                rr = round(tp_d / sl_d, 2) if sl_d > 0 else None

            structured_summary = {
                "symbol": symbol,
                "decision": analysis.decision,
                "confluence_score": analysis.confluence_score,
                "confluence_factors": factors,
                "priced_in_score": analysis.priced_in_score,
                "entry": entry_px,
                "stop_loss": analysis.stop_loss,
                "take_profit": analysis.take_profit,
                "rr_ratio": rr,
                "invalidation": analysis.invalidation,
                "rationale_excerpt": (analysis.rationale or "")[:800],
            }
            SECOND_OPINION_SCHEMA = {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "disagreement_category": {
                        "type": "string",
                        "enum": [
                            "none",
                            "weak_rr",
                            "sl_too_tight",
                            "confluence_overstated",
                            "priced_in_risk_ignored",
                            "macro_conflict",
                            "other",
                        ],
                    },
                    "agree": {"type": "boolean"},
                },
                "required": ["reason", "disagreement_category", "agree"],
            }
            from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

            min_rr = float(self.settings.get("trading", {}).get("risk", {}).get("min_rr_ratio", 1.5))
            base_sys = (
                "You are a skeptical second-opinion risk reviewer. Independently sanity-check "
                f"this trade using ONLY the structured facts given. Set agree=false (and specify the exact disagreement_category and quantitative reason) if: R:R < {min_rr:.1f}, "
                "confluence_score seems unsupported by listed factors, priced_in_score >= 7 without "
                "clear justification in rationale, or rationale contradicts SL/TP direction. Otherwise set agree=true and disagreement_category='none'."
            )
            anchored_sys = PromptCompiler.compile_role_system_prompt(
                base_sys,
                task_role="stage2_per_asset_secondary",
                client=secondary,
                settings=self.settings,
                domain_profile="trading",
            )
            result = await secondary.classify_json(
                prompt=f"Trade proposal:\n{json.dumps(structured_summary, indent=2)}",
                system_prompt=anchored_sys,
                schema=SECOND_OPINION_SCHEMA,
            )
            return result or {
                "agree": False,
                "disagreement_category": "error",
                "reason": "second_opinion_call_failed",
            }
        except Exception as e:
            logger.warning(f"[{symbol}] Second opinion check failed (fail-closed): {e}")
            return {"agree": False, "disagreement_category": "error", "reason": f"error_defaulting_disagree: {e}"}

    def _build_structured_specialist_view(self, raw_bundle_data: dict, specialist: str) -> str:
        import copy as _copy
        import json as _json

        keys = self._SPECIALIST_KEY_MAP.get(specialist, [])
        slice_data = {k: _copy.deepcopy(v) for k, v in raw_bundle_data.items() if k in keys and v is not None}

        if not slice_data:
            return "(no structured data available for this specialist — flag low confidence)"

        if specialist == "sentiment":
            has_valid_data = False
            for k, v in slice_data.items():
                v_str = str(v).lower()
                if not ("error" in v_str or "not found" in v_str or "unavailable" in v_str or "failed" in v_str):
                    has_valid_data = True
                    break
            if not has_valid_data:
                return "(no structured data available for this specialist — flag low confidence)"

        # LSS Micro-Pruning for technical specialist: summarize large OHLCV bar lists
        if specialist == "technical":
            for h_key in ("get_price_history_H4", "get_price_history_H1", "price_history_D1_recent"):
                val = slice_data.get(h_key)
                bars = None
                is_dict_wrapper = False
                if isinstance(val, list) and len(val) > 10:
                    bars = val
                elif isinstance(val, dict) and isinstance(val.get("bars"), list) and len(val["bars"]) > 10:
                    bars = val["bars"]
                    is_dict_wrapper = True

                if bars:
                    try:
                        closes = [float(b.get("close", 0)) for b in bars if isinstance(b, dict)]
                        highs = [float(b.get("high", 0)) for b in bars if isinstance(b, dict)]
                        lows = [float(b.get("low", 0)) for b in bars if isinstance(b, dict)]
                        extrema = {
                            "period_high": max(highs) if highs else None,
                            "period_low": min(lows) if lows else None,
                            "net_change": round(closes[-1] - closes[0], 5) if len(closes) >= 2 else 0,
                            "total_bars_available": len(bars),
                        }
                        compacted = {"summary_extrema": extrema, "recent_10_bars": bars[-10:]}
                        if is_dict_wrapper:
                            slice_data[h_key]["bars"] = compacted
                        else:
                            slice_data[h_key] = compacted
                    except Exception:
                        if is_dict_wrapper:
                            slice_data[h_key]["bars"] = bars[-10:]
                        else:
                            slice_data[h_key] = bars[-10:]

        return _json.dumps(slice_data, separators=(",", ":"), default=str)


def _normalize_specialist_bias(raw_bias: Any) -> str:
    """Normalize a specialist vote or string bias into 'bullish', 'bearish', or 'neutral'."""
    if isinstance(raw_bias, dict):
        raw_str = str(raw_bias.get("directional_bias") or raw_bias.get("bias") or "").lower().strip()
    elif hasattr(raw_bias, "bias"):
        raw_str = str(getattr(raw_bias, "bias") or "").lower().strip()
    else:
        raw_str = str(raw_bias or "").lower().strip()
    if raw_str in ("bullish", "strong_bullish", "buy", "long"):
        return "bullish"
    if raw_str in ("bearish", "strong_bearish", "sell", "short"):
        return "bearish"
    return "neutral"


def format_specialist_consensus_summary(summary: Dict[str, Any]) -> str:
    """Format human-readable specialist consensus summary highlighting synergy vs crowding."""
    biases = summary.get("biases", {})
    t_b = str(biases.get("technical", "neutral")).upper()
    m_b = str(biases.get("macro", "neutral")).upper()
    s_b = str(biases.get("sentiment", "neutral")).upper()
    synergy = str(summary.get("synergy_state", "neutral_or_mixed"))
    dom = str(summary.get("dominant_bias", "neutral")).upper()

    if synergy == "uncrowded_institutional_synergy":
        badge = "UNCROWDED_INSTITUTIONAL_SYNERGY"
        guidance = (
            f"High-Conviction Institutional Synergy ({dom}): Technical & Macro align ({t_b}) "
            f"while Sentiment remains uncrowded ({s_b})."
        )
    elif synergy == "institutional_contrarian_synergy":
        badge = "INSTITUTIONAL_CONTRARIAN_SYNERGY"
        guidance = (
            f"Prime Institutional Value Synergy ({dom}): Technical, Macro, and Contrarian Sentiment "
            f"align with Dealing Range reversal value ({t_b}). Fading crowd sentiment at structural extreme."
        )
    elif synergy == "institutional_alignment":
        badge = "INSTITUTIONAL_ALIGNMENT"
        guidance = (
            f"Unanimous Institutional Alignment ({dom}): Technical, Macro, and Sentiment agree ({t_b}) "
            f"with no retail/COT crowding extreme detected."
        )
    elif synergy == "crowded_unanimous_exhaustion":
        badge = "CROWDED_3_OF_3_CAUTION"
        guidance = (
            f"Crowded 3-of-3 Caution ({dom}): Technical, Macro, and Sentiment are unanimously {t_b}. "
            f"Guard against late-stage trend exhaustion."
        )
    elif synergy == "crowded_tech_sent_trap_vs_macro":
        badge = "CROWDED_TECH_SENT_TRAP_VS_MACRO"
        guidance = (
            f"Crowded Tech/Sentiment Trap vs Macro ({dom}): Technical & Sentiment align ({t_b}) "
            f"against opposing Macro ({m_b}). High false-breakout / retail trap risk."
        )
    elif synergy == "technical_macro_conflict":
        badge = "TECHNICAL_MACRO_CONFLICT"
        guidance = f"Direct Institutional Conflict: Technical ({t_b}) opposes Macro ({m_b})."
    else:
        badge = "NEUTRAL_OR_MIXED_CONSENSUS"
        guidance = f"Mixed/Neutral Specialist Posture: Technical={t_b}, Macro={m_b}, Sentiment={s_b}."

    return (
        f"[SPECIALIST SYNERGY STATE: {badge} | consensus={summary.get('consensus')} | "
        f"synergy_state={synergy}] {guidance}"
    )


def compute_specialist_consensus_summary(
    biases: Dict[str, Any],
    dealing_range_pos: float | None = None,
    retail_long_pct: float | None = None,
    cot_extreme: str | bool | None = None,
) -> Dict[str, Any]:
    """Compute specialist consensus and institutional synergy classification (SSOT helper)."""
    src = biases.get("biases") if isinstance(biases, dict) and isinstance(biases.get("biases"), dict) else biases
    if not isinstance(src, dict):
        src = {}

    tech_b = _normalize_specialist_bias(src.get("technical"))
    macro_b = _normalize_specialist_bias(src.get("macro"))
    sent_raw = src.get("sentiment") if "sentiment" in src else src.get("news_sentiment")
    sent_b = _normalize_specialist_bias(sent_raw)

    triple = (tech_b, macro_b, sent_b)
    bull_count = sum(1 for b in triple if b == "bullish")
    bear_count = sum(1 for b in triple if b == "bearish")
    unanimous = tech_b in ("bullish", "bearish") and tech_b == macro_b == sent_b
    majority = bull_count >= 2 or bear_count >= 2

    if tech_b in ("bullish", "bearish") and tech_b == macro_b:
        dominant_bias = tech_b
        if sent_b != tech_b:
            synergy_state = "uncrowded_institutional_synergy"
            consensus_label = "majority_agreement"
        else:
            is_contrarian_value = dealing_range_pos is not None and (
                (dominant_bias == "bearish" and dealing_range_pos >= 0.60)
                or (dominant_bias == "bullish" and dealing_range_pos <= 0.40)
            )
            if is_contrarian_value:
                synergy_state = "institutional_contrarian_synergy"
                consensus_label = "unanimous_institutional_reversal"
            elif retail_long_pct is not None or cot_extreme is not None:
                is_retail_crowded = (
                    dominant_bias == "bullish" and retail_long_pct is not None and float(retail_long_pct) > 70.0
                ) or (dominant_bias == "bearish" and retail_long_pct is not None and float(retail_long_pct) < 30.0)
                is_cot_crowded = cot_extreme is True or (
                    isinstance(cot_extreme, str) and cot_extreme.lower() == f"crowded_{dominant_bias}"
                )
                if is_retail_crowded or is_cot_crowded:
                    synergy_state = "crowded_unanimous_exhaustion"
                    consensus_label = "unanimous_agreement"
                else:
                    synergy_state = "institutional_alignment"
                    consensus_label = "unanimous_agreement"
            else:
                synergy_state = "crowded_unanimous_exhaustion"
                consensus_label = "unanimous_agreement"
    elif tech_b in ("bullish", "bearish") and macro_b in ("bullish", "bearish") and tech_b != macro_b:
        if tech_b == sent_b:
            synergy_state = "crowded_tech_sent_trap_vs_macro"
            dominant_bias = tech_b
            consensus_label = "majority_agreement"
        else:
            synergy_state = "technical_macro_conflict"
            if bull_count >= 2:
                dominant_bias = "bullish"
                consensus_label = "majority_agreement"
            elif bear_count >= 2:
                dominant_bias = "bearish"
                consensus_label = "majority_agreement"
            else:
                dominant_bias = "neutral"
                consensus_label = "split_conflict"
    else:
        synergy_state = "neutral_or_mixed"
        if bull_count >= 2:
            dominant_bias = "bullish"
            consensus_label = "majority_agreement"
        elif bear_count >= 2:
            dominant_bias = "bearish"
            consensus_label = "majority_agreement"
        else:
            dominant_bias = (
                tech_b
                if tech_b in ("bullish", "bearish")
                else (macro_b if macro_b in ("bullish", "bearish") else "neutral")
            )
            consensus_label = "no_consensus"

    summary: Dict[str, Any] = {
        "consensus": consensus_label,
        "unanimous_agreement": unanimous,
        "majority_agreement": majority,
        "synergy_state": synergy_state,
        "dominant_bias": dominant_bias,
        "dominant_direction": dominant_bias,
        "biases": {"technical": tech_b, "macro": macro_b, "sentiment": sent_b},
        "dealing_range_pos": dealing_range_pos,
    }
    summary["formatted_summary"] = format_specialist_consensus_summary(summary)
    return summary


def attach_pretriage_snapshot(symbol: str, raw_bundle_data: Any) -> None:
    """Attach a typed Stage2Bundle pretriage snapshot onto raw_bundle_data in place."""
    if isinstance(raw_bundle_data, dict):
        from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle

        raw_bundle_data.setdefault(
            "pretriage_snapshot", Stage2Bundle.from_raw_tools(symbol, raw_bundle_data).to_pretriage_snapshot()
        )


_SpecialistPipelineHelpersMixin = _SpecialistPipelineHelpersComponent
