# ==============================================================================
# File: interfaces/dashboard/schemas/observability.py
# Description: Traces, Graph State, Token Audit & Decision Quality Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import ResponseSchema


class TracesResponse(ResponseSchema):
    spans: List[Dict[str, Any]] = Field(default_factory=list)
    total: int = 0


class TraceTreeResponse(ResponseSchema):
    trace_id: str
    roots: List[Dict[str, Any]] = Field(default_factory=list)


class TraceSearchResponse(ResponseSchema):
    count: int = 0
    spans: List[Dict[str, Any]] = Field(default_factory=list)


class SlowLlmSpanItem(ResponseSchema):
    name: str
    provider: Optional[str] = None
    model: Optional[str] = None
    duration_ms: float = 0.0
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    cycle_id: Optional[str] = None
    status: str = "OK"
    error: Optional[str] = None
    start_time: Optional[str] = None


class SlowLlmResponse(ResponseSchema):
    threshold_ms: float = 15000.0
    count: int = 0
    spans: List[SlowLlmSpanItem] = Field(default_factory=list)


class GraphNodeTokens(ResponseSchema):
    input: int = 0
    output: int = 0
    total: int = 0
    cost_usd: float = 0.0


class GraphNodeItem(ResponseSchema):
    id: str
    name: str
    stage: str
    status: str
    duration_ms: float = 0.0
    tokens: GraphNodeTokens
    input_summary: str = ""
    output_payload: Optional[Dict[str, Any]] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    error: Optional[str] = None


class GraphEdgeItem(ResponseSchema):
    from_node: str = Field(..., alias="from")
    to: str
    label: Optional[str] = None


class GraphCycleItem(ResponseSchema):
    cycle_id: str
    label: Optional[str] = None
    status: str = "completed"
    timestamp: Optional[str] = None
    duration_ms: Optional[float] = None


class GraphStateResponse(ResponseSchema):
    cycle_id: str
    status: str = "idle"
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    total_duration_ms: float = 0.0
    total_tokens: GraphNodeTokens
    available_cycles: List[GraphCycleItem] = Field(default_factory=list)
    available_symbols: List[str] = Field(default_factory=list)
    selected_symbol: Optional[str] = None
    nodes: List[GraphNodeItem] = Field(default_factory=list)
    edges: List[Dict[str, Any]] = Field(default_factory=list)


class CycleTraceSummaryResponse(ResponseSchema):
    cycle_id: str
    summary: Dict[str, Any] = Field(default_factory=dict)
    spans: List[Dict[str, Any]] = Field(default_factory=list)
    graph_state: Optional[GraphStateResponse] = None


class PlaybookTreeResponse(ResponseSchema):
    name: str = "Trading Playbooks"
    type: str = "root"
    children: List[Dict[str, Any]] = Field(default_factory=list)


class PromptCacheMetricsResponse(ResponseSchema):
    overall_hit_rate_pct: float = 0.0
    total_cached_tokens: int = 0
    total_input_tokens: int = 0
    total_cache_creation_tokens: int = 0
    cycles: List[Dict[str, Any]] = Field(default_factory=list)


class ToolLatenciesResponse(ResponseSchema):
    total_tool_calls: int = 0
    tools: List[Dict[str, Any]] = Field(default_factory=list)


class TrajectoriesResponse(ResponseSchema):
    total: int = 0
    trajectories: List[Dict[str, Any]] = Field(default_factory=list)


class CycleLineageResponse(ResponseSchema):
    cycle_id: str
    integrity_valid: bool = False
    integrity_error: Optional[str] = None
    total_events: int = 0
    events: List[Dict[str, Any]] = Field(default_factory=list)
    lineage: List[Dict[str, Any]] = Field(default_factory=list)
    start_time: Optional[str] = None
    end_time: Optional[str] = None


class OperatorFeedbackSubmitResponse(ResponseSchema):
    status: str = "recorded"
    feedback: Dict[str, Any] = Field(default_factory=dict)


class OperatorFeedbackListResponse(ResponseSchema):
    cycle_id: str
    total: int = 0
    feedback: List[Dict[str, Any]] = Field(default_factory=list)


class DecisionQualityTelemetryResponse(ResponseSchema):
    decision_quality: Dict[str, Any] = Field(default_factory=dict)
    behavioral_diagnostics: Dict[str, Any] = Field(default_factory=dict)


class TokenSummaryResponse(ResponseSchema):
    time_window_hours: int = 24
    period_hours: Optional[int] = None
    total_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    pure_content_tokens: int = 0
    thinking_pct_of_output: float = 0.0
    total_tokens: int = 0
    cached_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_hit_rate_pct: float = 0.0
    total_cost_usd: float = 0.0
    avg_latency_ms: float = 0.0
    success_count: int = 0
    fallback_count: int = 0
    rate_limit_count: int = 0
    error_count: int = 0
    context_tracker: Optional[Dict[str, Any]] = None


class ContextTrackerResponse(ResponseSchema):
    cycle_id: Optional[str] = None
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    used_tokens: int = 0
    last_turn_context_tokens: int = 0
    max_context_window: int = 0
    utilization_ratio: float = 0.0
    utilization_pct: float = 0.0
    cache_hit_rate: float = 0.0
    span_count: int = 0
    active_cycles: Optional[int] = None
    details: Optional[Dict[str, Any]] = None


class TokenRolesResponse(ResponseSchema):
    total_roles: int = 0
    items: List[Dict[str, Any]] = Field(default_factory=list)


class TokenSubsystemsResponse(ResponseSchema):
    total_subsystems: int = 0
    items: List[Dict[str, Any]] = Field(default_factory=list)


class TokenSymbolsResponse(ResponseSchema):
    total_symbols: int = 0
    items: List[Dict[str, Any]] = Field(default_factory=list)


class TokenRecentResponse(ResponseSchema):
    total: int = 0
    items: List[Dict[str, Any]] = Field(default_factory=list)


class TokenCyclesResponse(ResponseSchema):
    total_turns: int = 0
    total_cycles: int = 0
    total_cost_usd: float = 0.0
    avg_cost_per_turn_usd: float = 0.0
    cycles: List[Dict[str, Any]] = Field(default_factory=list)
    items: List[Dict[str, Any]] = Field(default_factory=list)


class TokenPerTurnCostResponse(ResponseSchema):
    time_window_hours: int = 24
    total_turns: int = 0
    total_cost_usd: float = 0.0
    avg_cost_per_turn_usd: float = 0.0
    cycle_count: int = 0
