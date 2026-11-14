# ==============================================================================
# File: application/analysis/debate/debate_orchestrator.py
# ==============================================================================

"""
Dialectical Multi-Agent Debate Orchestrator.

Orchestrates dialectical deliberation between Bull Specialist, Bear Specialist,
and Chief Investment Judge for ad-hoc symbol analysis and trade proposals.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.debate.bear_analyst import generate_bear_dissent
from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.infrastructure.providers.llm_factory import get_client_for_task

logger = logging.getLogger("TradingAgent.DebateOrchestrator")

_DEBATE_EVAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "consensus_reached": {"type": "boolean"},
        "dominant_stance": {"type": "string", "enum": ["BULLISH", "BEARISH", "NEUTRAL_WAIT"]},
        "debate_quality": {"type": "integer", "minimum": 1, "maximum": 4},
        "reasoning": {"type": "string"},
    },
    "required": ["consensus_reached", "dominant_stance", "debate_quality"],
}


class DebateOrchestrator:
    """
    Coordinates multi-agent dialectical deliberation (Bull vs Bear vs Judge).
    """

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        self.settings: dict[str, Any] = settings or {}

    async def run_symbol_debate(
        self,
        symbol: str,
        market_data: Optional[dict[str, Any]] = None,
        session: Optional[AsyncSession] = None,
    ) -> dict[str, Any]:
        """
        Execute an ad-hoc dialectical debate session for a given symbol.
        """
        clean_symbol = symbol.upper().strip().replace("/", "")
        data = market_data or {}
        raw_data = data.get("raw_data") or {}
        context_str = data.get("context_str") or ""

        fact_sheet: Any = context_str if context_str else f"Market data context for {clean_symbol}."

        regime_info = raw_data.get("get_volatility_regime_H4") or {}
        vix_info = raw_data.get("get_vix") or {}

        # Resolve initial decision without bias: default to NEUTRAL if not explicitly proposed
        decision_prop = str(data.get("decision") or data.get("direction") or "WAIT").upper()
        if decision_prop in ("BUY", "LONG"):
            initial_decision = "BUY"
        elif decision_prop in ("SELL", "SHORT"):
            initial_decision = "SELL"
        else:
            initial_decision = "NEUTRAL"

        # Resolve VIX with Fail-Closed defensive default (25.0) if missing
        raw_vix = vix_info.get("current") or raw_data.get("vix") or data.get("vix")
        try:
            vix_val = float(raw_vix) if raw_vix is not None and float(raw_vix) > 0 else 25.0
        except ValueError, TypeError:
            vix_val = 25.0

        original_context: dict[str, Any] = {
            "symbol": clean_symbol,
            "decision": initial_decision,
            "market_regime": regime_info.get("regime", "ranging"),
            "vix": vix_val,
        }

        bull_client = get_client_for_task("debate_bull", self.settings)
        bear_client = get_client_for_task("debate_bear", self.settings)
        judge_client = get_client_for_task("debate_judge", self.settings)

        if not bull_client or not bear_client or not judge_client:
            logger.warning("[DebateOrchestrator] Missing LLM client for debate participants; returning neutral WAIT.")
            return {
                "decision": "WAIT",
                "confidence": 0.0,
                "rationale": "LLM client configuration unavailable for debate orchestration.",
                "bull_summary": "LLM unavailable.",
                "bear_summary": "LLM unavailable.",
                "confluence_score": 0.0,
                "entry_zone": None,
                "stop_loss": None,
                "take_profit": None,
                "transcript": [],
            }

        bull_claim = await generate_bull_advocacy(
            client=bull_client,
            symbol=clean_symbol,
            original_context=original_context,
            fact_sheet=fact_sheet,
        )

        bear_dissent = await generate_bear_dissent(
            client=bear_client,
            symbol=clean_symbol,
            original_context=original_context,
            fact_sheet=fact_sheet,
            bull_claim=bull_claim,
        )

        from monika.application.analysis.debate.blackboard import DebateBlackboard

        blackboard = DebateBlackboard(
            symbol=clean_symbol,
            fact_sheet=fact_sheet if isinstance(fact_sheet, dict) else original_context,
        )
        b_thesis = (
            bull_claim.get("thesis")
            or bull_claim.get("bull_thesis")
            or bull_claim.get("argument")
            or str(bull_claim)[:300]
        )
        blackboard.add_bull_thesis(
            b_thesis,
            confidence=float(bull_claim.get("strength_score", 5.0) or 5.0) / 10.0,
            claim_dict=bull_claim,
        )
        br_thesis = (
            bear_dissent.get("counter_thesis")
            or bear_dissent.get("bear_dissent")
            or bear_dissent.get("bear_thesis")
            or bear_dissent.get("argument")
            or str(bear_dissent)[:300]
        )
        blackboard.add_bear_thesis(
            br_thesis,
            confidence=float(bear_dissent.get("risk_severity", 5.0) or 5.0) / 10.0,
            claim_dict=bear_dissent,
        )

        jev_evaluation: Optional[dict[str, Any]] = None
        try:
            jev_eval_client = get_client_for_task("jev_debate_evaluator", self.settings)
            classify_fn = getattr(jev_eval_client, "classify_json", None) if jev_eval_client else None
            if callable(classify_fn):
                from monika.core.primitives.jev_primitives import build_debate_evaluator_questions

                jev_q = build_debate_evaluator_questions()
                eval_prompt = (
                    f"Symbol: {clean_symbol} | Initial Stance: {initial_decision} | "
                    f"Regime: {original_context['market_regime']}\n"
                    f"Bull Thesis: {b_thesis[:1000]}\n"
                    f"Bear Dissent: {br_thesis[:1000]}"
                )
                call_res = classify_fn(
                    prompt=eval_prompt,
                    system_prompt=(
                        "Evaluate specialist debate coherence, dominant stance, and analytical rigor "
                        "between bull advocacy and bear dissent."
                    ),
                    schema=_DEBATE_EVAL_SCHEMA,
                    jev_questions=jev_q,
                    temperature=0.0,
                )
                raw_eval = await asyncio.wait_for(call_res, timeout=5.0) if inspect.isawaitable(call_res) else None
                if isinstance(raw_eval, dict) and raw_eval:
                    jev_evaluation = raw_eval
                    original_context["jev_evaluation"] = jev_evaluation
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[{clean_symbol}] Non-fatal jev_debate_evaluator skipped: {e}")

        executor = None
        if session is not None:
            try:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                executor = ToolExecutor(session, self.settings)
            except Exception:
                executor = None

        judge_verdict = await evaluate_debate(
            client=judge_client,
            symbol=clean_symbol,
            original_context=original_context,
            bull_claim=bull_claim,
            bear_dissent=bear_dissent,
            fact_sheet=fact_sheet,
            tool_executor=executor,
        )

        decision = str(judge_verdict.get("final_decision") or judge_verdict.get("verdict") or "WAIT").upper()
        confidence = float(judge_verdict.get("confidence") or 0.0)
        rationale = str(judge_verdict.get("synthesis_rationale") or judge_verdict.get("rationale") or "")
        confluence_score = float(judge_verdict.get("confluence_score") or 0.0)
        bull_summary = str(
            bull_claim.get("bull_thesis")
            or bull_claim.get("rebuttal_thesis")
            or bull_claim.get("thesis_summary")
            or bull_claim.get("argument")
            or ""
        )
        bear_summary = str(
            bear_dissent.get("bear_dissent")
            or bear_dissent.get("rebuttal_thesis")
            or bear_dissent.get("dissent_summary")
            or bear_dissent.get("argument")
            or ""
        )

        # Database Persistence mandated by PRD.md §237
        transcript_id = None
        if session is not None:
            try:
                from monika.infrastructure.database.models import DebateTranscript

                cycle_id = str(data.get("cycle_id") or f"deb_{clean_symbol}")
                t_record = DebateTranscript(
                    cycle_id=cycle_id,
                    symbol=clean_symbol,
                    timeframe=str(data.get("timeframe", "H1")),
                    bull_perspective=bull_claim,
                    bear_perspective=bear_dissent,
                    judge_adjudication=judge_verdict,
                    final_decision=decision.lower(),
                    confidence=confidence,
                    confluence_score=confluence_score,
                    risk_multiplier=float(judge_verdict.get("risk_multiplier") or 0.0),
                    meta={
                        "market_regime": original_context.get("market_regime"),
                        "vix": vix_val,
                        "initial_decision": initial_decision,
                        **({"jev_evaluation": jev_evaluation} if jev_evaluation else {}),
                    },
                )
                session.add(t_record)
                await session.flush()
                transcript_id = t_record.id
                logger.info(f"[{clean_symbol}] Persisted debate transcript (id={transcript_id}).")
            except Exception as e:
                logger.warning(f"[{clean_symbol}] Failed to persist debate transcript to DB: {e}")

        return {
            "decision": decision,
            "confidence": confidence,
            "rationale": rationale,
            "bull_summary": bull_summary,
            "bull_thesis": bull_summary,
            "bear_summary": bear_summary,
            "bear_dissent": bear_summary,
            "confluence_score": confluence_score,
            "entry_zone": judge_verdict.get("recommended_entry_zone"),
            "stop_loss": judge_verdict.get("recommended_sl"),
            "take_profit": judge_verdict.get("recommended_tp"),
            "jev_evaluation": jev_evaluation,
            "transcript_id": transcript_id,
            "transcript": [
                {"role": "bull_specialist", "content": bull_summary},
                {"role": "bear_specialist", "content": bear_summary},
                {"role": "investment_judge", "content": rationale},
            ],
        }
