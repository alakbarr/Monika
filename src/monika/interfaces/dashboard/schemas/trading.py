# ==============================================================================
# File: interfaces/dashboard/schemas/trading.py
# Description: Trading, Overview, Positions, Orders, Analysis & SSVP Schemas
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import ResponseSchema


class OverviewResponse(ResponseSchema):
    agent_status: str = Field(default="paused")
    open_positions_count: int = Field(default=0)
    account_balance: Optional[float] = None
    account_equity: Optional[float] = None
    daily_pnl: float = Field(default=0.0)
    daily_pnl_pct: Optional[float] = None
    current_drawdown: float = Field(default=0.0)
    drawdown_pct: Optional[float] = None
    trading_paused: bool = Field(default=True)
    kill_switch: bool = Field(default=False)
    system_paused: bool = Field(default=True)
    auto_execute: bool = Field(default=False)
    pause_reason: Optional[str] = None
    vix: Optional[float] = None
    vix_date: Optional[str] = None
    last_analysis_at: Optional[str] = None
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_live: bool = Field(default=False)
    is_paper: bool = Field(default=True)
    strategy_profile: Optional[str] = "penta_multi_asset"
    decision_mode: Optional[str] = "hybrid"


class PositionItem(ResponseSchema):
    id: int
    mt5_ticket: Optional[int] = None
    symbol: str
    direction: str
    volume: float
    initial_volume: Optional[float] = None
    entry_price: float
    price_current: Optional[float] = None
    current_price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    opened_at: Optional[str] = None
    closed_at: Optional[str] = None
    status: str = "open"
    pnl: Optional[float] = None
    floating_pnl: Optional[float] = None
    is_paper: bool = True
    source_strategy_id: Optional[str] = None
    decision_source: Optional[str] = None
    pair_group_id: Optional[str] = None
    trailing_override: Optional[Any] = None
    swap: Optional[float] = None
    mae_pips: Optional[float] = None
    mfe_pips: Optional[float] = None
    slippage_pips: Optional[float] = None
    analysis_id: Optional[int] = None


class OrderLogItem(ResponseSchema):
    id: int
    action: str = "place"
    symbol: str
    params: Optional[Any] = None
    requested_by: Optional[str] = None
    approved_by: Optional[str] = None
    result: Optional[Any] = None
    is_paper: Optional[bool] = None
    source_strategy_id: Optional[str] = None
    timestamp: Optional[str] = None


class ManualOrderPreviewResponse(ResponseSchema):
    symbol: str
    direction: str
    order_type: str = "market"
    expiration_utc: Optional[str] = None
    entry_price: float
    sl: Optional[float] = None
    tp: Optional[float] = None
    volume: float
    sl_distance_pips: Optional[float] = None
    tp_distance_pips: Optional[float] = None
    estimated_risk_usd: Optional[float] = None
    estimated_reward_usd: Optional[float] = None
    rr_ratio: Optional[float] = None
    margin_required: Optional[float] = None
    risk_gate_allowed: bool = False
    risk_gate_reason: Optional[str] = None
    preview_token: Optional[str] = None
    expires_at: Optional[float] = None
    is_paper: bool = True


class ManualOrderSubmitResponse(ResponseSchema):
    status: str
    message: Optional[str] = None
    ticket: Optional[int] = None
    price: Optional[float] = None
    is_paper: bool = True
    result: Dict[str, Any] = Field(default_factory=dict)


class PaperTradingStatsResponse(ResponseSchema):
    total_trades: int = 0
    market_trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate_market_pct: float = 0.0
    win_rate_pct: float = 0.0
    avg_pnl_pct: float = 0.0
    total_pnl_pct: float = 0.0
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    avg_rr_achieved: float = 0.0
    expectancy_per_trade_pct: float = 0.0
    expectancy_per_trade_R: float = 0.0
    has_positive_edge: bool = False
    edge_alert: bool = False
    by_symbol: Dict[str, Any] = Field(default_factory=dict)
    by_confluence: Dict[str, Any] = Field(default_factory=dict)
    by_priced_in: Dict[str, Any] = Field(default_factory=dict)
    session_buckets: Dict[str, Any] = Field(default_factory=dict)
    avg_win_hold_hours: float = 0.0
    avg_loss_hold_hours: float = 0.0
    recent_20: List[Dict[str, Any]] = Field(default_factory=list)


class ActivityLogItem(ResponseSchema):
    id: int
    timestamp: Optional[str] = None
    category: str
    description: str
    related_id: Optional[int] = None
    actor: str


class FactorAnalysisResponse(ResponseSchema):
    days_analyzed: Optional[int] = None
    total_trades_analyzed: Optional[int] = None
    factor_effectiveness: Dict[str, Any] = Field(default_factory=dict)
    insufficient_data: Optional[bool] = None


class EdgeMetricsResponse(ResponseSchema):
    edge_metrics: Dict[str, Any] = Field(default_factory=dict)
    alert: bool = False
    timestamp: str


class AnalysisQualityRealtimeResponse(ResponseSchema):
    period: str = "7d"
    total_actionable_analyses: int = 0
    missing_confluence_score_pct: float = 0.0
    missing_priced_in_score_pct: float = 0.0
    avg_confluence_score: Optional[float] = None
    avg_priced_in_score: Optional[float] = None
    compliance_rate_pct: float = 0.0
    confluence_score_distribution: Dict[str, int] = Field(default_factory=dict)
    closed_trades_7d: int = 0
    win_rate_pct: Optional[float] = None
    alert: bool = False


class SSVPHealthResponse(ResponseSchema):
    calibration: Dict[str, Any] = Field(default_factory=dict)
    inflation: Dict[str, Any] = Field(default_factory=dict)
    status: str = "degraded"
    timestamp: str


class AnalysisItem(ResponseSchema):
    id: int
    symbol: str
    decision: str
    confidence: Optional[float] = None
    generated_at: Optional[str] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    rationale: str = ""
    reevaluation_trigger: Optional[str] = None
    invalidation: str = ""


class DecisionDistributionSymbolStats(ResponseSchema):
    buy: int = 0
    sell: int = 0
    wait: int = 0
    avoid: int = 0
    skip: int = 0
    total: int = 0
    trade_rate_pct: float = 0.0


class DecisionDossierResponse(ResponseSchema):
    status: Optional[str] = "success"
    analysis_id: int
    symbol: str
    decision: str
    confidence: float = 0.0
    generated_at: Optional[str] = None
    market_regime: str = "normal"
    price_at_analysis: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    invalidation_price: Optional[float] = None
    invalidation: Optional[str] = None
    rationale: Optional[str] = None
    stage1_macro: Dict[str, Any] = Field(default_factory=dict)
    stage2_tactical: Dict[str, Any] = Field(default_factory=dict)
    stage3_debate: Dict[str, Any] = Field(default_factory=dict)
    stage4_riskgate: Dict[str, Any] = Field(default_factory=dict)
    stage5_execution: Dict[str, Any] = Field(default_factory=dict)


class DebateOutcomeItem(ResponseSchema):
    id: int
    symbol: str
    decision: str
    confidence: Optional[float] = None
    confluence_score: Optional[float] = None
    risk_multiplier: Optional[float] = None
    rationale: Optional[str] = None
    specialist_adjudication: Optional[Any] = None
    debate_bull_thesis: Optional[Any] = None
    debate_bear_dissent: Optional[Any] = None
    debate_verdict: Optional[str] = None
    debate_reason: Optional[str] = None
    generated_at: Optional[str] = None
    execution_status: Optional[str] = None


class DebateOutcomesResponse(ResponseSchema):
    total: int = 0
    items: List[DebateOutcomeItem] = Field(default_factory=list)


class MT5SignalItem(ResponseSchema):
    id: int
    asset_analysis_id: Optional[int] = None
    symbol: str
    action: str
    status: str
    mt5_ticket: Optional[int] = None
    created_at: Optional[str] = None
    executed_at: Optional[str] = None
    error_message: Optional[str] = None
    decision: Optional[str] = None
    confidence: Optional[float] = None
    confluence_score: Optional[int] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    rationale: Optional[str] = None


class MT5SignalsResponse(ResponseSchema):
    total: int = 0
    executed_count: int = 0
    items: List[MT5SignalItem] = Field(default_factory=list)


class TradeTriggerItem(ResponseSchema):
    id: int
    asset_analysis_id: Optional[int] = None
    trigger_type: str
    status: str
    condition: Optional[Any] = None
    created_at: Optional[str] = None
    fired_at: Optional[str] = None


class TradeTriggersResponse(ResponseSchema):
    total: int = 0
    items: List[TradeTriggerItem] = Field(default_factory=list)


class TradingActionResponse(ResponseSchema):
    status: str
    message: Optional[str] = None
    ticket: Optional[int] = None
    volume: Optional[float] = None
    entry_price: Optional[float] = None
    result: Optional[Any] = None
    symbol: Optional[str] = None
    triggered_at: Optional[str] = None
    forced: Optional[bool] = None
    mode: Optional[str] = None
    injected_at: Optional[str] = None
    executed: Optional[bool] = None
    liquidation: Optional[Any] = None
    cleared: Optional[List[str]] = None
    closed_count: Optional[int] = None
    failed_count: Optional[int] = None
    type: Optional[str] = None
    id: Optional[int] = None
    execution: Optional[Dict[str, Any]] = None


class UnifiedSignalItem(ResponseSchema):
    dossier_id: int
    symbol: str
    signal_category: str  # ai | quant | concordant
    signal_subtype: str
    decision: str
    confidence: Optional[float] = None
    confluence_score: Optional[int] = None
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    decision_source: Optional[str] = None
    source_strategy_id: Optional[str] = None
    arbitration_reason: Optional[str] = None
    execution_status: Optional[str] = None
    execution_notes: Optional[str] = None
    market_regime: Optional[str] = None
    generated_at: Optional[str] = None
    rationale: Optional[str] = None
    quant_scorecard: Optional[Dict[str, Any]] = None
    mt5_signal: Optional[Dict[str, Any]] = None
    trigger: Optional[Dict[str, Any]] = None


class UnifiedSignalsSummary(ResponseSchema):
    ai_total: int = 0
    quant_total: int = 0
    concordant_total: int = 0
    quant_suppressed_or_held: int = 0
    mt5_executed_total: int = 0
    standalone_mt5_count: int = 0


class UnifiedSignalsResponse(ResponseSchema):
    ai_signals: List[UnifiedSignalItem] = Field(default_factory=list)
    quant_signals: List[UnifiedSignalItem] = Field(default_factory=list)
    concordant_signals: List[UnifiedSignalItem] = Field(default_factory=list)
    summary: UnifiedSignalsSummary


class PendingOrderItem(ResponseSchema):
    id: str
    client_order_id: str
    ticket: Optional[int] = None
    symbol: str
    order_type: str
    direction: str
    trigger_price: float
    volume: float
    sl: Optional[float] = None
    tp: Optional[float] = None
    expiration_utc: Optional[str] = None
    status: str
    is_paper: bool = True
    decision_source: Optional[str] = None
    source_strategy_id: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PendingOrdersResponse(ResponseSchema):
    items: List[PendingOrderItem] = Field(default_factory=list)
    total: int = 0


class PendingOrderMutationResponse(ResponseSchema):
    status: str = "ok"
    order: Optional[PendingOrderItem] = None
    message: Optional[str] = None


class TradeHistoryItem(ResponseSchema):
    id: str
    record_type: str
    ticket: Optional[int] = None
    analysis_id: Optional[int] = None
    reflection_id: Optional[int] = None
    symbol: str
    direction: str
    mode: str
    source_category: str
    decision_source: Optional[str] = None
    strategy_id: Optional[str] = None
    volume: Optional[float] = None
    entry_price: Optional[float] = None
    exit_price: Optional[float] = None
    sl: Optional[float] = None
    tp: Optional[float] = None
    pnl_usd: Optional[float] = None
    pnl_pct: Optional[float] = None
    exit_reason: Optional[str] = None
    holding_hours: Optional[float] = None
    mae_pips: Optional[float] = None
    mfe_pips: Optional[float] = None
    slippage_pips: Optional[float] = None
    opened_at: Optional[str] = None
    closed_at: Optional[str] = None


class TradeHistoryResponse(ResponseSchema):
    items: List[TradeHistoryItem] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
