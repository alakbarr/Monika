# ==============================================================================
# File: graph/nodes/debate/subgraph.py
# ==============================================================================

import asyncio
import inspect
import logging
from typing import Any, Optional

from monika.application.analysis.debate.bear_analyst import generate_bear_dissent, generate_bear_rebuttal
from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy, generate_bull_rebuttal
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.graph.nodes.debate.bear_dissent_node import bear_dissent_node
from monika.application.graph.nodes.debate.bull_advocate_node import bull_advocate_node
from monika.application.graph.nodes.debate.debate_judge_node import debate_judge_node
from monika.application.graph.nodes.debate.rebuttal_node import rebuttal_node
from monika.application.graph.nodes.debate.round_robin_risk_nodes import (
    aggressive_risk_node,
    conservative_risk_node,
    neutral_risk_node,
    portfolio_judge_node,
)
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Debate.Subgraph")


def _graph_store() -> GraphStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_client_for_task(task_role: str, settings: Optional[dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, StateGraph
except ImportError:
    StateGraph = None
    END = "END"
    MemorySaver = None


def should_continue_debate(state: TradingState) -> str:
    """Evaluate whether cyclic dialectic debate should continue (CRITICAL-02)."""
    actionable = state.get("actionable_trades", [])
    if not actionable:
        return "END"
    deb_states = state.get("debate_states", {})
    for sym, _ in actionable:
        deb = deb_states.get(sym, {})
        turn = deb.get("turn", 1)
        max_rounds = int(deb.get("max_rounds", 2) or 2)
        if deb.get("needs_rebuttal", False) and turn < max_rounds:
            return "rebuttal"
    return "debate_judge"


def build_debate_subgraph(checkpointer: Optional[Any] = None, node_wrapper: Optional[Any] = None) -> Any:
    """
    Menyusun LangGraph multi-agent debate subgraph (CRITICAL-02):
    Bull Advocate -> Bear Dissent <-> [Cyclic Rebuttal if divergence > 0.40 & turn < 3]
    -> Debate Judge -> [Round-Robin Risk Consensus: Conservative -> Aggressive -> Neutral -> Portfolio Judge] -> END.
    """
    if StateGraph is None:
        raise RuntimeError("LangGraph is not installed. Cannot build debate subgraph.")

    wrap = node_wrapper if node_wrapper is not None else (lambda name, fn: fn)
    subgraph = StateGraph(TradingState)

    # 1. Add Sub-Agent Nodes
    subgraph.add_node("bull_advocate", wrap("bull_advocate", bull_advocate_node))
    subgraph.add_node("bear_dissent", wrap("bear_dissent", bear_dissent_node))
    subgraph.add_node("rebuttal", wrap("rebuttal", rebuttal_node))
    subgraph.add_node("debate_judge", wrap("debate_judge", debate_judge_node))
    subgraph.add_node("conservative_risk", wrap("conservative_risk", conservative_risk_node))
    subgraph.add_node("aggressive_risk", wrap("aggressive_risk", aggressive_risk_node))
    subgraph.add_node("neutral_risk", wrap("neutral_risk", neutral_risk_node))
    subgraph.add_node("portfolio_judge", wrap("portfolio_judge", portfolio_judge_node))

    # 2. Set Entry Point
    subgraph.set_entry_point("bull_advocate")

    # 3. Cyclic Dialectic Debate Loop (Bull <-> Bear)
    subgraph.add_edge("bull_advocate", "bear_dissent")

    subgraph.add_conditional_edges(
        "bear_dissent",
        should_continue_debate,
        {
            "rebuttal": "rebuttal",
            "debate_judge": "debate_judge",
            "END": END,
        },
    )

    # Cyclic edge: Rebuttal loops back to Bear Dissent for counter-evaluation
    subgraph.add_edge("rebuttal", "bear_dissent")

    # 4. Round-Robin Risk Consensus Sequence
    def judge_routing(state: TradingState) -> str:
        actionable = state.get("actionable_trades", [])
        if actionable and len(actionable) > 0:
            return "conservative_risk"
        return "END"

    subgraph.add_conditional_edges(
        "debate_judge",
        judge_routing,
        {
            "conservative_risk": "conservative_risk",
            "END": END,
        },
    )

    # Round-Robin chain: Conservative -> Aggressive -> Neutral -> Portfolio Judge -> END
    subgraph.add_edge("conservative_risk", "aggressive_risk")
    subgraph.add_edge("aggressive_risk", "neutral_risk")
    subgraph.add_edge("neutral_risk", "portfolio_judge")
    subgraph.add_edge("portfolio_judge", END)

    return subgraph.compile(checkpointer=checkpointer)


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
    """Ad-hoc single-symbol dialectical debate runner consolidated alongside build_debate_subgraph()."""

    def __init__(self, settings: Optional[dict[str, Any]] = None) -> None:
        self.settings: dict[str, Any] = settings or {}

    async def run_symbol_debate(
        self,
        symbol: str,
        market_data: Optional[dict[str, Any]] = None,
        session: Optional[Any] = None,
    ) -> dict[str, Any]:
        clean_symbol = symbol.upper().strip().replace("/", "")
        data = market_data or {}
        raw_data = data.get("raw_data") or {}
        context_str = data.get("context_str") or ""

        fact_sheet: Any = context_str if context_str else f"Market data context for {clean_symbol}."
        regime_info = raw_data.get("get_volatility_regime_H4") or {}
        vix_info = raw_data.get("get_vix") or {}

        decision_prop = str(data.get("decision") or data.get("direction") or "WAIT").upper()
        if decision_prop in ("BUY", "LONG"):
            initial_decision = "BUY"
        elif decision_prop in ("SELL", "SHORT"):
            initial_decision = "SELL"
        else:
            initial_decision = "NEUTRAL"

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

        from monika.application.graph.nodes.debate.helpers import _is_grounded

        raw_px = data.get("current_price") or raw_data.get("current_price")
        if raw_px is None and isinstance(raw_data, dict):
            price_hist = raw_data.get("get_price_history_H4") or raw_data.get("get_price_history_H1") or {}
            bars = price_hist.get("bars") if isinstance(price_hist, dict) else None
            if isinstance(bars, list) and bars and isinstance(bars[-1], dict):
                raw_px = bars[-1].get("close")
        try:
            curr_price = float(raw_px) if raw_px is not None and float(raw_px) > 0 else 0.0
        except ValueError, TypeError:
            curr_price = 0.0
        ref_sheet = fact_sheet if isinstance(fact_sheet, dict) else (raw_data if isinstance(raw_data, dict) else None)
        if curr_price > 0 or (isinstance(ref_sheet, dict) and bool(ref_sheet)):
            if isinstance(bull_claim, dict) and not _is_grounded(bull_claim, curr_price, reference=ref_sheet):
                logger.warning(f"[{clean_symbol}] Bull Round 1 thesis lacks numeric grounding; applying penalty.")
                bull_claim["ungrounded_penalty"] = True
                try:
                    bull_claim["strength_score"] = min(float(bull_claim.get("strength_score", 4.0) or 4.0), 4.0)
                except ValueError, TypeError:
                    bull_claim["strength_score"] = 4.0
            if isinstance(bear_dissent, dict) and not _is_grounded(bear_dissent, curr_price, reference=ref_sheet):
                logger.warning(f"[{clean_symbol}] Bear Round 1 dissent lacks numeric grounding; applying penalty.")
                bear_dissent["ungrounded_penalty"] = True
                try:
                    bear_dissent["risk_severity"] = min(float(bear_dissent.get("risk_severity", 4.0) or 4.0), 4.0)
                except ValueError, TypeError:
                    bear_dissent["risk_severity"] = 4.0

        arch_cfg = self.settings.get("agent_architecture", {}) if isinstance(self.settings, dict) else {}
        analysis_cfg = self.settings.get("analysis", {}) if isinstance(self.settings, dict) else {}
        analysis_debate_cfg = analysis_cfg.get("debate", {}) if isinstance(analysis_cfg, dict) else {}
        raw_rounds = arch_cfg.get("debate_rounds", analysis_debate_cfg.get("debate_rounds", 2))
        try:
            max_rounds = int(raw_rounds if raw_rounds is not None else 2)
        except ValueError, TypeError:
            max_rounds = 2

        try:
            bull_str = float(bull_claim.get("strength_score", 5.0) or 5.0)
        except ValueError, TypeError:
            bull_str = 5.0
        try:
            bear_sev = float(bear_dissent.get("risk_severity", 5.0) or 5.0)
        except ValueError, TypeError:
            bear_sev = 5.0
        divergence = abs(bull_str - (10.0 - bear_sev)) / 10.0

        bull_rebuttal: Optional[dict[str, Any]] = None
        bear_rebuttal: Optional[dict[str, Any]] = None
        if max_rounds >= 2 and divergence > 0.40:
            bull_res, bear_res = await asyncio.gather(
                generate_bull_rebuttal(
                    client=bull_client,
                    symbol=clean_symbol,
                    original_context=original_context,
                    fact_sheet=fact_sheet,
                    bull_claim=bull_claim,
                    bear_dissent=bear_dissent,
                ),
                generate_bear_rebuttal(
                    client=bear_client,
                    symbol=clean_symbol,
                    original_context=original_context,
                    fact_sheet=fact_sheet,
                    bear_claim=bear_dissent,
                    bull_dissent=bull_claim,
                ),
                return_exceptions=True,
            )
            if isinstance(bull_res, dict) and not bull_res.get("parse_error"):
                if (curr_price > 0 or (isinstance(ref_sheet, dict) and bool(ref_sheet))) and not _is_grounded(
                    bull_res, curr_price, reference=ref_sheet
                ):
                    bull_res["ungrounded_penalty"] = True
                    try:
                        bull_res["rebuttal_strength"] = min(float(bull_res.get("rebuttal_strength", 4.0) or 4.0), 4.0)
                    except ValueError, TypeError:
                        bull_res["rebuttal_strength"] = 4.0
                bull_rebuttal = bull_res
            elif isinstance(bull_res, BaseException):
                logger.warning(f"[{clean_symbol}] Round 2 bull rebuttal failed: {bull_res}")

            if isinstance(bear_res, dict) and not bear_res.get("parse_error"):
                if (curr_price > 0 or (isinstance(ref_sheet, dict) and bool(ref_sheet))) and not _is_grounded(
                    bear_res, curr_price, reference=ref_sheet
                ):
                    bear_res["ungrounded_penalty"] = True
                    try:
                        bear_res["rebuttal_strength"] = min(float(bear_res.get("rebuttal_strength", 4.0) or 4.0), 4.0)
                    except ValueError, TypeError:
                        bear_res["rebuttal_strength"] = 4.0
                bear_rebuttal = bear_res
            elif isinstance(bear_res, BaseException):
                logger.warning(f"[{clean_symbol}] Round 2 bear rebuttal failed: {bear_res}")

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
            confidence=bull_str / 10.0,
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
            confidence=bear_sev / 10.0,
            claim_dict=bear_dissent,
        )

        decision_evaluation: Optional[dict[str, Any]] = None
        try:
            decision_eval_client = get_client_for_task("decision_debate_evaluator", self.settings)
            classify_fn = getattr(decision_eval_client, "classify_json", None) if decision_eval_client else None
            if callable(classify_fn):
                from monika.core.primitives.decision_primitives import build_debate_evaluator_questions

                decision_q = build_debate_evaluator_questions()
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
                    decision_questions=decision_q,
                    temperature=0.0,
                )
                raw_eval = await asyncio.wait_for(call_res, timeout=20.0) if inspect.isawaitable(call_res) else None
                if isinstance(raw_eval, dict) and raw_eval:
                    decision_evaluation = raw_eval
                    original_context["decision_evaluation"] = decision_evaluation
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[{clean_symbol}] Non-fatal decision_debate_evaluator skipped: {e}")

        executor = None
        if session is not None:
            try:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                executor = ToolExecutor(session, self.settings)
            except Exception:
                executor = None

        rebuttal_payload: Optional[dict[str, Any]] = None
        if bull_rebuttal or bear_rebuttal:
            rebuttal_payload = {
                "bull_rebuttal": bull_rebuttal or {},
                "bear_rebuttal": bear_rebuttal or {},
            }

        judge_verdict = await evaluate_debate(
            client=judge_client,
            symbol=clean_symbol,
            original_context=original_context,
            bull_claim=bull_claim,
            bear_dissent=bear_dissent,
            bull_rebuttal=rebuttal_payload,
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

        transcript_id = None
        if session is not None:
            try:
                cycle_id = str(data.get("cycle_id") or f"deb_{clean_symbol}")
                transcript_id = await _graph_store().add_debate_transcript(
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
                        "divergence": round(divergence, 3),
                        **({"decision_evaluation": decision_evaluation} if decision_evaluation else {}),
                        **({"bull_rebuttal": bull_rebuttal} if bull_rebuttal else {}),
                        **({"bear_rebuttal": bear_rebuttal} if bear_rebuttal else {}),
                    },
                    tx=session,
                    flush=True,
                )
                logger.info(f"[{clean_symbol}] Persisted debate transcript (id={transcript_id}).")
            except Exception as e:
                logger.warning(f"[{clean_symbol}] Failed to persist debate transcript to DB: {e}")

        transcript_entries: list[dict[str, Any]] = [
            {"role": "bull_specialist", "content": bull_summary},
            {"role": "bear_specialist", "content": bear_summary},
        ]
        if bull_rebuttal:
            transcript_entries.append(
                {
                    "role": "bull_rebuttal",
                    "content": str(bull_rebuttal.get("rebuttal_thesis") or bull_rebuttal.get("summary") or ""),
                }
            )
        if bear_rebuttal:
            transcript_entries.append(
                {
                    "role": "bear_rebuttal",
                    "content": str(bear_rebuttal.get("rebuttal_thesis") or bear_rebuttal.get("summary") or ""),
                }
            )
        transcript_entries.append({"role": "investment_judge", "content": rationale})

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
            "decision_evaluation": decision_evaluation,
            **({"bull_rebuttal": bull_rebuttal} if bull_rebuttal else {}),
            **({"bear_rebuttal": bear_rebuttal} if bear_rebuttal else {}),
            "transcript_id": transcript_id,
            "transcript": transcript_entries,
        }
