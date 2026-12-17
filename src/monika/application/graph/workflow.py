from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, StateGraph
except ImportError:
    StateGraph: Any = None
    END = "END"
    MemorySaver: Any = None

import asyncio
import functools
import inspect
import time

from monika.application.analysis.event_broadcaster import emit_analysis_event
from monika.application.graph.nodes.data_node import fetch_data_node
from monika.application.graph.nodes.debate.subgraph import build_debate_subgraph
from monika.application.graph.nodes.execution_node import execution_node
from monika.application.graph.nodes.fundamental_node import fundamental_analysis_node
from monika.application.graph.nodes.per_asset_node import per_asset_analysis_node
from monika.application.graph.nodes.plan_refinement_node import plan_refinement_node
from monika.application.graph.nodes.reflection_node import reflection_node
from monika.application.graph.nodes.risk_gate_node import risk_gate_node
from monika.domain.entities.payload_contracts import (
    DebateNodeItem,
    ExecutionOrderItem,
    GraphNodeSummary,
    PerAssetNodeItem,
    RiskGateEvaluatedItem,
)
from monika.application.graph.nodes.state_pruner import (
    prune_after_debate,
    prune_after_fundamental,
    prune_before_execution,
)
from monika.application.graph.state import TradingState
from monika.core.telemetry.tracing.spans import node_span
from monika.domain.ports.graph_runtime_port import GraphRuntimePort


def _graph_runtime() -> GraphRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def _extract_tokens_from_result(node_name: str, res: Any) -> tuple[int, int]:
    """Extract (input_tokens, output_tokens) from node result dict if available."""
    inp = 0
    out = 0
    if isinstance(res, dict):
        if "input_tokens" in res or "output_tokens" in res:
            inp += int(res.get("input_tokens", 0) or 0)
            out += int(res.get("output_tokens", 0) or 0)
        sum_dict = res.get("summary")
        if isinstance(sum_dict, dict):
            # Target only this node's key or relevant sub-section to prevent duplicate counting
            target_keys = {node_name}
            if "fundamental" in node_name:
                target_keys.add("fundamental")
            elif "per_asset" in node_name:
                target_keys.add("per_asset")
            elif "debate" in node_name:
                target_keys.add("debate")
            elif "risk" in node_name:
                target_keys.add("risk_gate")
            elif "execution" in node_name:
                target_keys.add("execution")

            for k in target_keys:
                sub = sum_dict.get(k)
                if isinstance(sub, dict):
                    if "input_tokens" in sub or "output_tokens" in sub:
                        inp += int(sub.get("input_tokens", 0) or 0)
                        out += int(sub.get("output_tokens", 0) or 0)
                    else:
                        # Nested dict per symbol (e.g., summary["per_asset"]["EURUSD"] = {...})
                        for sym_val in sub.values():
                            if isinstance(sym_val, dict):
                                inp += int(sym_val.get("input_tokens", 0) or 0)
                                out += int(sym_val.get("output_tokens", 0) or 0)
    return inp, out


def _build_node_payload_summary(node_name: str, res: Any, state: Any) -> Optional[GraphNodeSummary]:
    """Extract structured output summary payload for the dashboard node inspector."""
    if not isinstance(res, dict):
        return None
    try:
        if node_name in ("data_gathering", "prefetch_data"):
            return {
                "events_count": len(res.get("upcoming_events", [])),
                "market_regime": res.get("market_regime", "normal"),
                "status": "data_gathered",
            }
        elif node_name == "fundamental_analysis":
            sum_fund = res.get("summary", {}).get("fundamental", {})
            return {
                "brief_id": sum_fund.get("brief_id"),
                "success": sum_fund.get("success", True),
                "tool_calls": sum_fund.get("tool_calls", 0),
                "elapsed_s": sum_fund.get("elapsed_s", 0.0),
                "input_tokens": sum_fund.get("input_tokens", 0),
                "output_tokens": sum_fund.get("output_tokens", 0),
            }
        elif node_name == "per_asset_analysis":
            pa = res.get("asset_analyses", {})
            actionable = res.get("actionable_trades", [])
            pa_summary = res.get("summary", {}).get("per_asset", {}) if isinstance(res.get("summary"), dict) else {}
            decisions = {sym: (r.get("decision") if isinstance(r, dict) else str(r)) for sym, r in pa.items()}
            per_asset_map: dict[str, PerAssetNodeItem] = {}
            for sym, r in pa.items():
                r_dict = r if isinstance(r, dict) else {}
                s_dict = (
                    pa_summary.get(sym, {})
                    if isinstance(pa_summary, dict) and isinstance(pa_summary.get(sym), dict)
                    else {}
                )
                per_asset_map[sym] = {
                    "decision": r_dict.get("decision"),
                    "confidence": r_dict.get("confidence"),
                    "analysis_id": r_dict.get("analysis_id"),
                    "token_usage": {
                        "input_tokens": int(s_dict.get("input_tokens", r_dict.get("input_tokens", 0)) or 0),
                        "output_tokens": int(s_dict.get("output_tokens", r_dict.get("output_tokens", 0)) or 0),
                        "cost_usd": float(s_dict.get("cost_usd", r_dict.get("cost_usd", 0.0)) or 0.0),
                    },
                }
            return {
                "total_analyzed": len(pa),
                "decisions": decisions,
                "actionable_symbols": [sym for sym, _ in actionable] if actionable else [],
                "per_asset": per_asset_map,
                "symbols": list(pa.keys()),
            }
        elif node_name in ("bull_advocate", "bear_dissent", "debate_judge", "rebuttal", "debate"):
            deb_states = (
                res.get("debate_states") or (state.get("debate_states") if isinstance(state, dict) else {}) or {}
            )
            actionable = (
                res.get("actionable_trades")
                or (state.get("actionable_trades") if isinstance(state, dict) else [])
                or []
            )
            syms = [s for s, _ in actionable] if actionable else []
            debate_summary: dict[str, DebateNodeItem] = (
                {
                    s: {
                        "decision": d.get("decision"),
                        "strength": (d.get("verified_bull_claim") or {}).get("strength_score"),
                        "judge_verdict": d.get("investment_verdict") or d.get("final_decision"),
                    }
                    for s, d in deb_states.items()
                }
                if deb_states
                else {}
            )
            return {
                "actionable_count": len(actionable),
                "symbols": syms,
                "actionable_trades": [{"symbol": s} for s in syms],
                "debate_states": debate_summary,
            }
        elif node_name == "reflection":
            sum_refl = res.get("summary", {}).get("reflection", {}) if isinstance(res.get("summary"), dict) else {}
            vix_val = res.get("vix_level", res.get("vix"))
            return {
                "reflection_summary": sum_refl,
                "vix": vix_val,
                "vix_level": vix_val,
            }
        elif node_name == "risk_gate":
            actionable = res.get("actionable_trades", [])
            approved = res.get("approved_trades", [])
            approved_syms = [s for s, _ in approved] if approved else []
            approved_set = set(approved_syms)
            evaluated_trades: list[RiskGateEvaluatedItem] = [{"symbol": s, "approved": True} for s in approved_syms]
            for item in res.get("negotiable_rejections") or []:
                if isinstance(item, dict) and item.get("symbol") and item["symbol"] not in approved_set:
                    evaluated_trades.append({"symbol": item["symbol"], "approved": False})
            return {
                "actionable_count": len(actionable),
                "approved_count": len(approved),
                "approved_symbols": approved_syms,
                "evaluated_trades": evaluated_trades,
            }
        elif node_name == "execution":
            sum_dict = res.get("summary", {}) if isinstance(res.get("summary"), dict) else {}
            sum_exec = sum_dict.get("execution", {}) if isinstance(sum_dict.get("execution"), dict) else {}
            exec_stats = (
                sum_dict.get("execution_stats", {}) if isinstance(sum_dict.get("execution_stats"), dict) else {}
            )
            executed_orders: list[ExecutionOrderItem] = [
                {"symbol": sym, "status": val}
                for sym, val in sum_exec.items()
                if sym not in ("status", "count", "rejected_count")
            ]
            if not executed_orders and isinstance(exec_stats.get("symbols_executed"), list):
                executed_orders = [{"symbol": s, "status": "executed"} for s in exec_stats["symbols_executed"]]
            return {
                "status": sum_exec.get("status", "executed" if executed_orders else "completed"),
                "count": sum_exec.get("count", len(executed_orders)),
                "executed_orders": executed_orders,
            }
    except Exception as exc:
        logger.debug("Workflow execution summary parse skipped: %s", exc)
    return None


def _is_node_skipped(node_name: str, res: Any, state: Any) -> bool:
    """Determine if a node was skipped/bypassed due to empty candidate set."""
    actionable = state.get("actionable_trades", []) if isinstance(state, dict) else []
    if node_name in ("bull_advocate", "bear_dissent", "debate_judge", "rebuttal") and not actionable:
        return True
    if node_name == "execution":
        approved = state.get("approved_trades", []) if isinstance(state, dict) else []
        if not approved and not actionable:
            return True
    return False


def _record_cycle_event(
    node_name: str, cycle_id: Optional[str], res: Any, state: Any, dur_s: float, inp: int, out: int
):
    """Records cryptographic event in TradingCycleEventLog for immutable lineage."""
    if not cycle_id:
        return
    try:
        from monika.core.telemetry.trading_cycle_event_log import CycleEventType, get_cycle_event_log

        event_log = get_cycle_event_log()
        raw_payload = _build_node_payload_summary(node_name, res, state)
        payload: dict[str, Any] = dict(raw_payload) if raw_payload is not None else {}
        payload.update(
            {
                "duration_ms": round(dur_s * 1000, 2),
                "input_tokens": inp,
                "output_tokens": out,
                "is_skipped": _is_node_skipped(node_name, res, state),
            }
        )

        if "fundamental" in node_name:
            ev_type = CycleEventType.STAGE_FUNDAMENTAL
        elif "per_asset" in node_name:
            ev_type = CycleEventType.STAGE_PER_ASSET
        elif "debate" in node_name or node_name in ("bull_advocate", "bear_dissent", "debate_judge", "rebuttal"):
            ev_type = CycleEventType.STAGE_DEBATE
        elif "risk_gate" in node_name:
            ev_type = CycleEventType.RISK_GATE_CHECK
        elif "execution" in node_name:
            ev_type = CycleEventType.ORDER_DISPATCH
        else:
            ev_type = f"node/{node_name}"

        event_log.record_event(
            cycle_id=str(cycle_id),
            event_type=ev_type,
            payload=payload,
        )
    except Exception as e:
        logger.debug(f"[Workflow] EventLog record error for {node_name}: {e}")


_NODE_TO_AGENT_GROUP: dict[str, tuple[str, str]] = {
    "fundamental_analysis": ("macro", "stage1_fundamental"),
    "per_asset_analysis": ("asset_analyst", "stage2_per_asset_primary"),
    "debate": ("judge", "debate_judge"),
    "debate_judge": ("judge", "debate_judge"),
    "risk_gate": ("portfolio_manager", "portfolio_synthesis"),
    "reflection": ("portfolio_manager", "trade_reflection"),
}


async def _emit_agent_room_completion_report(
    node_name: str,
    cycle_id: Optional[str],
    res: Any,
    state: Any,
    dur_s: float,
) -> None:
    mapping = _NODE_TO_AGENT_GROUP.get(node_name)
    if mapping is None or _is_node_skipped(node_name, res, state):
        return
    group_id, agent_role = mapping
    try:
        from monika.application.services.agent_room_service import AgentRoomService

        raw_payload = _build_node_payload_summary(node_name, res, state)
        payload: Optional[dict[str, Any]] = dict(raw_payload) if raw_payload is not None else None
        sym = str(state.get("symbol") or "") if isinstance(state, dict) else ""
        summary_txt = f"Stage '{node_name}' finished in {dur_s:.2f}s."
        await AgentRoomService.record_pipeline_report(
            group_id=group_id,
            agent_role=agent_role,
            title=f"{node_name.replace('_', ' ').title()} Complete",
            summary=summary_txt,
            payload=payload,
            status="completed",
            symbol=sym or None,
            cycle_id=str(cycle_id) if cycle_id else None,
            duration_ms=int(round(dur_s * 1000)),
        )
    except Exception as exc:
        logger.debug("[Workflow] AgentRoom report hook skipped for %s: %s", node_name, exc)


def _wrap_traced_node(node_name: str, node_fn: Any):
    """Wraps a LangGraph node function with distributed tracing, token tracking, and live event broadcasting."""
    if not callable(node_fn) or hasattr(node_fn, "astream") or hasattr(node_fn, "ainvoke"):
        return node_fn

    if inspect.iscoroutinefunction(node_fn):

        @functools.wraps(node_fn)
        async def _traced_async_node_fn(state: Any, *args, **kwargs):
            cycle_id = state.get("cycle_id") if isinstance(state, dict) else None
            sym = ""
            if isinstance(state, dict):
                sym = str(state.get("symbol") or "")
                if not sym and state.get("symbols"):
                    sym = ", ".join(state.get("symbols", []))
            emit_analysis_event("analysis_step_start", {"cycle_id": cycle_id, "step": node_name, "symbol": sym})
            node_group = _NODE_TO_AGENT_GROUP.get(node_name)
            if node_group is not None:
                from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry

                get_agent_interrupt_registry().check_checkpoint(node_group[0])
            t0 = time.time()
            res = None
            try:
                with node_span(node_name, cycle_id=cycle_id) as span_inst:
                    res = await node_fn(state, *args, **kwargs)
                    dur_s = time.time() - t0
                    inp, out = _extract_tokens_from_result(node_name, res)
                    if span_inst:
                        span_inst.set_attribute("input_tokens", inp)
                        span_inst.set_attribute("output_tokens", out)
                        is_skipped = _is_node_skipped(node_name, res, state)
                        span_inst.set_attribute("is_skipped", is_skipped)
                        payload = _build_node_payload_summary(node_name, res, state)
                        if payload:
                            span_inst.set_attribute("output_payload", payload)
            except Exception as exc:
                dur_s = time.time() - t0
                emit_analysis_event(
                    "analysis_step_failed",
                    {
                        "cycle_id": cycle_id,
                        "step": node_name,
                        "duration_s": dur_s,
                        "error": str(exc),
                    },
                )
                logger.error(f"[Workflow] Node '{node_name}' failed after {dur_s:.2f}s: {exc}", exc_info=True)
                raise
            dur_s = time.time() - t0
            inp, out = _extract_tokens_from_result(node_name, res)
            try:
                if inp or out:
                    _graph_runtime().record_context_usage(input_tokens=inp, output_tokens=out, step=node_name)
            except Exception as exc:
                logger.debug("Sync node context usage telemetry skipped (%s): %s", node_name, exc)
            emit_analysis_event(
                "analysis_step_complete",
                {
                    "cycle_id": cycle_id,
                    "step": node_name,
                    "duration_s": dur_s,
                    "duration_ms": dur_s * 1000,
                    "input_tokens": inp,
                    "output_tokens": out,
                },
            )
            _record_cycle_event(node_name, cycle_id, res, state, dur_s, inp, out)
            await _emit_agent_room_completion_report(node_name, cycle_id, res, state, dur_s)
            return res

        return _traced_async_node_fn
    else:

        @functools.wraps(node_fn)
        def _traced_sync_node_fn(state: Any, *args, **kwargs):
            cycle_id = state.get("cycle_id") if isinstance(state, dict) else None
            sym = ""
            if isinstance(state, dict):
                sym = str(state.get("symbol") or "")
                if not sym and state.get("symbols"):
                    sym = ", ".join(state.get("symbols", []))
            emit_analysis_event("analysis_step_start", {"cycle_id": cycle_id, "step": node_name, "symbol": sym})
            node_group = _NODE_TO_AGENT_GROUP.get(node_name)
            if node_group is not None:
                from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry

                get_agent_interrupt_registry().check_checkpoint(node_group[0])
            t0 = time.time()
            res = None
            try:
                with node_span(node_name, cycle_id=cycle_id) as span_inst:
                    res = node_fn(state, *args, **kwargs)
                    dur_s = time.time() - t0
                    inp, out = _extract_tokens_from_result(node_name, res)
                    if span_inst:
                        span_inst.set_attribute("input_tokens", inp)
                        span_inst.set_attribute("output_tokens", out)
                        is_skipped = _is_node_skipped(node_name, res, state)
                        span_inst.set_attribute("is_skipped", is_skipped)
                        payload = _build_node_payload_summary(node_name, res, state)
                        if payload:
                            span_inst.set_attribute("output_payload", payload)
            except Exception as exc:
                dur_s = time.time() - t0
                emit_analysis_event(
                    "analysis_step_failed",
                    {
                        "cycle_id": cycle_id,
                        "step": node_name,
                        "duration_s": dur_s,
                        "error": str(exc),
                    },
                )
                logger.error(f"[Workflow] Node '{node_name}' failed after {dur_s:.2f}s: {exc}", exc_info=True)
                raise
            dur_s = time.time() - t0
            inp, out = _extract_tokens_from_result(node_name, res)
            try:
                if inp or out:
                    _graph_runtime().record_context_usage(input_tokens=inp, output_tokens=out, step=node_name)
            except Exception as exc:
                logger.debug("Sync node context usage telemetry skipped (%s): %s", node_name, exc)
            emit_analysis_event(
                "analysis_step_complete",
                {
                    "cycle_id": cycle_id,
                    "step": node_name,
                    "duration_s": dur_s,
                    "duration_ms": dur_s * 1000,
                    "input_tokens": inp,
                    "output_tokens": out,
                },
            )
            _record_cycle_event(node_name, cycle_id, res, state, dur_s, inp, out)
            return res

        return _traced_sync_node_fn


def build_trading_graph(db_url: Optional[str] = None, checkpointer: Optional[Any] = None) -> Any:
    """
    Menyusun graf yang merepresentasikan siklus penuh AI Trading Agent.
    """
    if StateGraph is None:
        raise RuntimeError("LangGraph is not installed. Please install langgraph to use the trading graph workflow.")

    # PR-04: Authoritative PostgreSQL checkpointer (no SQLite dual-write overhead)
    if checkpointer is None:
        if db_url:
            pg_url = db_url.replace("+asyncpg", "").replace("postgresql+psycopg2", "postgresql")
            if pg_url.startswith(("postgresql://", "postgres://")):
                try:
                    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
                    from psycopg_pool import AsyncConnectionPool

                    pool: Any = AsyncConnectionPool(
                        conninfo=pg_url, max_size=20, kwargs={"autocommit": True, "prepare_threshold": 0}, open=False
                    )
                    pg_checkpointer = AsyncPostgresSaver(pool)
                    setattr(pg_checkpointer, "_needs_setup", True)
                    checkpointer = pg_checkpointer
                    logger.info("LangGraph: Authoritative PostgreSQL checkpointer created (setup pending)")
                except ImportError:
                    logger.warning("langgraph-checkpoint-postgres not installed, using SqliteCheckpointSaver fallback")
                except Exception as e:
                    logger.error(f"PostgreSQL checkpointer init failed: {e}. Using SqliteCheckpointSaver fallback.")

        if checkpointer is None:
            try:
                from monika.core.paths import get_checkpoints_db_path

                sqlite_cp_path = str(get_checkpoints_db_path())
                checkpointer = _graph_runtime().create_checkpoint_saver(sqlite_cp_path)
                logger.info(f"LangGraph: Resilient SqliteCheckpointSaver created at {sqlite_cp_path}")
            except Exception as e:
                logger.warning(f"SqliteCheckpointSaver init failed: {e}, using MemorySaver fallback")
                checkpointer = MemorySaver() if MemorySaver is not None else None

    workflow = StateGraph(TradingState)

    # 1. Define nodes
    workflow.add_node("data_gathering", _wrap_traced_node("data_gathering", fetch_data_node))
    workflow.add_node("fundamental_analysis", _wrap_traced_node("fundamental_analysis", fundamental_analysis_node))
    workflow.add_node("prune_fundamental", _wrap_traced_node("prune_fundamental", prune_after_fundamental))
    workflow.add_node("per_asset_analysis", _wrap_traced_node("per_asset_analysis", per_asset_analysis_node))

    # LangGraph multi-agent debate decomposition: wire decomposed debate subgraph with unified checkpointer and node tracing
    debate_subgraph = build_debate_subgraph(checkpointer=checkpointer, node_wrapper=_wrap_traced_node)
    workflow.add_node("debate", debate_subgraph)

    workflow.add_node("reflection", _wrap_traced_node("reflection", reflection_node))
    workflow.add_node("risk_gate", _wrap_traced_node("risk_gate", risk_gate_node))
    workflow.add_node("plan_refinement", _wrap_traced_node("plan_refinement", plan_refinement_node))
    workflow.add_node("execution", _wrap_traced_node("execution", execution_node))

    # 2. Define edges & entry point
    workflow.set_entry_point("data_gathering")

    # Setelah data gathering, cek apakah budget pause
    def data_routing(state: TradingState) -> str:
        if state.get("should_pause"):
            return "END"
        return "fundamental_analysis"

    workflow.add_conditional_edges(
        "data_gathering", data_routing, {"fundamental_analysis": "fundamental_analysis", "END": END}
    )

    # Setelah fundamental, lanjut ke per_asset
    def fundamental_routing(state: TradingState) -> str:
        if state.get("should_pause"):
            errors = state.get("node_errors", {})
            fund_error = errors.get("fundamental") or ""

            # Permanent errors -> langsung END
            if any(perm in fund_error for perm in ["AuthenticationError", "invalid_api_key", "permanent_error"]):
                return "END"

            retry_count = state.get("fundamental_retry_count", 0)
            if retry_count <= 1:
                return "fundamental_analysis"  # re-run same node
            return "END"

        # NEW: SSVP pre-check sebelum per_asset
        ssvp_blocked = state.get("ssvp_blocked", False)
        if ssvp_blocked:
            ssvp_cds = state.get("ssvp_cds_score", 0.0)
            import logging

            logger = logging.getLogger(__name__)

            retry = state.get("ssvp_retry_count", 0)
            if retry >= 2:
                logger.warning(f"[SSVP] Routing blocked max retries reached: CDS={ssvp_cds:.2f} — ENDING")
                return "END"

            logger.warning(f"[SSVP] Routing blocked: CDS={ssvp_cds:.2f} — triggering Stage 1 re-run (retry {retry})")
            return "fundamental_analysis"  # Re-run Stage 1

        return "prune_fundamental"

    workflow.add_conditional_edges(
        "fundamental_analysis",
        fundamental_routing,
        {"fundamental_analysis": "fundamental_analysis", "prune_fundamental": "prune_fundamental", "END": END},
    )
    workflow.add_edge("prune_fundamental", "per_asset_analysis")

    workflow.add_node("prune_debate", _wrap_traced_node("prune_debate", prune_after_debate))
    workflow.add_edge("per_asset_analysis", "debate")
    workflow.add_edge("debate", "prune_debate")
    workflow.add_edge("prune_debate", "reflection")

    def reflection_routing(state: TradingState) -> str:
        if state.get("should_pause"):
            return "END"
        return "risk_gate"  # Always evaluate — quant alpha may promote WAIT assets

    workflow.add_conditional_edges("reflection", reflection_routing, {"risk_gate": "risk_gate", "END": END})

    workflow.add_node("prune_execution", _wrap_traced_node("prune_execution", prune_before_execution))

    # Setelah risk gate, cek apakah ada trade yang disetujui atau penolakan yang bisa disempurnakan
    def risk_routing(state: TradingState) -> str:
        actionable = state.get("actionable_trades", [])
        if actionable and len(actionable) > 0:
            return "prune_execution"
        if state.get("is_negotiable_rejection") and state.get("refinement_count", 0) < 2:
            return "plan_refinement"
        return "END"

    workflow.add_conditional_edges(
        "risk_gate",
        risk_routing,
        {"prune_execution": "prune_execution", "plan_refinement": "plan_refinement", "END": END},
    )
    workflow.add_edge("plan_refinement", "risk_gate")
    workflow.add_edge("prune_execution", "execution")
    workflow.add_edge("execution", END)

    return workflow.compile(checkpointer=checkpointer)
