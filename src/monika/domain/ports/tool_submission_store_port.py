# ==============================================================================
# File: domain/ports/tool_submission_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for ToolExecutor & Submission/Validation/System Mixins
(PR R3.4 Slice B).

Defines strictly typed Protocols and immutable Domain DTOs isolating
`application/analysis/tools/{executor,tool_executor}.py` and
`application/analysis/tools/mixins/{analysis_submission,analysis_validation,brief_submission,system_tools}.py`
from SQLAlchemy and ORM models.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class ToolPriceBar:
    """Detached OHLCV price bar returned to tool handlers and validators."""

    timestamp: Optional[datetime]
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    volume: Optional[float]


@dataclass(frozen=True)
class ToolOhlcvStats:
    """Aggregated OHLCV bar count and latest timestamp for freshness fallbacks."""

    bar_count: int
    latest_timestamp: Optional[datetime]


@dataclass(frozen=True)
class ToolFundamentalBrief:
    """Detached FundamentalBrief snapshot for validation and tool queries."""

    brief_id: Optional[int]
    generated_at: Optional[datetime]
    valid_until: Optional[datetime]
    structured_json: Optional[str]
    confidence: Optional[float]
    risk_sentiment: Optional[str]


@dataclass(frozen=True)
class ToolCreatedBrief:
    """Result of persisting a new FundamentalBrief, retaining opaque record handle for ChronicleWriter."""

    brief_id: Optional[int]
    record: object


@dataclass(frozen=True)
class ToolCotReport:
    """Detached COT report positioning snapshot."""

    market_code: str
    report_date: Optional[datetime]
    leveraged_long: float
    leveraged_short: float


@dataclass(frozen=True)
class ToolEconomicEvent:
    """Detached high-impact economic calendar event."""

    event_name: str
    currency: Optional[str]
    event_time: Optional[datetime]


@dataclass(frozen=True)
class ToolFvgZone:
    """Detached unfilled Fair Value Gap zone."""

    gap_low: float
    gap_high: float
    direction: Optional[str]


@dataclass(frozen=True)
class ToolOrderBlock:
    """Detached unmitigated Order Block zone."""

    price_low: float
    price_high: float
    direction: Optional[str]


@dataclass(frozen=True)
class ToolSwingPoint:
    """Detached structural swing high/low point."""

    price: float
    swing_type: str


@dataclass(frozen=True)
class ToolSrZone:
    """Detached Support/Resistance structural zone."""

    price_low: float
    price_high: float


@dataclass(frozen=True)
class ToolLiquidityZone:
    """Detached liquidity sweep/pool zone."""

    zone_low: float
    zone_high: float
    zone_type: Optional[str]


@dataclass(frozen=True)
class ToolPaperTradeRecord:
    """Detached paper trade record for trade history and open position tools."""

    trade_id: Optional[int]
    symbol: str
    direction: str
    entry_price: Optional[float]
    exit_price: Optional[float]
    stop_loss: Optional[float]
    take_profit: Optional[float]
    status: str
    exit_reason: Optional[str]
    pnl_pct: Optional[float]
    holding_hours: Optional[float]
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]
    analysis_id: Optional[int]


@dataclass(frozen=True)
class ToolLivePositionRecord:
    """Detached live broker position record for trade history and open position tools."""

    position_id: Optional[int]
    broker_ticket: Optional[int]
    symbol: str
    direction: str
    volume: Optional[float]
    entry_price: Optional[float]
    exit_price: Optional[float]
    sl: Optional[float]
    tp: Optional[float]
    status: str
    close_reason: Optional[str]
    pnl: Optional[float]
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]


@dataclass(frozen=True)
class ToolTriggerWithAnalysis:
    """Detached joined TradeTrigger + AssetAnalysis summary for active trigger queries."""

    trigger_id: Optional[int]
    trigger_type: str
    status: str
    condition_json: Optional[str]
    created_at: Optional[datetime]
    analysis_id: Optional[int]
    symbol: str
    decision: str
    confidence: Optional[float]
    invalidation_price: Optional[float]


@dataclass(frozen=True)
class ToolRiskState:
    """Detached daily RiskState summary for system health checks."""

    trading_paused: bool
    daily_pnl: float
    current_drawdown: float


@dataclass(frozen=True)
class ToolAssetAnalysisPayload:
    """Typed payload for creating or updating an AssetAnalysis persistence record."""

    symbol: str
    generated_at: datetime
    brief_id: Optional[int]
    decision: str
    confidence: Optional[float]
    entry_zone: Optional[str]
    stop_loss: Optional[float]
    take_profit: Optional[float]
    invalidation: Optional[str]
    invalidation_price: Optional[float]
    invalidation_direction: Optional[str]
    reevaluation_trigger: Optional[str]
    rationale: str
    priced_in_score: Optional[int]
    priced_in_override_justification: Optional[str]
    confluence_score: Optional[int]
    confluence_factors_json: Optional[str]
    specialist_biases_json: Optional[str]
    context_snapshot_id: Optional[str]
    ssvp_cds_score_at_analysis: Optional[float]
    decision_source: str
    source_strategy_id: Optional[str]
    has_playbook_id: bool = False
    price_at_analysis: Optional[float] = None


@dataclass(frozen=True)
class ToolSavedAnalysis:
    """Typed result of updating an existing AssetAnalysis record."""

    analysis_id: Optional[int]
    decision: str


@runtime_checkable
class ToolSubmissionStorePort(Protocol):
    """Typed persistence store port for ToolExecutor and submission/validation/system mixins."""

    def open_tx(self) -> AsyncContextManager[object]:
        """Open a managed async persistence transaction."""
        ...

    async def commit_tx(self, *, tx: object) -> None:
        """Commit the active transaction `tx`."""
        ...

    async def rollback_tx(self, *, tx: object) -> None:
        """Roll back the active transaction `tx`."""
        ...

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        """Return `SystemConfig.value` for exact `key`, or None."""
        ...

    async def get_system_config_value_safe(
        self,
        key: str,
        *,
        tx: object,
        max_retries: int = 2,
    ) -> Optional[str]:
        """Read `SystemConfig.value` using lock synchronization and transient concurrency retry."""
        ...

    async def get_first_system_config_value(
        self,
        keys: Sequence[str],
        *,
        tx: object,
    ) -> Optional[str]:
        """Return the first matching `SystemConfig.value` for any key in `keys`."""
        ...

    async def upsert_system_config(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = True,
    ) -> None:
        """Insert or update a `SystemConfig` entry."""
        ...

    async def increment_system_config_counter(self, key: str, *, tx: object) -> int:
        """Increment an integer counter stored in `SystemConfig` and commit."""
        ...

    async def cleanup_stale_tool_caches(
        self,
        *,
        now: datetime,
        max_age_seconds: int = 86400,
        tx: object,
    ) -> int:
        """Delete stale/invalid `cache_tool_%` SystemConfig rows and return deleted count."""
        ...

    async def get_latest_price_close(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]:
        """Return close price of the latest OHLCV bar at or before `as_of`."""
        ...

    async def get_latest_symbol_close(self, *, symbol: str, tx: object) -> Optional[float]:
        """Return the most recent close price for `symbol` across all timeframes."""
        ...

    async def list_recent_price_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        limit: int,
        tx: object,
    ) -> list[ToolPriceBar]:
        """Return up to `limit` most recent OHLCV bars (descending timestamp order)."""
        ...

    async def get_ohlcv_count_and_latest_timestamp(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        as_of: datetime,
        tx: object,
    ) -> ToolOhlcvStats:
        """Return bar count and max timestamp across `timeframes` up to `as_of`."""
        ...

    async def get_latest_indicator_value_json(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[str]:
        """Return `value_json` for the latest matching indicator at or before `as_of`."""
        ...

    async def list_indicator_value_jsons(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        since: datetime,
        until: datetime,
        limit: int,
        tx: object,
    ) -> list[str]:
        """Return recent indicator `value_json` strings within `[since, until]`."""
        ...

    async def get_latest_indicator_timestamp(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        """Return the latest technical indicator timestamp across `timeframes` up to `as_of`."""
        ...

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[ToolFundamentalBrief]:
        """Return the most recent FundamentalBrief snapshot."""
        ...

    async def get_latest_fundamental_brief_id(self, *, tx: object) -> Optional[int]:
        """Return only the ID of the most recent FundamentalBrief."""
        ...

    async def list_recent_fundamental_briefs(
        self,
        *,
        limit: int,
        tx: object,
    ) -> list[ToolFundamentalBrief]:
        """Return up to `limit` most recent FundamentalBrief snapshots."""
        ...

    async def create_fundamental_brief(
        self,
        *,
        generated_at: datetime,
        valid_until: datetime,
        content_markdown: str,
        structured_json: str,
        confidence: float,
        risk_sentiment: str,
        tx: object,
    ) -> ToolCreatedBrief:
        """Persist, commit, and refresh a new FundamentalBrief."""
        ...

    async def get_previous_fundamental_brief_record(
        self,
        *,
        exclude_brief_id: Optional[int],
        tx: object,
    ) -> Optional[object]:
        """Return the latest FundamentalBrief record excluding `exclude_brief_id`."""
        ...

    async def get_latest_cot_report(
        self,
        *,
        market_code: str,
        tx: object,
        as_of: Optional[datetime] = None,
    ) -> Optional[ToolCotReport]:
        """Return the latest COT report row for `market_code` (bounded by `as_of` if set)."""
        ...

    async def get_latest_vix_close(self, *, tx: object) -> Optional[float]:
        """Return the latest VIX close value."""
        ...

    async def list_high_impact_events(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
        limit: int,
        tx: object,
    ) -> list[ToolEconomicEvent]:
        """Return high-impact economic events within `[start_time, end_time]`."""
        ...

    async def count_recent_breaking_news_and_high_events(
        self,
        *,
        since: datetime,
        until: datetime,
        tx: object,
    ) -> int:
        """Count breaking/urgent news items and past high-impact economic events in `[since, until]`."""
        ...

    async def list_unfilled_fvg_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: Optional[int],
        order_by_formed_desc: bool,
        tx: object,
    ) -> list[ToolFvgZone]:
        """Return unfilled FVG zones for `symbol` and `timeframes`."""
        ...

    async def list_unmitigated_order_blocks(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: Optional[int],
        order_by_formed_desc: bool,
        tx: object,
    ) -> list[ToolOrderBlock]:
        """Return unmitigated Order Block zones for `symbol` and `timeframes`."""
        ...

    async def list_swing_points_around_entry(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        swing_type: str,
        entry_price: float,
        limit: int,
        tx: object,
    ) -> list[ToolSwingPoint]:
        """Return swing lows <= entry (desc) or swing highs >= entry (asc)."""
        ...

    async def list_recent_swing_points(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: int,
        tx: object,
    ) -> list[ToolSwingPoint]:
        """Return most recent swing points ordered by timestamp desc."""
        ...

    async def list_sr_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        tx: object,
    ) -> list[ToolSrZone]:
        """Return Support/Resistance zones for `symbol` and `timeframes`."""
        ...

    async def list_liquidity_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        tx: object,
    ) -> list[ToolLiquidityZone]:
        """Return Liquidity zones for `symbol` and `timeframes`."""
        ...

    async def list_paper_trades(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        closed_since: Optional[datetime],
        limit: Optional[int],
        order_by_opened_desc: bool = True,
        tx: object,
    ) -> list[ToolPaperTradeRecord]:
        """Return filtered paper trade records."""
        ...

    async def list_live_positions(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        opened_since: Optional[datetime],
        limit: Optional[int],
        order_by_opened_desc: bool = True,
        tx: object,
    ) -> list[ToolLivePositionRecord]:
        """Return filtered live position records."""
        ...

    async def list_trade_triggers_with_analysis(
        self,
        *,
        symbol: Optional[str],
        status: Optional[str],
        limit: int,
        tx: object,
    ) -> list[ToolTriggerWithAnalysis]:
        """Return joined TradeTrigger and AssetAnalysis records ordered by created_at desc."""
        ...

    async def get_latest_risk_state_since(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> Optional[ToolRiskState]:
        """Return the latest RiskState snapshot at or after `since`."""
        ...

    async def count_recent_error_logs(
        self,
        *,
        since: datetime,
        categories: Sequence[str],
        limit: int,
        tx: object,
    ) -> int:
        """Return the count (capped at `limit`) of recent error ActivityLog entries."""
        ...

    async def update_existing_asset_analysis(
        self,
        *,
        analysis_id: int,
        payload: ToolAssetAnalysisPayload,
        tx: object,
    ) -> Optional[ToolSavedAnalysis]:
        """Update an existing AssetAnalysis record in place and commit, or return None if absent."""
        ...

    async def create_asset_analysis_and_flush(
        self,
        *,
        payload: ToolAssetAnalysisPayload,
        tx: object,
    ) -> Optional[int]:
        """Stage a new AssetAnalysis record, flush to obtain its ID, and return the assigned ID."""
        ...

    async def cancel_superseded_pending_triggers(
        self,
        *,
        symbol: str,
        exclude_analysis_id: Optional[int],
        tx: object,
    ) -> int:
        """Cancel prior pending TradeTriggers for `symbol` other than `exclude_analysis_id`."""
        ...

    async def add_trade_trigger(
        self,
        *,
        asset_analysis_id: Optional[int],
        trigger_type: str,
        condition_json: str,
        status: str = "pending",
        tx: object,
    ) -> None:
        """Stage a new TradeTrigger row on `tx` without committing."""
        ...


__all__ = [
    "ToolAssetAnalysisPayload",
    "ToolCotReport",
    "ToolCreatedBrief",
    "ToolEconomicEvent",
    "ToolFundamentalBrief",
    "ToolFvgZone",
    "ToolLiquidityZone",
    "ToolLivePositionRecord",
    "ToolOhlcvStats",
    "ToolOrderBlock",
    "ToolPaperTradeRecord",
    "ToolPriceBar",
    "ToolRiskState",
    "ToolSavedAnalysis",
    "ToolSrZone",
    "ToolSubmissionStorePort",
    "ToolSwingPoint",
    "ToolTriggerWithAnalysis",
]
