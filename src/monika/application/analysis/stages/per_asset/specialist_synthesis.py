"""Specialist report distillation and blackboard synthesis helper."""

import json
import logging
import math
from typing import Any, Dict

from monika.application.agent.harness.anti_slop_gate import smart_distill_text

logger = logging.getLogger("TradingAgent.PerAsset.SpecialistPipeline")


async def synthesize_specialist_reports(
    pipeline: Any,
    *,
    session: Any,
    symbol: str,
    raw_bundle_data: Any,
    tech_res: Any,
    sent_res: Any,
    macro_res: Any,
    specialist_biases: Dict[str, Any],
    specialist_trust: Dict[str, float],
    consensus_summary: Dict[str, Any],
    extra_context_str: str,
) -> str:
    """Distill specialist outputs, attach trust weights, and update blackboard."""
    self = pipeline

    def _distill_specialist_report(rep: Any, max_chars: int = 2000) -> str:
        if not isinstance(rep, dict):
            return smart_distill_text(str(rep), max_chars=max_chars)
        raw_summary = str(rep.get("analysis") or rep.get("summary") or rep.get("rationale") or "")
        distilled = {
            "bias": rep.get("directional_bias", "NEUTRAL"),
            "conf": rep.get("confidence", "LOW"),
            "invalidation": rep.get("invalidation_condition"),
            "dxy_alignment": rep.get("dxy_alignment"),
            "priced_in_risk": rep.get("priced_in_risk"),
            "cot": rep.get("cot_net_position"),
            "retail": rep.get("retail_positioning"),
            "zone": rep.get("recommended_entry_zone") or rep.get("nearest_entry_zone"),
            "sl": rep.get("structural_sl"),
            "signals": (rep.get("key_signals") or rep.get("signals") or rep.get("key_evidence") or [])[:5],
            "summary": smart_distill_text(raw_summary, max_chars=max_chars),
        }
        # Drop None / empty entries to minimize tokens
        compact = {k: v for k, v in distilled.items() if v}
        return json.dumps(compact, ensure_ascii=False)

    extra_context_str += "\n\n--- SPECIALIST REPORTS ---\n"
    extra_context_str += f"[Technical Analyst — Bias: {specialist_biases.get('technical', 'unknown').upper()}]:\n{_distill_specialist_report(tech_res)}\n\n"
    extra_context_str += f"[Sentiment Analyst — Bias: {specialist_biases.get('sentiment', 'unknown').upper()}]:\n{_distill_specialist_report(sent_res)}\n\n"
    extra_context_str += f"[Macro Analyst — Bias: {specialist_biases.get('macro', 'unknown').upper()}]:\n{_distill_specialist_report(macro_res)}\n\n"
    extra_context_str += f"{consensus_summary['formatted_summary']}\n"

    t_weight = specialist_trust.get("technical", 1.0)
    m_weight = specialist_trust.get("macro", 1.0)
    s_weight = specialist_trust.get("sentiment", 0.7)

    full_reliability = await self._get_specialist_reliability_cached(session)
    chronic_names = [
        n
        for n in ("technical", "sentiment", "macro")
        if full_reliability.get(n, {}).get("chronically_unreliable", False)
    ]
    chronic_notice = ""
    if chronic_names:
        chronic_notice = (
            f"\n SPECIALIST TIDAK DAPAT DIPERCAYA (akurasi historis <40% dari 20+ trade): "
            f"{', '.join(chronic_names)}. ABAIKAN arah/klaim dari specialist ini sepenuhnya dalam "
            f"sintesis — jangan biarkan pendapat mereka mempengaruhi keputusan akhir, treat their "
            f"report as if it were not provided.\n"
        )

    adjudication_framework = (
        f"\n## SYNTHESIS ADJUDICATION TRUST WEIGHTS\n"
        f"Technical Trust Weight: {t_weight:.2f} | Macro Trust Weight: {m_weight:.2f} | Sentiment Trust Weight: {s_weight:.2f}\n"
        f"{chronic_notice}\n"
    )
    extra_context_str += adjudication_framework

    # Subagent Blackboard Working Memory
    try:
        from monika.application.analysis.subagent_blackboard import SubagentBlackboard

        blackboard = SubagentBlackboard(symbol)
        if isinstance(raw_bundle_data, dict):
            blackboard.set_slot(
                "market_invariants",
                {
                    "price": raw_bundle_data.get("current_price"),
                    "atr": raw_bundle_data.get("atr"),
                    "dxy": raw_bundle_data.get("dxy"),
                    "vix": raw_bundle_data.get("vix"),
                },
            )
        if isinstance(tech_res, dict) and tech_res.get("status") != "FAILED":
            blackboard.set_slot("technical_poi", tech_res)
        if isinstance(sent_res, dict) and sent_res.get("status") != "FAILED":
            blackboard.set_slot("sentiment_positioning", sent_res)
        if isinstance(macro_res, dict) and macro_res.get("status") != "FAILED":
            blackboard.set_slot("macro_drivers", macro_res)

        bb_distilled = blackboard.export_distilled_context(max_tokens=600)
        if bb_distilled:
            extra_context_str += f"\n\n[SUBAGENT BLACKBOARD MEMORY]:\n{bb_distilled}\n"
    except Exception as bb_err:
        logger.debug(f"[{symbol}] Blackboard export non-fatal: {bb_err}")

    if self.settings.get("scenario_tree", {}).get("enabled", False):
        try:
            from monika.application.analysis.scenario_tree import ScenarioTreeEngine

            st_engine = ScenarioTreeEngine(self.settings)
            cur_p = 0.0
            if isinstance(raw_bundle_data, dict):
                for k in (
                    "get_technical_indicators_H4",
                    "get_technical_indicators_D1",
                    "get_technical_indicators_H1",
                    "get_technical_indicators",
                ):
                    t_val = raw_bundle_data.get(k)
                    if isinstance(t_val, dict):
                        ind = t_val.get("indicators", t_val)
                        if isinstance(ind, dict):
                            raw_val = ind.get("close") if ind.get("close") is not None else ind.get("price")
                            if raw_val is not None:
                                try:
                                    cur_p = float(raw_val)
                                    if cur_p > 0:
                                        break
                                except (ValueError, TypeError) as exc:
                                    logger.debug("Skipping non-numeric specialist synthesis price %s: %s", raw_val, exc)
                if cur_p <= 0:
                    for hk in (
                        "get_price_history_H4",
                        "get_price_history_H1",
                        "price_history_D1_recent",
                        "get_price_history",
                    ):
                        h_val = raw_bundle_data.get(hk)
                        if isinstance(h_val, dict) and h_val.get("bars"):
                            cur_p = float(h_val["bars"][-1].get("close", 0.0))
                            break
                        elif isinstance(h_val, list) and h_val:
                            last_bar = h_val[-1]
                            if isinstance(last_bar, dict) and "close" in last_bar:
                                cur_p = float(last_bar.get("close", 0.0))
                                break

            if cur_p > 0:
                d1_t = specialist_biases.get("technical", "NEUTRAL").upper()
                macro_b = specialist_biases.get("macro", "NEUTRAL").upper()

                cur_atr = cur_p * 0.005
                cur_rsi = None
                atr_candidate = raw_bundle_data.get("atr")
                if atr_candidate is not None:
                    try:
                        cur_atr = float(atr_candidate)
                    except (ValueError, TypeError) as exc:
                        logger.debug("Skipping non-numeric specialist synthesis ATR %s: %s", atr_candidate, exc)
                for k in (
                    "get_technical_indicators_H4",
                    "get_technical_indicators_D1",
                    "get_technical_indicators_H1",
                    "get_technical_indicators",
                ):
                    t_val = raw_bundle_data.get(k)
                    if isinstance(t_val, dict):
                        ind = t_val.get("indicators", t_val)
                        if isinstance(ind, dict):
                            if cur_atr == cur_p * 0.005:
                                raw_atr = ind.get("ATR_14") or ind.get("ATR") or ind.get("atr")
                                if isinstance(raw_atr, dict):
                                    raw_atr = raw_atr.get("value") or raw_atr.get("atr")
                                if raw_atr is not None:
                                    try:
                                        p_atr = float(raw_atr)
                                        if p_atr > 0:
                                            cur_atr = p_atr
                                    except (ValueError, TypeError) as exc:
                                        logger.debug("Skipping non-numeric specialist synthesis indicator ATR: %s", exc)
                            if cur_rsi is None:
                                raw_rsi = ind.get("RSI_14") or ind.get("RSI") or ind.get("rsi")
                                if isinstance(raw_rsi, dict):
                                    raw_rsi = raw_rsi.get("value") or raw_rsi.get("rsi")
                                if raw_rsi is not None:
                                    try:
                                        cur_rsi = float(raw_rsi)
                                    except (ValueError, TypeError) as exc:
                                        logger.debug("Skipping non-numeric specialist synthesis RSI: %s", exc)

                confluence = 8
                raw_c = raw_bundle_data.get("confluence_score") or (raw_bundle_data.get("prescreen_result") or {}).get(
                    "confluence_score"
                )
                if raw_c is not None:
                    try:
                        confluence = int(raw_c)
                    except (ValueError, TypeError) as exc:
                        logger.debug("Skipping non-integer specialist synthesis confluence: %s", exc)

                drift = 1.0
                raw_d = raw_bundle_data.get("spread_drift") or raw_bundle_data.get("spread_ratio")
                if raw_d is not None:
                    try:
                        drift = float(raw_d)
                    except (ValueError, TypeError) as exc:
                        logger.debug("Skipping non-numeric specialist synthesis drift: %s", exc)

                raw_tfm = raw_bundle_data.get("timesfm_forecast")
                tfm_skew: float | None = None
                if isinstance(raw_tfm, dict) and not raw_tfm.get("is_fallback", False):
                    cand_skew = raw_tfm.get("quantile_skew")
                    if (
                        isinstance(cand_skew, (int, float))
                        and not isinstance(cand_skew, bool)
                        and math.isfinite(float(cand_skew))
                    ):
                        tfm_skew = float(cand_skew)

                tree = st_engine.create_deterministic_tree(
                    symbol=symbol,
                    current_price=cur_p,
                    d1_trend=d1_t,
                    atr_14=cur_atr,
                    macro_bias=macro_b,
                    confluence_score=confluence,
                    spread_drift=drift,
                    rsi=cur_rsi,
                    timesfm_skew=tfm_skew,
                )
                extra_context_str += f"\n\n## SCENARIO TREE MULTI-HYPOTHESIS BRANCHING\n"
                extra_context_str += (
                    f"Expected Value: {tree.expected_value:.2f} | Scenario Decision: {tree.final_decision}\n"
                )
                for b_name, b_node in tree.branches.items():
                    extra_context_str += f"- {b_name.upper()}: Prob={b_node.probability:.0%}, RR={b_node.reward_risk_ratio:.1f}, Invalidation={b_node.invalidation_level:.5f}\n"
        except Exception as st_err:
            logger.debug(f"[{symbol}] Scenario tree generation non-fatal error: {st_err}")

    return extra_context_str
