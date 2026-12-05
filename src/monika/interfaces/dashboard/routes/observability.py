# ==============================================================================
# File: logging_observability/dashboard/routes/observability.py
# Description: Traces, Graph State, and Deep Observability Endpoints
# ==============================================================================

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.core.paths import get_repo_root
from monika.interfaces.dashboard.routes.observability_graph import (
    build_graph_state_for_cycle as _build_graph_state_for_cycle,
)
from monika.interfaces.dashboard.schemas import (
    CycleLineageResponse,
    CycleTraceSummaryResponse,
    DecisionQualityTelemetryResponse,
    GraphStateResponse,
    OperatorFeedbackListResponse,
    OperatorFeedbackSubmitResponse,
    PlaybookTreeResponse,
    PromptCacheMetricsResponse,
    ToolLatenciesResponse,
    TrajectoriesResponse,
    TracesResponse,
    TraceTreeResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Observability")

observability_router = APIRouter(
    prefix="/api/v1",
    tags=["Observability"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@observability_router.get("/traces", response_model=TracesResponse, tags=["Observability"])
async def get_traces(
    cycle_id: Optional[str] = Query(None, description="Filter spans by cycle_id"),
    trace_id: Optional[str] = Query(None, description="Filter spans by trace_id"),
    kind: Optional[str] = Query(None, description="Filter by kind: cycle, node, llm, tool"),
    limit: int = Query(100, ge=1, le=1000, description="Max spans to return"),
):
    """Retrieve distributed trace spans from the in-memory trace store."""
    from monika.core.telemetry.tracing.exporters import global_trace_store

    spans = global_trace_store.get_spans(limit=limit, trace_id=trace_id, cycle_id=cycle_id, kind=kind)
    return {"spans": spans, "total": len(spans)}


@observability_router.get("/traces/{trace_id}", response_model=TraceTreeResponse, tags=["Observability"])
async def get_trace_tree(trace_id: str):
    """Retrieve hierarchical trace tree for a specific trace_id."""
    from monika.core.telemetry.tracing.exporters import global_trace_store

    tree = global_trace_store.get_trace_tree(trace_id)
    if not tree:
        return JSONResponse(status_code=404, content={"detail": f"Trace {trace_id} not found."})
    return {"trace_id": trace_id, "roots": tree}


@observability_router.get("/traces/cycle/{cycle_id}", response_model=CycleTraceSummaryResponse, tags=["Observability"])
async def get_cycle_trace_summary(cycle_id: str, symbol: Optional[str] = Query(None)):
    """Retrieve aggregate telemetry and trace spans for a cycle."""
    from monika.core.telemetry.tracing.exporters import global_trace_store

    summary = global_trace_store.get_cycle_summary(cycle_id)
    spans = global_trace_store.get_spans(limit=500, cycle_id=cycle_id)
    graph_state = _build_graph_state_for_cycle(cycle_id, symbol=symbol)
    return {"cycle_id": cycle_id, "summary": summary, "spans": spans, "graph_state": graph_state}


@observability_router.get("/observability/graph-state", response_model=GraphStateResponse, tags=["Observability"])
async def get_graph_state(
    cycle_id: Optional[str] = Query(None, description="Filter graph state by cycle_id. Defaults to latest cycle."),
    symbol: Optional[str] = Query(None, description="Filter graph state and token/trade breakdown by asset symbol."),
):
    """Retrieve topology, execution status, latencies, tokens, and payloads for pipeline visualizer."""
    return _build_graph_state_for_cycle(cycle_id, symbol=symbol)


@observability_router.get("/observability/playbook-tree", response_model=PlaybookTreeResponse, tags=["Observability"])
async def get_playbook_tree():
    """Retrieve Playbook lineage tree combining DB rules and playbook markdown files."""
    from monika.application.services.observability_query_service import ObservabilityQueryService

    base_dir = get_repo_root()
    return await ObservabilityQueryService.get_playbook_tree(skills_base_dir=base_dir)


@observability_router.get(
    "/observability/prompt-cache-metrics", response_model=PromptCacheMetricsResponse, tags=["Observability"]
)
async def get_prompt_cache_metrics(limit: int = Query(20, ge=1, le=100)):
    """Retrieve prompt cache hit vs miss rate per cycle."""
    from monika.application.services.observability_query_service import ObservabilityQueryService

    return await ObservabilityQueryService.get_prompt_cache_metrics(limit=limit)


@observability_router.get("/observability/tool-latencies", response_model=ToolLatenciesResponse, tags=["Observability"])
async def get_tool_latencies():
    """Retrieve latency distribution histograms for tool calls."""
    from monika.core.telemetry.tracing.exporters import global_trace_store

    tool_spans = global_trace_store.get_spans(limit=1000, kind="tool")
    stats_by_tool: Dict[str, Dict[str, Any]] = {}
    for s in tool_spans:
        tname = s.get("name") or s.get("attributes", {}).get("tool.name") or "unknown_tool"
        duration = s.get("duration_ms", 0.0)
        if tname not in stats_by_tool:
            stats_by_tool[tname] = {
                "tool_name": tname,
                "count": 0,
                "durations": [],
                "buckets": {"<50ms": 0, "50-200ms": 0, "200-500ms": 0, "500-1000ms": 0, ">1000ms": 0},
            }
        rec = stats_by_tool[tname]
        rec["count"] += 1
        rec["durations"].append(duration)
        if duration < 50:
            rec["buckets"]["<50ms"] += 1
        elif duration < 200:
            rec["buckets"]["50-200ms"] += 1
        elif duration < 500:
            rec["buckets"]["200-500ms"] += 1
        elif duration < 1000:
            rec["buckets"]["500-1000ms"] += 1
        else:
            rec["buckets"][">1000ms"] += 1

    summary: List[Dict[str, Any]] = []
    for tname, data in stats_by_tool.items():
        durations = sorted(data["durations"])
        cnt = data["count"]
        summary.append(
            {
                "tool_name": tname,
                "call_count": cnt,
                "avg_ms": round(sum(durations) / cnt, 2) if cnt else 0.0,
                "p50_ms": round(durations[int(cnt * 0.5)] if cnt else 0.0, 2),
                "p90_ms": round(durations[int(cnt * 0.9)] if cnt else 0.0, 2),
                "p99_ms": round(durations[int(cnt * 0.99)] if cnt else 0.0, 2),
                "buckets": data["buckets"],
            }
        )
    summary.sort(key=lambda x: x["call_count"], reverse=True)
    return {"total_tool_calls": len(tool_spans), "tools": summary}


@observability_router.get("/observability/trajectories", response_model=TrajectoriesResponse, tags=["Observability"])
async def get_trade_trajectories(limit: int = Query(50, ge=1, le=500)):
    """Retrieve logged trade decision trajectories from TradeTrajectoryLogger JSONL logs."""
    from monika.application.benchmark.trade_trajectory_logger import TradeTrajectoryLogger

    records = TradeTrajectoryLogger().load_recent_trajectories(limit=limit)
    return {"total": len(records), "trajectories": records}


@observability_router.get(
    "/observability/cycles/{cycle_id}/lineage", response_model=CycleLineageResponse, tags=["Observability"]
)
async def get_cycle_decision_lineage(cycle_id: str, target_seq: Optional[int] = Query(None)):
    """Retrieve decision lineage and SHA-256 chain integrity for a trading cycle."""
    from monika.core.telemetry.trading_cycle_event_log import get_cycle_event_log

    event_log = get_cycle_event_log()
    reconstruction = event_log.reconstruct_cycle(cycle_id)
    is_valid, reason = event_log.verify_cycle_integrity(cycle_id)
    lineage = []
    if target_seq is not None:
        lineage = [e.to_dict() for e in event_log.trace_decision_lineage(cycle_id, target_seq)]

    return {
        "cycle_id": cycle_id,
        "integrity_valid": is_valid,
        "integrity_error": reason,
        "total_events": reconstruction.get("total_events", 0),
        "events": reconstruction.get("events", []),
        "lineage": lineage,
        "start_time": reconstruction.get("start_time"),
        "end_time": reconstruction.get("end_time"),
    }


class OperatorFeedbackRequest(BaseModel):
    rating: int = Field(ge=1, le=5, description="Feedback score from 1 (poor) to 5 (excellent)")
    category: str = Field(min_length=1, max_length=64, description="Feedback category")
    note: str = Field(default="", max_length=2000, description="Operator rationale note")
    operator_id: str = Field(default="operator", min_length=1, max_length=64)
    symbol: Optional[str] = Field(default=None, max_length=32)
    target_event_seq: Optional[int] = Field(default=None, ge=1)


@observability_router.post(
    "/observability/cycles/{cycle_id}/feedback",
    response_model=OperatorFeedbackSubmitResponse,
    tags=["Observability"],
)
@require_role(Role.OPERATOR)
async def submit_cycle_operator_feedback(cycle_id: str, payload: OperatorFeedbackRequest, request: Request):
    """Record operator feedback for a trading cycle and append it to cryptographic cycle log."""
    from monika.core.telemetry.operator_feedback import get_operator_feedback_manager

    try:
        fb = get_operator_feedback_manager().submit_feedback(
            cycle_id=cycle_id,
            rating=payload.rating,
            category=payload.category,
            note=payload.note,
            operator_id=payload.operator_id,
            symbol=payload.symbol,
            target_event_seq=payload.target_event_seq,
        )
    except ValueError as exc:
        from monika.core.security.log_redactor import redact_sensitive_text

        raise HTTPException(status_code=422, detail=redact_sensitive_text(str(exc))) from exc
    return {"status": "recorded", "feedback": fb.to_dict()}


@observability_router.get(
    "/observability/cycles/{cycle_id}/feedback",
    response_model=OperatorFeedbackListResponse,
    tags=["Observability"],
)
@require_role(Role.VIEWER)
async def list_cycle_operator_feedback(cycle_id: str, request: Request):
    """Retrieve recorded operator feedback items for a trading cycle."""
    from monika.core.telemetry.operator_feedback import get_operator_feedback_manager

    records = get_operator_feedback_manager().get_feedback_for_cycle(cycle_id)
    return {"cycle_id": cycle_id, "total": len(records), "feedback": [r.to_dict() for r in records]}


@observability_router.get(
    "/observability/decision-quality",
    response_model=DecisionQualityTelemetryResponse,
    tags=["Observability"],
)
@require_role(Role.VIEWER)
async def get_decision_quality_and_behavioral_telemetry(
    request: Request,
    days_back: int = 30,
    symbol: Optional[str] = None,
):
    """Return DecisionQuality (WAIT-regret & Brier score) and Behavioral Diagnostics telemetry."""
    from monika.application.services.observability_query_service import ObservabilityQueryService

    return await ObservabilityQueryService.get_decision_quality_and_behavioral(days_back=days_back, symbol=symbol)
