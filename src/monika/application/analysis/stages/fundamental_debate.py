# ==============================================================================
# File: application/analysis/stages/fundamental_debate.py
# ==============================================================================

"""
Macro Debate Execution Helper for FundamentalStage.
Runs Bull/Bear/Judge adversarial multi-agent debate before finalizing macro briefs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any, Optional

from monika.domain.ports.runtime_ports import commit_session

logger = logging.getLogger("TradingAgent.FundamentalStage")


def _extract_dec2_conf(judge: dict[str, Any]) -> Optional[float]:
    for key in ("dec2_conf", "judge_confidence", "confidence"):
        raw = judge.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = float(raw)
        except ValueError, TypeError:
            continue
        if math.isfinite(val):
            return max(0.0, min(1.0, val))
    return None


def _should_run_macro_rebuttal(judge: dict[str, Any], settings: dict[str, Any]) -> tuple[bool, str]:
    """Conditional Round-2 macro rebuttal gate honoring trading.macro_conditional_rebuttal_enabled."""
    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    if isinstance(trading_cfg, dict) and not bool(trading_cfg.get("macro_conditional_rebuttal_enabled", True)):
        return False, "disabled_by_config"
    bull_score = int(judge.get("bull_arguments_score", 5) or 5)
    bear_score = int(judge.get("bear_arguments_score", 5) or 5)
    score_gap = abs(bull_score - bear_score)
    dec2_conf = _extract_dec2_conf(judge)
    if score_gap <= 2:
        return True, f"close_score_gap:{score_gap}"
    if dec2_conf is not None and dec2_conf < 0.55:
        return True, f"low_dec2_conf:{dec2_conf:.2f}"
    return False, f"decisive_consensus:gap={score_gap}"


async def run_macro_debate(stage_instance, session: Any, brief, prefetched_data: Optional[Any] = None) -> dict:
    """Menjalankan debate Bull/Bear/Judge macro. Dijalankan SEBELUM keputusan eskalasi
    difinalisasi, supaya kontradiksi yang ditemukan debate bisa memicu eskalasi ke Opus
    (bukan cuma pasif menurunkan confidence)."""
    outcome = {
        "ran": False,
        "rebuttal_ran": False,
        "rebuttal_reason": "not_evaluated",
        "winner": "TIE",
        "legacy_winner": "TIE",
        "escalation_required": False,
        "contradicts_usd_bias": False,
        "internal_hallucination": False,
    }
    if not stage_instance.settings.get("agent_architecture", {}).get("enable_debate", False):
        return outcome
    try:
        from monika.application.analysis.debate.macro_bear_analyst import run_bear_analyst
        from monika.application.analysis.debate.macro_bull_analyst import run_bull_analyst
        from monika.application.analysis.debate.macro_debate_validator import validate_macro_judge_output
        from monika.application.analysis.debate.macro_judge import run_macro_judge

        chronicle_bullets = ""
        try:
            from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

            c_writer = ChronicleWriter(stage_instance.settings)
            chronicle_bullets = await c_writer.get_condensed_chronicle_bullets(session, limit=4)
        except Exception as exc:
            logger.debug("FundamentalDebate chronicle bullets load skipped: %s", exc)
        context = "BRIEF SO FAR:\n" + (brief.structured_json or brief.content_markdown or "")
        if chronicle_bullets:
            context = f"ACTIVE MACRO CHRONICLE (Ongoing Structural Regimes):\n{chronicle_bullets}\n\n{context}"
        if prefetched_data:
            if isinstance(prefetched_data, str):
                try:
                    pref_dict = json.loads(prefetched_data)
                except Exception:
                    pref_dict = None
            else:
                pref_dict = prefetched_data

            if isinstance(pref_dict, dict):
                macro_blocks = []
                for k in (
                    "_tier1_executive_macro_terminal",
                    "interest_rates",
                    "central_bank_rates",
                    "cb_redline_diff",
                    "central_bank_expectations",
                    "dxy",
                    "dxy_regime",
                    "treasury_yields",
                    "bond_yield_spreads",
                    "bond_yields",
                    "sovereign_yield_spreads",
                    "yield_curve_regime_causal",
                    "real_yield_context",
                    "vix",
                    "fedwatch",
                    "fedwatch_comparison",
                    "cme_fedwatch",
                    "fed_net_liquidity_and_stress",
                    "economic_calendar",
                    "surprise_summary",
                    "cot_signals",
                    "cot_report",
                    "news_digest",
                    "cross_asset_momentum",
                    "gold_physical_radar",
                    "brent_crude",
                    "aggregated_sentiment",
                ):
                    if k in pref_dict:
                        v_str = json.dumps(pref_dict[k], default=str)
                        macro_blocks.append(f"[{k.upper()}]:\n{v_str[:2500]}")
                pref_str = "\n\n".join(macro_blocks) if macro_blocks else json.dumps(pref_dict, default=str)[:15000]
            else:
                pref_str = str(prefetched_data)[:15000]
            context = f"RAW PREFETCHED MACRO DATA (Ground Truth):\n{pref_str}\n\n{context}"
        # Run macro bull and bear analysts concurrently
        bull_res, bear_res = await asyncio.gather(
            run_bull_analyst(context, stage_instance.settings),
            run_bear_analyst(context, stage_instance.settings),
            return_exceptions=True,
        )
        if isinstance(bull_res, BaseException):
            logger.error(f"Macro bull analyst failed: {bull_res}")
            bull = {"error": str(bull_res)}
        else:
            bull = bull_res

        if isinstance(bear_res, BaseException):
            logger.error(f"Macro bear analyst failed: {bear_res}")
            bear = {"error": str(bear_res)}
        else:
            bear = bear_res

        executor = getattr(stage_instance, "tool_executor", None)
        if executor is None and session is not None:
            try:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                executor = ToolExecutor(session, stage_instance.settings)
            except Exception:
                executor = None

        try:
            judge_raw = await run_macro_judge(bull, bear, context, stage_instance.settings, tool_executor=executor)
        except TypeError:
            judge_raw = await run_macro_judge(bull, bear, context, stage_instance.settings)
        judge = validate_macro_judge_output(judge_raw, bull, bear)

        rebuttal_ran = False
        run_r2, r2_reason = _should_run_macro_rebuttal(judge, stage_instance.settings)
        if run_r2:
            rebuttal_ran = True
            r2_context = (
                f"{context}\n\n"
                f"[ROUND 2 MACRO REBUTTAL TRIGGERED: {r2_reason}]\n"
                f"ROUND 1 BULL THESIS:\n{json.dumps(bull, default=str)[:3000]}\n\n"
                f"ROUND 1 BEAR THESIS:\n{json.dumps(bear, default=str)[:3000]}\n\n"
                f"ROUND 1 JUDGE SUMMARY (Bull={judge.get('bull_arguments_score')}, "
                f"Bear={judge.get('bear_arguments_score')}, Winner={judge.get('winner')}):\n"
                f"{str(judge.get('rationale', ''))[:1500]}\n\n"
                "Directly rebut the strongest empirical flaw in the opposing Round 1 thesis using verified data."
            )
            bull_r2, bear_r2 = await asyncio.gather(
                run_bull_analyst(r2_context, stage_instance.settings),
                run_bear_analyst(r2_context, stage_instance.settings),
                return_exceptions=True,
            )
            for r2_res in (bull_r2, bear_r2):
                if isinstance(r2_res, asyncio.CancelledError):
                    raise r2_res
            if not isinstance(bull_r2, BaseException) and isinstance(bull_r2, dict) and "error" not in bull_r2:
                bull = bull_r2
            elif isinstance(bull_r2, BaseException):
                logger.warning("Macro bull R2 rebuttal failed (keeping R1): %s", bull_r2)
            if not isinstance(bear_r2, BaseException) and isinstance(bear_r2, dict) and "error" not in bear_r2:
                bear = bear_r2
            elif isinstance(bear_r2, BaseException):
                logger.warning("Macro bear R2 rebuttal failed (keeping R1): %s", bear_r2)
            try:
                judge_r2_raw = await run_macro_judge(
                    bull, bear, context, stage_instance.settings, tool_executor=executor
                )
            except TypeError:
                judge_r2_raw = await run_macro_judge(bull, bear, context, stage_instance.settings)
            judge = validate_macro_judge_output(judge_r2_raw, bull, bear)
        else:
            logger.info("Macro debate R2 rebuttal skipped (%s).", r2_reason)

        bull_str = json.dumps(bull, indent=2) if isinstance(bull, dict) else str(bull)
        bear_str = json.dumps(bear, indent=2) if isinstance(bear, dict) else str(bear)
        brief.debate_bull_thesis = bull_str
        brief.debate_bear_thesis = bear_str
        brief.debate_winner = judge.get("winner", "TIE")
        brief.debate_escalation_required = judge.get("escalation_required", False)

        outcome.update(
            {
                "ran": True,
                "rebuttal_ran": rebuttal_ran,
                "rebuttal_reason": r2_reason,
                "winner": brief.debate_winner,
                "legacy_winner": judge.get("legacy_winner", "TIE"),
                "dxy_bias": judge.get("dxy_bias", "NEUTRAL"),
                "risk_asset_bias": judge.get("risk_asset_bias", "NEUTRAL"),
                "bull_score": judge.get("bull_arguments_score", 5),
                "bear_score": judge.get("bear_arguments_score", 5),
                "escalation_required": brief.debate_escalation_required,
                "internal_hallucination": judge.get("internal_hallucination_detected", False),
            }
        )

        from monika.application.analysis.stages.fundamental_stage_helpers import ensure_brief_attached_and_loaded

        brief = await ensure_brief_attached_and_loaded(session, brief)
        if brief.structured_json:
            b_data = json.loads(brief.structured_json)
            b_data["debate_winner"] = brief.debate_winner
            b_data["debate_winner_legacy"] = judge.get("legacy_winner", "TIE")
            b_data["debate_rebuttal_ran"] = rebuttal_ran
            b_data["debate_rebuttal_reason"] = r2_reason
            b_data["debate_bull_thesis"] = bull
            b_data["debate_bear_thesis"] = bear
            b_data["debate_bull_score"] = judge.get("bull_arguments_score", 5)
            b_data["debate_bear_score"] = judge.get("bear_arguments_score", 5)
            b_data["debate_rationale"] = judge.get("rationale", "")
            b_data["dxy_bias_from_judge"] = judge.get("dxy_bias", "NEUTRAL")
            b_data["risk_asset_bias_from_judge"] = judge.get("risk_asset_bias", "NEUTRAL")
            b_data["debate_hallucination_detected"] = judge.get("internal_hallucination_detected", False)

            if judge.get("internal_hallucination_detected"):
                reasons_str = "; ".join(judge.get("hallucination_reasons", []))
                b_data["macro_narrative"] = b_data.get("macro_narrative", "") + (
                    f"\n\n[SYSTEM: Macro debate judge output contains internal inconsistencies: {reasons_str}. "
                    f"Confidence penalized and escalated.]"
                )
                brief.confidence = min(brief.confidence or 0.7, 0.65)

            from monika.domain.market.bias_utils import normalize_bias

            norm_dxy = normalize_bias(judge.get("dxy_bias"))
            norm_usd = normalize_bias(b_data.get("currency_bias", {}).get("USD"))
            if (norm_dxy == "bullish" and norm_usd == "bearish") or (norm_dxy == "bearish" and norm_usd == "bullish"):
                outcome["contradicts_usd_bias"] = True
                b_data["macro_narrative"] = b_data.get("macro_narrative", "") + (
                    f"\n\n[SYSTEM: Macro debate judge concluded DXY bias={norm_dxy}, while "
                    f"currency_bias['USD']={norm_usd}. Contradiction detected -- escalated for adjudication.]"
                )
                brief.confidence = min(brief.confidence or 0.7, 0.70)
            elif (
                norm_usd in ("", "neutral")
                and norm_dxy in ("bullish", "bearish")
                and not judge.get("internal_hallucination_detected")
                and abs(int(judge.get("bull_arguments_score", 5) or 5) - int(judge.get("bear_arguments_score", 5) or 5))
                >= 2
            ):
                b_data.setdefault("currency_bias", {})["USD"] = norm_dxy
            brief.structured_json = json.dumps(b_data)
        await commit_session(session)
        logger.info(
            f"Macro Debate selesai. Winner: {brief.debate_winner} "
            f"(Bull: {judge.get('bull_arguments_score')}/10 vs Bear: {judge.get('bear_arguments_score')}/10 | "
            f"DXY Bias: {judge.get('dxy_bias')}, Risk Assets: {judge.get('risk_asset_bias')}), "
            f"escalation_required={outcome['escalation_required']}, "
            f"contradicts_usd={outcome['contradicts_usd_bias']}, "
            f"hallucination={outcome['internal_hallucination']}"
        )
    except Exception as e:
        logger.error(f"Macro debate failed: {e}")
    return outcome
