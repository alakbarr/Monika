# ==============================================================================
# File: analysis/stages/per_asset/specialist_pipeline.py
# ==============================================================================

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import monika.core.primitives.clock as clock


def _get_clock():
    return clock


from monika.application.analysis.stages.per_asset.context_builder import (
    SPECIALIST_PROMPTS,
    SYMBOL_TO_COT,
    _render_specialist_prompt,
)
from monika.application.analysis.stages.per_asset.specialist_council import (
    compute_specialist_consensus_summary,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.runtime_ports import (
    clamp_thinking_budget_to_answer_room,
    extract_and_parse_json,
    get_adaptive_thinking_allocator_cls,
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
        from datetime import datetime, timezone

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


_SpecialistPipelineHelpersMixin = _SpecialistPipelineHelpersComponent
