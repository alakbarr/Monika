# ==============================================================================
# File: interfaces/dashboard/schemas/market.py
# Description: Market Data, Chart Workspace, Indicators, News, Calendar & Macro Schemas
# ==============================================================================

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from monika.core.serialization import finite_float_or_none
from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class ChartConfigSaveRequest(BaseModel):
    """Request payload for saving global or per-symbol chart workspace configuration."""

    scope: str = Field(default="global", pattern="^(global|symbol)$")
    symbol: Optional[str] = Field(default=None, max_length=20)
    config: dict[str, Any] = Field(default_factory=dict)


class TechnicalIndicatorsResponse(ResponseSchema):
    symbol: str
    timeframe: str
    indicators: Dict[str, Any] = Field(default_factory=dict)
    total_indicators: int = 0
    timestamp: str


class OrderBlockItem(ResponseSchema):
    id: Optional[int] = None
    direction: Optional[str] = None
    type: Optional[str] = None
    price_high: Optional[float] = None
    price_low: Optional[float] = None
    top: Optional[float] = None
    bottom: Optional[float] = None
    formed_at: Optional[str] = None
    start_time: Optional[int] = None
    end_time: Optional[int] = None


class StructureBreakItem(ResponseSchema):
    id: Optional[int] = None
    type: str
    direction: str
    price: float
    formed_at: Optional[str] = None
    time: Optional[int] = None


class FVGItem(ResponseSchema):
    id: Optional[int] = None
    direction: Optional[str] = None
    type: Optional[str] = None
    gap_high: Optional[float] = None
    gap_low: Optional[float] = None
    top: Optional[float] = None
    bottom: Optional[float] = None
    top_price: Optional[float] = None
    bottom_price: Optional[float] = None
    formed_at: Optional[str] = None
    start_time: Optional[int] = None
    end_time: Optional[int] = None


class TimesFMQuantiles(ResponseSchema):
    q10: List[float] = Field(default_factory=list)
    q50: List[float] = Field(default_factory=list)
    q90: List[float] = Field(default_factory=list)

    @field_validator("q10", "q50", "q90", mode="before")
    @classmethod
    def _coerce_float_list(cls, value: Any) -> List[float]:
        if not isinstance(value, (list, tuple)):
            return []
        out: List[float] = []
        for item in value:
            fv = finite_float_or_none(item)
            if fv is not None:
                out.append(fv)
        return out


class TimesFMConeItem(ResponseSchema):
    generated_at: Optional[str] = None
    quantiles: Optional[TimesFMQuantiles] = None
    reachability_envelope: List[Any] = Field(default_factory=list)
    horizon_steps: int = 12
    horizon_hours: Optional[int] = None
    drift: float = 0.0

    @field_validator("quantiles", mode="before")
    @classmethod
    def _coerce_quantiles(cls, value: Any) -> Any:
        return value if isinstance(value, Mapping) else None


class LiquidityZoneItem(ResponseSchema):
    id: Optional[int] = None
    type: Optional[str] = None
    price: Optional[float] = None
    zone_high: Optional[float] = None
    zone_low: Optional[float] = None
    identified_at: Optional[str] = None


class VolumeProfileLevels(ResponseSchema):
    poc: float
    vah: float
    val: float


class ChartStructurePayload(ResponseSchema):
    order_blocks: List[OrderBlockItem] = Field(default_factory=list)
    structure_breaks: List[StructureBreakItem] = Field(default_factory=list)
    breaks: List[StructureBreakItem] = Field(default_factory=list)
    fair_value_gaps: List[FVGItem] = Field(default_factory=list)
    liquidity_zones: List[LiquidityZoneItem] = Field(default_factory=list)
    liquidity_pools: List[LiquidityZoneItem] = Field(default_factory=list)
    volume_profile: Optional[VolumeProfileLevels] = None
    timesfm_cone: Optional[TimesFMConeItem] = None
    timesfm: Optional[TimesFMConeItem] = None


class MarketStructureResponse(ResponseSchema):
    symbol: str
    timeframe: str
    order_blocks: List[OrderBlockItem] = Field(default_factory=list)
    structure_breaks: List[StructureBreakItem] = Field(default_factory=list)
    breaks: List[StructureBreakItem] = Field(default_factory=list)
    fair_value_gaps: List[FVGItem] = Field(default_factory=list)
    liquidity_pools: List[LiquidityZoneItem] = Field(default_factory=list)
    volume_profile: Optional[VolumeProfileLevels] = None
    timesfm_cone: Optional[TimesFMConeItem] = None
    timestamp: str


class OhlcvCandleItem(ResponseSchema):
    time: float
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class MarketCandlesResponse(ResponseSchema):
    symbol: str
    timeframe: str
    count: int = 0
    candles: List[OhlcvCandleItem] = Field(default_factory=list)
    status: Optional[str] = None
    source: Optional[str] = None
    is_synthetic: Optional[bool] = None
    spread: Optional[float] = None
    timestamp: Optional[str] = None


class ChartConfigBundleResponse(ResponseSchema):
    global_config: Optional[Dict[str, Any]] = Field(default=None, alias="global")
    symbols: Dict[str, Any] = Field(default_factory=dict)
    presets: Optional[Dict[str, Any]] = None
    updated_at: Optional[str] = None


class ChartConfigSaveResponse(ResponseSchema):
    status: str = "ok"
    scope: str = "global"
    symbol: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    bundle: Optional[Dict[str, Any]] = None


class ChartConfigDeleteResponse(ResponseSchema):
    status: str = "ok"
    symbol: str
    deleted: bool = False
    bundle: Optional[Dict[str, Any]] = None


class ChartWorkspaceResponse(ResponseSchema):
    symbol: str
    timeframe: str
    count: int = 0
    source: Optional[str] = None
    is_synthetic: Optional[bool] = None
    spread: Optional[float] = None
    workspace_config: Dict[str, Any] = Field(default_factory=dict)
    config: Dict[str, Any] = Field(default_factory=dict)
    candles: List[OhlcvCandleItem] = Field(default_factory=list)
    indicator_series: Dict[str, Any] = Field(default_factory=dict)
    indicators: Dict[str, Any] = Field(default_factory=dict)
    pivot_points: Optional[Dict[str, Any]] = None
    indicator_summary: Dict[str, Any] = Field(default_factory=dict)
    summary: List[Dict[str, Any]] = Field(default_factory=list)
    structure: Optional[ChartStructurePayload] = None
    active_positions: List[Dict[str, Any]] = Field(default_factory=list)
    positions: List[Dict[str, Any]] = Field(default_factory=list)
    latest_ai_proposal: Optional[Dict[str, Any]] = None
    ai_proposals: List[Dict[str, Any]] = Field(default_factory=list)


class CalendarEventItem(ResponseSchema):
    id: int
    event_name: str
    country: Optional[str] = None
    currency: Optional[str] = None
    impact: Optional[str] = None
    actual: Optional[str] = None
    forecast: Optional[str] = None
    previous: Optional[str] = None
    event_time: Optional[str] = None
    surprise_score: Optional[float] = None


class ClassifiedNewsItem(ResponseSchema):
    id: int
    source: Optional[str] = None
    title: str
    summary: Optional[str] = None
    url: Optional[str] = None
    published_at: Optional[str] = None
    currency_tags: Optional[str] = None
    fetched_at: Optional[str] = None
    impact: Optional[str] = None
    sentiment: Optional[str] = None
    key_data_point: Optional[str] = None


class AggregatedSentimentResponse(ResponseSchema):
    period_hours: int = 24
    total_articles: int = 0
    currencies: Dict[str, Dict[str, int]] = Field(default_factory=dict)
    timestamp: str


class COTReportItem(ResponseSchema):
    id: Optional[int] = None
    report_date: Optional[str] = None
    market_code: str
    dealer_long: float = 0.0
    dealer_short: float = 0.0
    asset_mgr_long: float = 0.0
    asset_mgr_short: float = 0.0
    leveraged_long: float = 0.0
    leveraged_short: float = 0.0
    net_position: float = 0.0


class FedWatchResponse(ResponseSchema):
    fedwatch: List[Dict[str, Any]] = Field(default_factory=list)
    central_banks: List[Dict[str, Any]] = Field(default_factory=list)
    total_fedwatch: int = 0
    total_central_banks: int = 0


class YieldsResponse(ResponseSchema):
    treasury_yields: List[Dict[str, Any]] = Field(default_factory=list)
    spread_2s10s: Optional[float] = None
    is_inverted: bool = False
    global_bonds: List[Dict[str, Any]] = Field(default_factory=list)


class FearGreedResponse(ResponseSchema):
    current_value: int = 50
    classification: str = "Neutral"
    wow_change: Optional[float] = None
    history_7d: List[Dict[str, Any]] = Field(default_factory=list)
    interpretation: Optional[str] = None
    fetched_at: Optional[str] = None


class SentimentCompositeResponse(ResponseSchema):
    crypto: Optional[Any] = None
    forex_myfxbook: Optional[Any] = None
    forex_fxssi: Optional[Any] = None
    institutional_cot: List[COTReportItem] = Field(default_factory=list)
    timestamp: str


class NewsFeedItem(ResponseSchema):
    id: int
    source: Optional[str] = None
    title: str
    summary: Optional[str] = None
    full_content: Optional[str] = None
    has_full_content: bool = False
    url: Optional[str] = None
    published_at: Optional[str] = None
    currency_tags: Optional[str] = None
    fetched_at: Optional[str] = None
    impact: Optional[str] = None
    sentiment: Optional[str] = None
    key_data_point: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class NewsFeedResponse(ResponseSchema):
    items: List[NewsFeedItem] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
    sources: List[str] = Field(default_factory=list)


class NewsFetchFullResponse(ResponseSchema):
    news_id: int
    status: str  # ok | paywalled | ssrf_blocked | error
    full_content: Optional[str] = None
    title: Optional[str] = None
    engine: Optional[str] = None
    detail: Optional[str] = None
    cached: bool = False


class TwitterFeedItem(ResponseSchema):
    id: int
    handle: str
    tweet_id: Optional[str] = None
    title: str
    content: str
    url: Optional[str] = None
    published_at: Optional[str] = None
    fetched_at: Optional[str] = None
    currency_tags: Optional[str] = None
    impact: Optional[str] = None
    sentiment: Optional[str] = None
    is_repost: bool = False
    retweet_context: Optional[str] = None
    is_pinned: bool = False
    media_urls: List[str] = Field(default_factory=list)


class TwitterSessionHealth(ResponseSchema):
    status: str  # healthy | degraded | missing
    total_sessions: int = 0
    active_sessions: int = 0
    quarantined_sessions: int = 0
    masked_sessions: List[str] = Field(default_factory=list)


class TwitterFeedResponse(ResponseSchema):
    items: List[TwitterFeedItem] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
    handles: List[str] = Field(default_factory=list)
    session_health: TwitterSessionHealth


class ChartDrawingItem(ResponseSchema):
    id: str
    symbol: str
    timeframe: str
    drawing_type: str
    points: List[Dict[str, Any]] = Field(default_factory=list)
    style: Dict[str, Any] = Field(default_factory=dict)
    label: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ChartDrawingListResponse(ResponseSchema):
    symbol: str
    timeframe: Optional[str] = None
    items: List[ChartDrawingItem] = Field(default_factory=list)


class ChartDrawingMutationResponse(ResponseSchema):
    status: str = "ok"
    drawing: Optional[ChartDrawingItem] = None
    deleted: Optional[bool] = None
    id: Optional[str] = None


class CustomIndicatorItem(ResponseSchema):
    id: str
    slug: str
    name: str
    description: Optional[str] = None
    render_mode: str = "oscillator"
    default_params: Dict[str, Any] = Field(default_factory=dict)
    python_code: str
    mql5_code: Optional[str] = None
    validation_status: str = "unvalidated"
    validation_report: Optional[Dict[str, Any]] = None
    wilson_lcb: Optional[float] = None
    brier_score: Optional[float] = None
    ece: Optional[float] = None
    honest_feasibility_stop: bool = False
    is_active: bool = True
    created_by: str = "user"
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class CustomIndicatorListResponse(ResponseSchema):
    indicators: List[CustomIndicatorItem] = Field(default_factory=list)


class CustomIndicatorUpsertRequest(BaseSchema):
    name: str = Field(..., min_length=1, max_length=120)
    slug: Optional[str] = Field(default=None, max_length=80)
    description: Optional[str] = Field(default=None, max_length=2000)
    render_mode: str = Field(default="oscillator", pattern="^(overlay|oscillator|probability_band)$")
    default_params: Dict[str, Any] = Field(default_factory=dict)
    python_code: str = Field(..., min_length=10, max_length=65536)
    symbol: str = Field(default="EURUSD", min_length=2, max_length=20)
    timeframe: str = Field(default="H1", min_length=2, max_length=10)
    horizon_bars: int = Field(default=5, ge=1, le=48)
    target_accuracy: float = Field(default=0.80, gt=0.5, lt=1.0)
    min_signals: int = Field(default=20, ge=5, le=200)
    is_active: bool = True


class CustomIndicatorMutationResponse(ResponseSchema):
    status: str = "success"
    indicator: CustomIndicatorItem


class CustomIndicatorDeleteResponse(ResponseSchema):
    status: str = "deleted"
    indicator_id: str


class CustomIndicatorValidateRequest(BaseSchema):
    python_code: str = Field(..., min_length=10, max_length=65536)
    render_mode: str = Field(default="oscillator", pattern="^(overlay|oscillator|probability_band)$")
    symbol: str = Field(default="EURUSD", min_length=2, max_length=20)
    timeframe: str = Field(default="H1", min_length=2, max_length=10)
    horizon_bars: int = Field(default=5, ge=1, le=48)
    target_accuracy: float = Field(default=0.80, gt=0.5, lt=1.0)
    min_signals: int = Field(default=20, ge=5, le=200)
    ohlcv_rows: Optional[List[Dict[str, Any]]] = None


class CustomIndicatorValidateResponse(ResponseSchema):
    passed_security_and_causality: bool
    validation_status: str
    honest_feasibility_stop: bool
    reason: str = ""
    total_bars: int = 0
    oos_signals: int = 0
    holdout_signals: int = 0
    oos_accuracy: float = 0.0
    holdout_accuracy: float = 0.0
    wilson_lcb_95: float = 0.0
    brier_score: float = 1.0
    ece: float = 1.0
    selective_signals: int = 0
    selective_accuracy: Optional[float] = None
    selective_wilson_lcb: Optional[float] = None
    walk_forward_accuracies: List[float] = Field(default_factory=list)


class CustomIndicatorExportMql5Response(ResponseSchema):
    indicator_id: str
    slug: str
    filename: str
    mql5_code: str
