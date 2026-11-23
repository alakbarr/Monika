# ==============================================================================
# File: graph/nodes/debate_node.py
# ==============================================================================

import asyncio
import json
import logging
import sys
from typing import Any, AsyncContextManager, Dict, Optional, cast

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.analysis.debate.adjustment_validator import validate_and_apply_judge_adjustments
from monika.application.analysis.debate.aggressive_risk_llm import analyze_risk_aggressive_llm
from monika.application.analysis.debate.bear_analyst import generate_bear_dissent

# Re-export debate components for backward compatibility and test mock targeting
from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy, generate_bull_rebuttal
from monika.application.analysis.debate.conservative_risk_llm import analyze_risk_conservative_llm
from monika.application.analysis.debate.deterministic_risk import (
    analyze_risk_aggressive,
    analyze_risk_conservative,
    analyze_risk_neutral,
    make_portfolio_decision_deterministic,
)
from monika.application.analysis.debate.fact_sheet import build_fact_sheet
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.debate.neutral_risk_llm import analyze_risk_neutral_llm
from monika.application.analysis.debate.portfolio_manager import make_portfolio_decision
from monika.application.analysis.memory.decision_log import DecisionLogger
from monika.application.graph.nodes.debate.bear_dissent_node import bear_dissent_node
from monika.application.graph.nodes.debate.bull_advocate_node import bull_advocate_node
from monika.application.graph.nodes.debate.debate_judge_node import debate_judge_node

# Import decomposed sub-agent nodes & helpers
from monika.application.graph.nodes.debate.helpers import (
    _apply_deterministic_risk_clamp,
    _get_correlated_exposure_summary,
    _get_recent_sl_streak,
    _is_grounded,
    compute_actual_risk_state,
    inject_coherence_and_intel,
    sync_facade_patches,
)
from monika.application.graph.nodes.debate.rebuttal_node import rebuttal_node
from monika.application.graph.nodes.debate.risk_evaluator_node import risk_evaluator_node
from monika.application.graph.nodes.debate.subgraph import build_debate_subgraph
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.DebateNode")


def _graph_store() -> GraphStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


async def debate_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Backward-compatible facade for Multi-Agent Debate.
    Orchestrates the decomposed debate sub-agents (Bull Advocate, Bear Dissent,
    Dialectic Rebuttal, Debate Judge, and Risk Evaluator).
    """
    actionable = state.get("actionable_trades", [])
    if not actionable:
        return {}

    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = (
        configurable.get("scheduler") if isinstance(configurable, dict) else getattr(configurable, "scheduler", None)
    )
    settings = scheduler.settings if scheduler else {}
    debate_cfg = settings.get("agent_architecture", {})

    if not debate_cfg.get("enable_debate", True):
        logger.info("Debate is disabled in settings. Bypassing debate node.")
        return {}

    logger.info(f"[Step 5a] Multi-Agent Debate Architecture started for {len(actionable)} trades...")

    # Propagate any monkey-patched module attributes to sub-agent modules
    sync_facade_patches()

    # Step 1: Bull Advocate Sub-Agent
    res_bull = await bull_advocate_node(state, config)
    current_state = cast(TradingState, {**state, **res_bull})

    # Step 2: Bear Dissent Sub-Agent
    res_bear = await bear_dissent_node(current_state, config)
    current_state = cast(TradingState, {**current_state, **res_bear})

    # Step 3: Dialectic Rebuttal Sub-Agent (Conditional)
    deb_states = current_state.get("debate_states", {})
    needs_rebuttal = any(
        deb_states.get(sym, {}).get("needs_rebuttal", False) for sym, _ in current_state.get("actionable_trades", [])
    )
    if needs_rebuttal:
        res_rebuttal = await rebuttal_node(current_state, config)
        current_state = cast(TradingState, {**current_state, **res_rebuttal})

    # Step 4: Investment Judge Sub-Agent
    res_judge = await debate_judge_node(current_state, config)
    current_state = cast(TradingState, {**current_state, **res_judge})

    # Step 5: Risk Evaluator & Portfolio Manager Sub-Agent
    res_risk = await risk_evaluator_node(current_state, config)
    current_state = cast(TradingState, {**current_state, **res_risk})

    return {
        "summary": current_state.get("summary", {}),
        "actionable_trades": current_state.get("actionable_trades", []),
        "debate_states": current_state.get("debate_states", {}),
        "risk_debate_states": current_state.get("risk_debate_states", {}),
        "investment_verdicts": current_state.get("investment_verdicts", {}),
        "portfolio_decisions": current_state.get("portfolio_decisions", {}),
    }


# Initialize baseline facade attributes at module load time so mock patches are accurately tracked
sync_facade_patches()
