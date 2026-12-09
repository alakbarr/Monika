# ==============================================================================
# File: interfaces/dashboard/schemas/benchmark.py
# Description: Benchmark & Backtest API Response Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import ResponseSchema


class BenchmarkTaskItem(ResponseSchema):
    id: str
    category: str
    mode: str
    is_decision_model: bool = False


class BenchmarkTasksResponse(ResponseSchema):
    total: int = 0
    tasks: List[BenchmarkTaskItem] = Field(default_factory=list)
    categories: List[str] = Field(default_factory=list)


class BenchmarkModelsResponse(ResponseSchema):
    candidates: List[str] = Field(default_factory=list)
    tiers: Dict[str, Any] = Field(default_factory=dict)
    router_matrix: Dict[str, Any] = Field(default_factory=dict)
    defaults: Dict[str, Any] = Field(default_factory=dict)


class BenchmarkRunItem(ResponseSchema):
    id: int
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    judge_model: Optional[str] = None
    reference_model: Optional[str] = None
    tasks_count: int = 0
    models_count: int = 0
    is_running: bool = False


class BenchmarkRunsResponse(ResponseSchema):
    total: int = 0
    runs: List[BenchmarkRunItem] = Field(default_factory=list)


class BenchmarkRunDetailResponse(ResponseSchema):
    run: Dict[str, Any] = Field(default_factory=dict)
    total_results: int = 0
    report_markdown: str = ""
    results: List[Dict[str, Any]] = Field(default_factory=list)


class BenchmarkComparisonItem(ResponseSchema):
    id: int
    run_id: Optional[int] = None
    task_id: str
    category: Optional[str] = None
    model_name: str
    provider: Optional[str] = None
    provider_route: str = "direct"
    score: Optional[float] = None
    deterministic_score: Optional[float] = None
    judge_overall: Optional[float] = None
    latency_s: float = 0.0
    cost_usd: float = 0.0
    cost_usd_no_cache: float = 0.0
    cost_usd_with_cache: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    thinking_tokens: int = 0
    schema_valid: Optional[bool] = None
    error: Optional[str] = None
    created_at: Optional[str] = None


class BenchmarkCompareResponse(ResponseSchema):
    task_id: str
    total_evaluations: int = 0
    comparisons: List[BenchmarkComparisonItem] = Field(default_factory=list)


class BenchmarkQuadrantResponse(ResponseSchema):
    run_id: int
    quadrant: List[Dict[str, Any]] = Field(default_factory=list)
    points: List[Dict[str, Any]] = Field(default_factory=list)


class BenchmarkLeaderboardItem(ResponseSchema):
    model_name: str
    avg_score: float = 0.0
    pass_rate_pct: float = 0.0
    avg_latency_s: float = 0.0
    avg_cost_usd: float = 0.0
    total_tokens: int = 0
    total_tasks: int = 0
    errors: int = 0
    composite_rank: float = 0.0


class BenchmarkLeaderboardResponse(ResponseSchema):
    run_id: Optional[int] = None
    leaderboard: List[BenchmarkLeaderboardItem] = Field(default_factory=list)


class BenchmarkTriggerResponse(ResponseSchema):
    status: str = "queued"
    message: str
    tasks_count: int = 0
    models_count: int = 0
    tier: str = "Custom"
    use_fixtures: bool = False


class BacktestRunItem(ResponseSchema):
    id: int
    mode: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    step_hours: Optional[int] = None
    initial_equity: float
    final_equity: Optional[float] = None
    total_trades: Optional[int] = None
    win_rate: Optional[float] = None
    win_rate_pct: Optional[float] = None
    profit_factor: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    created_at: Optional[str] = None
    custom_strategy_id: Optional[str] = None
    custom_strategy_name: Optional[str] = None
    symbol: Optional[str] = None
    timeframe: Optional[str] = None


class BacktestTradeItem(ResponseSchema):
    id: int
    symbol: str
    direction: str
    entry_time: Optional[str] = None
    entry_price: float
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    pnl_pips: Optional[float] = None
    pnl_pct: Optional[float] = None
    executed_lots: Optional[float] = None
    confidence: Optional[float] = None
    rationale: Optional[str] = None
    source_strategy_id: Optional[str] = None
    decision_source: Optional[str] = None


class BacktestRunsResponse(ResponseSchema):
    total: int = 0
    runs: List[BacktestRunItem] = Field(default_factory=list)


class BacktestRunDetailsResponse(ResponseSchema):
    run: BacktestRunItem
    trades_count: int = 0
    total_trades: int = 0
    offset: int = 0
    limit: Optional[int] = None
    trades: List[BacktestTradeItem] = Field(default_factory=list)


class BacktestTriggerResponse(ResponseSchema):
    status: str = "queued"
    message: str
