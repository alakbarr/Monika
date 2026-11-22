# ==============================================================================
# File: graph/reactive_graph.py
# ==============================================================================

"""
Reactive Graph Workflow for AI Trading Agent (CRITICAL-01).

Menyatukan seluruh entry point eksekusi reaktif (news watcher, price trigger,
session trigger, quant edge runner) ke dalam LangGraph StateGraph terpadu.
Memastikan semua jalur reaktif melewati:
1. Event Ingestion & Normalization
2. Confluence & Spread Filtering
3. Multi-Agent Dialectic Debate & Risk Evaluation
4. Institutional RiskGate (fail-closed, exposure, drawdown)
5. Execution via ExecutionService (live/dry-run/paper)
6. State Checkpointing & Activity Logging
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables.config import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.application.execution.execution_service import ExecutionService
from monika.application.graph.state import TradingState, merge_dicts, merge_lists
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT, is_quantitative_source
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, SystemConfig, TradeTrigger

logger = logging.getLogger("TradingAgent.Graph.ReactiveGraph")

try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, StateGraph
except ImportError:
    StateGraph = None
    END = "END"
    MemorySaver = None


class ReactiveState(TradingState, total=False):
    """State khusus untuk eksekusi reaktif LangGraph."""

    event_type: str  # 'news_event', 'price_trigger', 'session_trigger', 'edge_signal'
    event_data: Dict[str, Any]  # Raw event payload (trigger info, news items, signal metadata)
    extra_context: Optional[str]  # Context prompt string
    execution_results: Dict[str, Any]  # Results from ExecutionService per symbol
    confluence_filtered_trades: List[Tuple[str, dict]]
    debate_approved_trades: List[Tuple[str, dict]]


# -----------------------------------------------------------------------------
# Reactive Nodes
# -----------------------------------------------------------------------------


async def event_ingestion_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Ingest reactive event, load market regime/VIX, and resolve actionable trades."""
    event_type = state.get("event_type", "unknown")
    event_data = state.get("event_data") or {}
    symbols = list(state.get("symbols") or [])
    actionable = list(state.get("actionable_trades") or [])
    summary = dict(state.get("summary") or {})

    logger.info(
        f"[ReactiveGraph:Ingest] Ingesting event '{event_type}' with {len(actionable)} trade(s), {len(symbols)} symbol(s)"
    )

    # 1. Ingest preplanned order or single trigger if actionable is empty
    if not actionable and event_type == "price_trigger":
        trigger_id = event_data.get("trigger_id")
        preplanned = event_data.get("preplanned_order")
        analysis_id = event_data.get("analysis_id")
        symbol = event_data.get("symbol")

        if symbol and analysis_id:
            actionable.append(
                (
                    symbol,
                    {
                        "analysis_id": analysis_id,
                        "decision": (preplanned.get("type", "buy") if preplanned else "buy").lower(),
                        "confidence": preplanned.get("confidence", 0.70) if preplanned else 0.70,
                        "entry_price": event_data.get("current_price"),
                        "stop_loss": preplanned.get("sl") if preplanned else None,
                        "take_profit": preplanned.get("tp") if preplanned else None,
                        "trigger_id": trigger_id,
                        "is_preplanned": bool(preplanned),
                    },
                )
            )
            if symbol not in symbols:
                symbols.append(symbol)

    # 2. Ingest edge strategy signals if provided
    if not actionable and event_type == "edge_signal":
        analyses = event_data.get("analyses") or []
        for ana in analyses:
            ana_id = getattr(ana, "id", None)
            sym = getattr(ana, "symbol", None)
            dec = getattr(ana, "decision", "buy")
            conf = getattr(ana, "confidence", 0.65)
            if sym and ana_id:
                actionable.append(
                    (
                        sym,
                        {
                            "analysis_id": ana_id,
                            "decision": str(dec).lower(),
                            "confidence": float(conf),
                            "source_strategy_id": getattr(ana, "source_strategy_id", None),
                            "pair_group_id": event_data.get("pair_group_id"),
                        },
                    )
                )
                if sym not in symbols:
                    symbols.append(sym)

    # 3. Load market regime if not present
    market_regime = state.get("market_regime")
    if not market_regime:
        try:
            async with get_session() as session:
                from monika.infrastructure.database.models import FundamentalBrief

                row = (
                    await session.execute(
                        select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1)
                    )
                ).scalar_one_or_none()
                market_regime = (
                    (
                        row.macro_regime
                        if (row and row.macro_regime)
                        else (row.risk_sentiment if row and row.risk_sentiment else "normal")
                    )
                    if row
                    else "normal"
                )
        except Exception:
            market_regime = "normal"

    summary["reactive_event"] = {
        "event_type": event_type,
        "symbols": symbols,
        "initial_actionable_count": len(actionable),
        "timestamp": clock.now().isoformat(),
    }

    return {"symbols": symbols, "actionable_trades": actionable, "market_regime": market_regime, "summary": summary}


async def confluence_filter_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Filter candidate trades using confluence score and confidence thresholds."""
    actionable = list(state.get("actionable_trades") or [])
    if not actionable:
        return {"actionable_trades": []}

    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    settings = scheduler.settings if scheduler and hasattr(scheduler, "settings") else None
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = load_settings()
        except Exception:
            settings = {}
    trading_cfg = settings.get("trading", {})

    from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE

    min_confluence = trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
    min_confidence = trading_cfg.get("auto_execute_min_confidence", 0.60)

    # Check database dynamic override
    try:
        async with get_session() as session:
            cfg = (
                await session.execute(
                    select(SystemConfig).where(SystemConfig.key == "auto_execute_min_confidence_override")
                )
            ).scalar_one_or_none()
            if cfg and cfg.value:
                min_confidence = float(cfg.value)
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    surviving: List[Tuple[str, dict]] = []
    filtered: List[Tuple[str, dict]] = []

    async with get_session() as session:
        for sym, r in actionable:
            analysis_id = r.get("analysis_id")
            if not analysis_id:
                logger.warning(f"[ReactiveGraph:ConfluenceFilter] Missing analysis_id for {sym} — failing closed.")
                filtered.append((sym, r))
                continue

            ana = await session.get(AssetAnalysis, analysis_id)
            if not ana:
                logger.warning(
                    f"[ReactiveGraph:ConfluenceFilter] AssetAnalysis {analysis_id} not found for {sym} — failing closed."
                )
                filtered.append((sym, r))
                continue

            # Analysis age check (max 4.0 hours for reactive execution)
            ana_time = getattr(ana, "created_at", None) or getattr(ana, "timestamp", None)
            if isinstance(ana_time, datetime):
                if ana_time.tzinfo is None:
                    ana_time = ana_time.replace(tzinfo=timezone.utc)
                age_h = (clock.now() - ana_time).total_seconds() / 3600.0
                if age_h > 4.0:
                    logger.info(
                        f"[ReactiveGraph:ConfluenceFilter] {sym} filtered out: analysis age {age_h:.1f}h > 4.0h limit."
                    )
                    filtered.append((sym, r))
                    continue

            conf = float(getattr(ana, "confidence", 0.0) or r.get("confidence", 0.0) or 0.0)
            try:
                from monika.application.calibration.confidence_calibrator import get_calibrated_confidence

                calibrated_conf = await get_calibrated_confidence(
                    session, conf, regime=r.get("market_regime") or state.get("market_regime")
                )
            except Exception as cal_err:
                logger.warning(f"[ReactiveGraph] Confidence calibration failed for {sym}: {cal_err}")
                calibrated_conf = conf

            confluence = int(getattr(ana, "confluence_score", 0) or 0)

            # Per-trade confidence threshold override (e.g. forced via operator or proposal)
            sym_min_confluence = min_confluence
            if not is_quantitative_source(r.get("decision_source")) and not r.get("is_preplanned"):
                try:
                    from monika.application.analysis.calculators.unified_threshold_calculator import (
                        compute_unified_confluence_threshold,
                    )

                    eff_c, _ = await compute_unified_confluence_threshold(
                        session,
                        sym,
                        settings,
                        source_strategy_id=getattr(ana, "source_strategy_id", None) or AI_DISCRETIONARY_SLOT,
                    )
                    sym_min_confluence = int(eff_c)
                except Exception:
                    sym_min_confluence = min_confluence

            conf_override = r.get("confidence_override") or (
                r.get("metadata", {}).get("confidence_override") if isinstance(r.get("metadata"), dict) else None
            )
            if conf_override is not None:
                effective_min_conf = float(conf_override)
                effective_min_confluence = sym_min_confluence
            # Quant edge strategies or preplanned orders may use quantitative thresholds
            elif is_quantitative_source(r.get("decision_source")) or r.get("is_preplanned"):
                effective_min_conf = min_confidence - 0.05
                effective_min_confluence = max(4, sym_min_confluence - 3)
            else:
                effective_min_conf = min_confidence
                effective_min_confluence = sym_min_confluence

            if calibrated_conf >= effective_min_conf and confluence >= effective_min_confluence:
                surviving.append((sym, r))
            else:
                logger.info(
                    f"[ReactiveGraph:ConfluenceFilter] {sym} filtered out: conf={calibrated_conf:.2f} (min {effective_min_conf:.2f}), "
                    f"confluence={confluence} (min {effective_min_confluence})"
                )
                filtered.append((sym, r))

    summary = dict(state.get("summary") or {})
    summary["confluence_filter"] = {
        "surviving_count": len(surviving),
        "filtered_count": len(filtered),
        "min_confluence": min_confluence,
        "min_confidence": min_confidence,
    }

    return {"actionable_trades": surviving, "confluence_filtered_trades": filtered, "summary": summary}


async def fast_debate_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Run dialectic debate and risk persona verification on candidate trades."""
    actionable = list(state.get("actionable_trades") or [])
    if not actionable:
        return {"actionable_trades": []}

    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    settings = scheduler.settings if scheduler and hasattr(scheduler, "settings") else {}
    enable_debate = settings.get("agent_architecture", {}).get("enable_debate", True)

    if not enable_debate:
        logger.info(
            "[ReactiveGraph:Debate] Debate disabled in settings; running mandatory risk evaluation before RiskGate."
        )
        try:
            from monika.application.graph.nodes.debate.risk_evaluator_node import risk_evaluator_node

            risk_res = await risk_evaluator_node(state, config=config)
            return {
                "actionable_trades": risk_res.get("actionable_trades", []),
                "risk_debate_states": risk_res.get("risk_debate_states", {}),
                "portfolio_decisions": risk_res.get("portfolio_decisions", {}),
            }
        except Exception as risk_err:
            logger.error(
                f"[ReactiveGraph:Debate] Mandatory risk evaluation failed when debate disabled: {risk_err}. Failing closed.",
                exc_info=True,
            )
            return {
                "actionable_trades": [],
                "error": f"Mandatory risk evaluation failure: {risk_err}",
            }

    try:
        from monika.application.graph.nodes.debate.subgraph import build_debate_subgraph

        debate_sub = build_debate_subgraph()
        debate_res = await debate_sub.ainvoke(state, config=config)
        approved = debate_res.get("actionable_trades", [])
        logger.info(
            f"[ReactiveGraph:Debate] Fast debate completed. {len(approved)}/{len(actionable)} trade(s) approved."
        )
        return {
            "actionable_trades": approved,
            "debate_states": debate_res.get("debate_states", {}),
            "investment_verdicts": debate_res.get("investment_verdicts", {}),
            "portfolio_decisions": debate_res.get("portfolio_decisions", {}),
            "risk_debate_states": debate_res.get("risk_debate_states", {}),
        }
    except Exception as e:
        logger.error(
            f"[ReactiveGraph:Debate] Debate subgraph failed: {e}. "
            f"Failing closed: dropping all un-debated trades to protect capital.",
            exc_info=True,
        )
        return {
            "actionable_trades": [],
            "error": f"Debate subgraph failure: {e}",
        }


async def reactive_risk_gate_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Run institutional RiskGate verification (fail-closed, exposure, drawdown)."""
    actionable = list(state.get("actionable_trades") or [])
    if not actionable:
        return {"actionable_trades": []}

    from monika.application.graph.nodes.risk_gate_node import risk_gate_node

    res = await risk_gate_node(state, config=config)
    return res


def _attach_trade_metadata(ana_obj: Any, payload: Any) -> None:
    """Attach trailing override JSON and original trade metadata onto an AssetAnalysis instance."""
    if ana_obj is None or not isinstance(payload, dict):
        return
    t_json = payload.get("trailing_override_json")
    if not t_json and isinstance(payload.get("trailing_override"), dict):
        t_json = json.dumps(payload["trailing_override"])
    if t_json:
        setattr(ana_obj, "_trailing_override_json", str(t_json))
    setattr(ana_obj, "_trade_meta", payload)


async def reactive_execution_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Execute risk-approved trades via ExecutionService with proper DB status updates."""
    actionable = list(state.get("actionable_trades") or [])
    summary = dict(state.get("summary") or {})
    execution_results = {}

    if not actionable:
        summary["execution"] = {"status": "no_actionable_trades", "executed_count": 0}
        return {"summary": summary, "execution_results": {}}

    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    settings = scheduler.settings if scheduler and hasattr(scheduler, "settings") else None
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            settings = load_settings()
        except Exception:
            settings = {}
    trading_cfg = settings.get("trading", {})
    auto_execute = trading_cfg.get("auto_execute", False)

    configurable = (config or {}).get("configurable", {}) if config else {}
    mt5_client = getattr(scheduler, "_mt5", None) if scheduler else configurable.get("mt5_client")
    dry_run = getattr(scheduler, "dry_run", False) if scheduler else configurable.get("dry_run", False)

    exec_svc = (
        getattr(scheduler, "_execution_service", None)
        or getattr(scheduler, "execution_service", None)
        or configurable.get("execution_service")
    )
    if not exec_svc:
        exec_svc = ExecutionService(settings, mt5_client=mt5_client, dry_run=dry_run)

    equity = None
    if mt5_client:
        try:
            acc = await mt5_client.get_account_info()
            equity = acc.get("equity") if acc else None
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    event_data = state.get("event_data") or {}
    pair_group_id = str(event_data.get("pair_group_id") or "")
    raw_analyses = configurable.get("analyses") or event_data.get("analyses") or []
    actionable_symbols = {sym for sym, r in actionable}
    # Filter analyses to only those approved in actionable_trades
    analyses_to_execute = [ana for ana in raw_analyses if getattr(ana, "symbol", "") in actionable_symbols]
    session_override = configurable.get("session") or event_data.get("session")

    async def _do_execution(session: AsyncSession):
        # 1. Handle paired hedge order from edge strategy runner
        if len(raw_analyses) == 2 and hasattr(exec_svc, "execute_paired_analyses"):
            if len(analyses_to_execute) == 2:
                if auto_execute:
                    try:
                        p_res = await exec_svc.execute_paired_analyses(
                            session, analyses_to_execute[0], analyses_to_execute[1], pair_group_id
                        )
                        execution_results["paired"] = (
                            p_res.get("summary", str(p_res)) if isinstance(p_res, dict) else str(p_res)
                        )
                    except Exception as e:
                        logger.error(f"[ReactiveGraph:Execution] Paired execution failed: {e}")
                        execution_results["paired"] = f"error: {e}"
                else:
                    logger.info("[ReactiveGraph:Execution] auto_execute=false. Paired proposal logged.")
                    for ana in analyses_to_execute:
                        ana.execution_status = "proposed"
                        ana.execution_notes = "Auto-execute disabled in settings; paired proposal recorded."
                    await session.commit()
                    execution_results["paired"] = "proposed"
            else:
                logger.warning(
                    f"[ReactiveGraph:Execution] Paired order leg rejected by risk gate (approved: {[a.symbol for a in analyses_to_execute]}). Cancelling paired execution."
                )
                execution_results["paired"] = "blocked: one or both legs rejected by risk gate"
        elif len(analyses_to_execute) == 1 and hasattr(exec_svc, "execute_analysis"):
            ana_target = analyses_to_execute[0]
            _payload = next((r_item for s_item, r_item in actionable if s_item == ana_target.symbol), None)
            _attach_trade_metadata(ana_target, _payload)
            if auto_execute:
                try:
                    res = await exec_svc.execute_analysis(session, ana_target, equity)
                    exec_summary = res.summary() if hasattr(res, "summary") else str(res)
                    execution_results[ana_target.symbol] = exec_summary
                    if getattr(res, "executed", False):
                        ana_target.execution_status = "executed"
                    elif not getattr(res, "risk_approved", True):
                        ana_target.execution_status = "blocked"
                    else:
                        ana_target.execution_status = "failed"
                    ana_target.execution_notes = exec_summary
                    await session.commit()
                except Exception as e:
                    logger.error(f"[ReactiveGraph:Execution] Analysis execution failed: {e}")
                    execution_results[ana_target.symbol] = f"error: {e}"
            else:
                logger.info(f"[ReactiveGraph:Execution] auto_execute=false. Proposal logged for {ana_target.symbol}.")
                ana_target.execution_status = "proposed"
                ana_target.execution_notes = "Auto-execute disabled in settings; proposal recorded."
                await session.commit()
                execution_results[ana_target.symbol] = "proposed"
        else:
            # 2. Standard per-symbol execution from actionable_trades
            for sym, r in actionable:
                analysis_id = r.get("analysis_id")
                if not analysis_id:
                    continue
                ana = await session.get(AssetAnalysis, analysis_id)
                if not ana:
                    continue
                _attach_trade_metadata(ana, r)

                if auto_execute:
                    try:
                        res = await exec_svc.execute_analysis(session, ana, equity)
                        exec_summary = res.summary() if hasattr(res, "summary") else str(res)
                        execution_results[sym] = exec_summary

                        if getattr(res, "executed", False):
                            ana.execution_status = "executed"
                        elif not getattr(res, "risk_approved", True):
                            ana.execution_status = "blocked"
                        else:
                            ana.execution_status = "failed"
                        ana.execution_notes = exec_summary
                        await session.commit()
                        logger.info(f"[ReactiveGraph:Execution] {sym} -> {ana.execution_status}: {exec_summary}")
                    except Exception as e:
                        logger.error(f"[ReactiveGraph:Execution] Failed executing {sym}: {e}", exc_info=True)
                        ana.execution_status = "failed"
                        ana.execution_notes = str(e)
                        await session.commit()
                        execution_results[sym] = f"error: {e}"
                else:
                    logger.info(f"[ReactiveGraph:Execution] auto_execute=false. Proposal logged for {sym}.")
                    ana.execution_status = "proposed"
                    ana.execution_notes = "Auto-execute disabled in settings; proposal recorded."
                    await session.commit()
                    execution_results[sym] = "proposed"

    if session_override:
        await _do_execution(session_override)
    else:
        async with get_session() as session:
            await _do_execution(session)

    summary["execution"] = {
        "status": "completed",
        "results": execution_results,
        "executed_count": sum(1 for v in execution_results.values() if "executed" in str(v).lower()),
    }

    return {"execution_results": execution_results, "summary": summary}


async def reactive_checkpoint_node(state: ReactiveState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """Persist final execution log and record reactive activity."""
    event_type = state.get("event_type", "reactive_cycle")
    summary = state.get("summary") or {}
    exec_res = state.get("execution_results") or {}

    try:
        async with get_session() as session:
            act = ActivityLog(
                timestamp=clock.now(),
                category="trading",
                actor="reactive_graph",
                description=f"Reactive execution completed for '{event_type}'. Results: {json.dumps(exec_res)}",
            )
            session.add(act)
            await session.commit()
    except Exception as e:
        logger.warning(f"[ReactiveGraph:Checkpoint] Could not persist activity log: {e}")

    return {"summary": summary}


# -----------------------------------------------------------------------------
# Graph Builder & Routing Logic
# -----------------------------------------------------------------------------


def route_after_ingest(state: ReactiveState) -> str:
    """Route after event ingestion: edge signals go to risk_gate; price triggers and standard events route through confluence."""
    if not state.get("actionable_trades"):
        return "checkpoint"
    if state.get("event_type") == "edge_signal":
        return "risk_gate"
    return "confluence_filter"


def route_after_confluence(state: ReactiveState) -> str:
    """Route after confluence filter: surviving trades proceed to fast_debate."""
    if state.get("actionable_trades"):
        return "fast_debate"
    return "checkpoint"


def route_after_debate(state: ReactiveState) -> str:
    """Route after debate: approved trades proceed to risk_gate."""
    if state.get("actionable_trades"):
        return "risk_gate"
    return "checkpoint"


def route_after_risk(state: ReactiveState) -> str:
    """Route after risk gate: approved trades proceed to execution."""
    if state.get("actionable_trades"):
        return "execution"
    return "checkpoint"


def build_reactive_graph(checkpointer: Optional[Any] = None) -> Any:
    """Build and compile the LangGraph Reactive StateGraph."""
    if StateGraph is None:
        raise RuntimeError("LangGraph is not installed. Cannot build reactive graph.")

    workflow = StateGraph(ReactiveState)

    try:
        from monika.application.graph.workflow import _wrap_traced_node
    except Exception:
        _wrap_traced_node = lambda name, fn: fn

    # 1. Add nodes with distributed tracing & telemetry instrumentation
    workflow.add_node("event_ingestion", _wrap_traced_node("event_ingestion", event_ingestion_node))
    workflow.add_node("confluence_filter", _wrap_traced_node("confluence_filter", confluence_filter_node))
    workflow.add_node("fast_debate", _wrap_traced_node("fast_debate", fast_debate_node))
    workflow.add_node("risk_gate", _wrap_traced_node("risk_gate", reactive_risk_gate_node))
    workflow.add_node("execution", _wrap_traced_node("execution", reactive_execution_node))
    workflow.add_node("checkpoint", _wrap_traced_node("checkpoint", reactive_checkpoint_node))

    # 2. Entry point
    workflow.set_entry_point("event_ingestion")

    # 3. Edges
    workflow.add_conditional_edges(
        "event_ingestion",
        route_after_ingest,
        {"confluence_filter": "confluence_filter", "risk_gate": "risk_gate", "checkpoint": "checkpoint"},
    )

    workflow.add_conditional_edges(
        "confluence_filter", route_after_confluence, {"fast_debate": "fast_debate", "checkpoint": "checkpoint"}
    )

    workflow.add_conditional_edges(
        "fast_debate", route_after_debate, {"risk_gate": "risk_gate", "checkpoint": "checkpoint"}
    )

    workflow.add_conditional_edges(
        "risk_gate", route_after_risk, {"execution": "execution", "checkpoint": "checkpoint"}
    )

    workflow.add_edge("execution", "checkpoint")
    workflow.add_edge("checkpoint", END)

    return workflow.compile(checkpointer=checkpointer)


class ReactiveGraphRuntime:
    """Manages compiled ReactiveGraph process singleton lifecycle."""

    graph_instance: Optional[Any] = None

    @classmethod
    def get_or_build(cls, checkpointer: Optional[Any] = None) -> Any:
        if cls.graph_instance is None:
            cls.graph_instance = build_reactive_graph(checkpointer=checkpointer)
        return cls.graph_instance

    @classmethod
    def reset(cls) -> None:
        cls.graph_instance = None


def get_reactive_graph(checkpointer: Optional[Any] = None) -> Any:
    """Retrieve or build the global singleton reactive graph instance."""
    return ReactiveGraphRuntime.get_or_build(checkpointer=checkpointer)
