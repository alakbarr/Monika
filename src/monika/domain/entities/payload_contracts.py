"""Canonical TypedDict contracts for cross-layer internal dictionary boundaries.

Centralizing producer/consumer shapes in the domain layer allows Pyright and
architecture parity checks to catch dictionary key drift across boundaries
without importing application, infrastructure, or interface modules.
"""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class StructuralRunwayMetrics(TypedDict):
    """Distance in ATR multiples to nearest opposing structural support & resistance."""

    runway_up_atr: float | None
    runway_dn_atr: float | None


class UsdStrengthProxyResult(TypedDict):
    """Result payload from `compute_usd_strength_proxy`."""

    weighted_usd_change_pct: float
    direction: str
    method: str
    timeframe: NotRequired[str]
    lookback_bars: NotRequired[int]
    components_pct_change: NotRequired[dict[str, float]]
    basket_weight_coverage: NotRequired[float]
    error: NotRequired[str]


class LiquiditySweepContext(TypedDict):
    """Result payload from `detect_liquidity_sweep`."""

    symbol: str
    timeframe: str
    sweep_detected: bool
    sweep_direction: str | None
    structure_confirmed: bool
    valid_for_direction: str | None
    reasons: list[str]
    reference_high: NotRequired[float]
    reference_low: NotRequired[float]
    sweep_time: NotRequired[str]
    sweep_price: NotRequired[float | None]
    asian_high: NotRequired[float]
    asian_low: NotRequired[float]
    confirming_structure: NotRequired[str | None]
    volume_confirmed: NotRequired[bool]


class DebateBucketStats(TypedDict):
    """Per-bucket win rate & PnL metrics for `analyze_debate_impact`."""

    total: int
    win_rate: float
    avg_pnl: float


class DebateImpactReport(TypedDict):
    """Result payload from `analyze_debate_impact`."""

    insufficient_data: NotRequired[bool]
    days_analyzed: NotRequired[int]
    debate_modified: NotRequired[DebateBucketStats]
    original_unmodified: NotRequired[DebateBucketStats]
    total_analyzed: NotRequired[int]
    generated_at: NotRequired[str]


class FactorEffectItem(TypedDict):
    """Per-factor statistical significance entry in `FactorEffectivenessReport`."""

    win_rate: float
    total: int
    wins: int
    assessment: str
    p_value: float
    significant: bool


class FactorEffectivenessReport(TypedDict):
    """Result payload from `compute_factor_effectiveness`."""

    insufficient_data: NotRequired[bool]
    min_required: NotRequired[int]
    days_analyzed: NotRequired[int]
    total_trades_analyzed: NotRequired[int]
    overall_win_rate: NotRequired[float]
    factor_effectiveness: NotRequired[dict[str, FactorEffectItem]]
    insight: NotRequired[str]
    generated_at: NotRequired[str]


class BreakevenUpdatedItem(TypedDict):
    """Single updated position entry returned by `apply_immediate_breakeven`."""

    ticket: Any
    symbol: str
    new_sl: float
    mode: str


class BreakevenSkippedItem(TypedDict):
    """Single skipped position entry returned by `apply_immediate_breakeven`."""

    ticket: Any
    symbol: str
    reason: str


class BreakevenActionResult(TypedDict):
    """Canonical result payload from `apply_immediate_breakeven`."""

    success: bool
    updated_count: int
    message: str
    skipped_count: NotRequired[int]
    updated: NotRequired[list[BreakevenUpdatedItem]]
    skipped: NotRequired[list[BreakevenSkippedItem]]


class OrderReconcileStats(TypedDict):
    """Counters produced by `OrderReconciler.reconcile_orders`."""

    orders_checked: int
    orders_accepted: int
    orders_filled: int
    orders_partially_filled: int
    orders_cancelled: int
    foreign_node_detected: int
    delta_classification: dict[str, int]


class PositionReconcileStats(TypedDict):
    """Counters produced by `OrderReconciler.reconcile_positions`."""

    positions_checked: int
    positions_closed: int
    positions_modified: int
    untracked_adopted: int
    foreign_node_detected: int
    delta_classification: dict[str, int]


class ReconcilePassStats(TypedDict):
    """Merged order + position stats or skip notice produced by `reconcile_once`."""

    orders_checked: NotRequired[int]
    orders_accepted: NotRequired[int]
    orders_filled: NotRequired[int]
    orders_partially_filled: NotRequired[int]
    orders_cancelled: NotRequired[int]
    positions_checked: NotRequired[int]
    positions_closed: NotRequired[int]
    positions_modified: NotRequired[int]
    untracked_adopted: NotRequired[int]
    foreign_node_detected: NotRequired[int]
    delta_classification: NotRequired[dict[str, int]]
    skipped: NotRequired[bool]
    reason: NotRequired[str]


class GraphTokenUsage(TypedDict):
    """Per-asset token counters emitted in workflow graph summaries."""

    input_tokens: int
    output_tokens: int
    cost_usd: float


class PerAssetNodeItem(TypedDict):
    """Per-symbol entry emitted inside `PerAssetNodeSummary['per_asset']`."""

    decision: Any
    confidence: Any
    analysis_id: Any
    token_usage: GraphTokenUsage


class PrefetchNodeSummary(TypedDict):
    """Summary payload for workflow `data_gathering` / `prefetch_data`."""

    events_count: int
    market_regime: Any
    status: str


class FundamentalNodeSummary(TypedDict):
    """Summary payload for workflow `fundamental_analysis`."""

    brief_id: Any
    success: Any
    tool_calls: Any
    elapsed_s: Any
    input_tokens: Any
    output_tokens: Any


class PerAssetNodeSummary(TypedDict):
    """Summary payload for workflow `per_asset_analysis`."""

    total_analyzed: int
    decisions: dict[str, Any]
    actionable_symbols: list[Any]
    per_asset: dict[str, PerAssetNodeItem]
    symbols: list[Any]


class DebateNodeItem(TypedDict):
    """Per-symbol summary entry emitted inside `DebateNodeSummary['debate_states']`."""

    decision: Any
    strength: Any
    judge_verdict: Any


class DebateNodeSummary(TypedDict):
    """Summary payload for workflow debate nodes (`bull_advocate`, `bear_dissent`, `debate_judge`)."""

    actionable_count: int
    symbols: list[Any]
    actionable_trades: list[dict[str, Any]]
    debate_states: dict[str, DebateNodeItem]


class ReflectionNodeSummary(TypedDict):
    """Summary payload for workflow `reflection`."""

    reflection_summary: Any
    vix: Any
    vix_level: Any


class RiskGateEvaluatedItem(TypedDict):
    """Per-symbol approval/rejection entry emitted inside `RiskGateNodeSummary`."""

    symbol: str
    approved: bool


class RiskGateNodeSummary(TypedDict):
    """Summary payload for workflow `risk_gate`."""

    actionable_count: int
    approved_count: int
    approved_symbols: list[Any]
    evaluated_trades: list[RiskGateEvaluatedItem]


class ExecutionOrderItem(TypedDict):
    """Per-order execution status emitted inside `ExecutionNodeSummary`."""

    symbol: str
    status: Any


class ExecutionNodeSummary(TypedDict):
    """Summary payload for workflow `execution`."""

    status: Any
    count: Any
    executed_orders: list[ExecutionOrderItem]


GraphNodeSummary = (
    PrefetchNodeSummary
    | FundamentalNodeSummary
    | PerAssetNodeSummary
    | DebateNodeSummary
    | ReflectionNodeSummary
    | RiskGateNodeSummary
    | ExecutionNodeSummary
)

__all__ = [
    "BreakevenActionResult",
    "BreakevenSkippedItem",
    "BreakevenUpdatedItem",
    "DebateBucketStats",
    "DebateImpactReport",
    "DebateNodeItem",
    "DebateNodeSummary",
    "ExecutionNodeSummary",
    "ExecutionOrderItem",
    "FactorEffectItem",
    "FactorEffectivenessReport",
    "FundamentalNodeSummary",
    "GraphNodeSummary",
    "GraphTokenUsage",
    "LiquiditySweepContext",
    "OrderReconcileStats",
    "PerAssetNodeItem",
    "PerAssetNodeSummary",
    "PositionReconcileStats",
    "PrefetchNodeSummary",
    "ReconcilePassStats",
    "ReflectionNodeSummary",
    "RiskGateEvaluatedItem",
    "RiskGateNodeSummary",
    "StructuralRunwayMetrics",
    "UsdStrengthProxyResult",
]
