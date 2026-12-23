# ==============================================================================
# File: domain/ports/execution_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Ports for Execution Services, Order Lifecycle & Position Sync.

Defines strictly typed Protocols and immutable Domain DTOs isolating all 19 modules in
`monika.application.execution` from SQLAlchemy, ORM models, and concrete database modules
(PR R3.2 Wave A).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class PaperTradeCounts:
    """Aggregated paper trade counts for live-trading incubation gate."""

    total: int
    closed: int
    wins: int


@dataclass(frozen=True)
class CalendarEventSummary:
    """Detached economic calendar event metadata for news blackout checks."""

    event_name: str
    event_time: datetime


@dataclass(frozen=True)
class BriefTimestampSummary:
    """Detached FundamentalBrief creation timestamp for staleness checks."""

    brief_id: int
    generated_at: Optional[datetime]


@dataclass(frozen=True)
class RelatedAnalysisSummary:
    """Detached AssetAnalysis metadata linked to a naturally closed position."""

    analysis_id: int
    confluence_score: Optional[int]
    priced_in_score: Optional[int]
    confidence: Optional[float]
    was_debate_modified: bool
    decision_source: Optional[str]


@dataclass
class AnalysisGateProxy:
    """Lightweight domain proxy passed to RiskGate when preplanned order has no persisted analysis."""

    id: Optional[int]
    symbol: str
    decision: str
    stop_loss: float
    take_profit: Optional[float]
    confidence: float = 0.0
    confluence_score: int = 0
    priced_in_score: int = 5
    source_strategy_id: Optional[str] = None
    decision_source: Optional[str] = None
    _trailing_override_json: Optional[str] = None


@runtime_checkable
class PositionRecordView(Protocol):
    """Typed structural view over a mutable open/closed Position record."""

    id: Optional[int]
    order_id: Optional[object]
    analysis_id: Optional[int]
    mt5_ticket: Optional[int]
    symbol: str
    direction: str
    volume: Optional[float]
    entry_price: Optional[float]
    sl: Optional[float]
    tp: Optional[float]
    pnl: Optional[float]
    exit_price: Optional[float]
    exit_reason: Optional[str]
    accounting_status: Optional[str]
    status: str
    is_paper: bool
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]


@runtime_checkable
class PaperTradeRecordView(Protocol):
    """Typed structural view over a mutable PaperTradeRecord row."""

    id: Optional[int]
    analysis_id: Optional[int]
    symbol: str
    direction: str
    entry_price: Optional[float]
    stop_loss: Optional[float]
    initial_stop_loss: Optional[float]
    initial_risk_pct: Optional[float]
    risk_pct: Optional[float]
    pnl_pct: Optional[float]
    status: str
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]
    exit_price: Optional[float]
    accounting_status: Optional[str]
    exit_reason: Optional[str]
    holding_hours: Optional[float]


@runtime_checkable
class OrderRecordView(Protocol):
    """Typed structural view over an in-flight Order record."""

    id: Optional[object]
    client_order_id: Optional[str]
    analysis_id: Optional[int]
    symbol: str
    direction: str
    requested_volume: Optional[float]
    requested_price: Optional[float]
    replay_policy: Optional[str]
    status: object
    mt5_ticket: Optional[int]


@runtime_checkable
class ExecutionOrderStorePort(Protocol):
    """Typed persistence port for order admission, preflight checks, submission, and audit trails."""

    def open_transaction(self) -> AsyncContextManager[object]:
        """Open a scoped asynchronous persistence transaction."""
        ...

    def acquire_advisory_lock(self, key: str, *, tx: Optional[object] = None) -> AsyncContextManager[bool]:
        """Acquire a named transactional advisory lock within `tx`."""
        ...

    def add_record(self, record: object, *, tx: Optional[object] = None) -> None:
        """Stage a domain/ORM record onto `tx` without flushing."""
        ...

    async def flush_tx(self, *, tx: Optional[object] = None) -> None:
        """Flush pending writes within `tx`."""
        ...

    async def commit_tx(self, *, tx: Optional[object] = None, label: Optional[str] = None) -> None:
        """Commit `tx` (using guarded commit semantics when `label` is provided)."""
        ...

    async def rollback_tx(self, *, tx: Optional[object] = None) -> None:
        """Rollback `tx` cleanly."""
        ...

    async def find_open_symbol_conflict(
        self,
        *,
        symbol: str,
        req_slot: Optional[str],
        direction: Optional[str],
        is_paper: bool,
        allow_hedging: bool,
        tx: Optional[object] = None,
    ) -> Optional[object]:
        """Check open exposure for symbol/slot/netting conflicts and return conflicting row/id or None."""
        ...

    async def count_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> int:
        """Count open positions isolated by paper/live mode and optional symbol."""
        ...

    async def get_latest_m15_close(
        self,
        symbol: str,
        *,
        as_of: datetime,
        tx: Optional[object] = None,
    ) -> Optional[tuple[float, datetime]]:
        """Return `(close, timestamp)` for the latest M15 bar at or before `as_of`."""
        ...

    async def get_analysis_by_id(
        self, analysis_id: int, *, require_model: bool = False, tx: Optional[object] = None
    ) -> Optional[object]:
        """Fetch an AssetAnalysis record by primary key."""
        ...

    async def get_brief_summary(self, brief_id: int, *, tx: Optional[object] = None) -> Optional[BriefTimestampSummary]:
        """Fetch a FundamentalBrief creation timestamp by primary key."""
        ...

    async def get_order_by_id(self, order_id: object, *, tx: Optional[object] = None) -> Optional[OrderRecordView]:
        """Fetch an Order record by primary key for lifecycle recovery."""
        ...

    async def get_paper_trade_counts(
        self,
        *,
        strategy_ids: Optional[Sequence[str]] = None,
        tx: Optional[object] = None,
        track: Optional[str] = None,
    ) -> PaperTradeCounts:
        """Return verified `(total, closed, wins)` paper counts, optionally scoped to a quant/ai track."""
        ...

    async def has_position_for_analysis(
        self, analysis_id: int, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> bool:
        """Return True if a Position already exists for `analysis_id` under optional `is_paper` mode."""
        ...

    async def find_high_impact_events(
        self,
        currencies: Sequence[str],
        *,
        start_time: datetime,
        end_time: datetime,
        strict_after: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[CalendarEventSummary]:
        """List high-impact economic calendar events matching currencies within the time window."""
        ...

    async def get_latest_vix_close(self, *, tx: Optional[object] = None) -> Optional[float]:
        """Return the most recent persisted VIX close value."""
        ...

    async def list_open_strategy_symbols(
        self,
        strategy_id: str,
        *,
        is_paper: bool,
        tx: Optional[object] = None,
    ) -> list[str]:
        """Return symbols with open trades/positions belonging to `strategy_id`."""
        ...

    async def get_config_value(self, key: str, *, tx: Optional[object] = None) -> Optional[str]:
        """Read a SystemConfig value by key."""
        ...

    async def upsert_config_value(self, key: str, value: str, *, tx: Optional[object] = None) -> None:
        """Insert or update a SystemConfig key-value entry without committing."""
        ...

    async def count_active_exposure(
        self,
        *,
        is_paper: bool,
        use_paper_records: bool = False,
        exclude_order_id: Optional[object] = None,
        tx: Optional[object] = None,
    ) -> tuple[int, int]:
        """Return `(open_positions_or_paper_count, pending_orders_count)` under active mode."""
        ...

    async def mark_position_orphan_by_ticket(
        self, broker_ticket: int, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> bool:
        """Mark a persisted Position matching `broker_ticket` as `orphan_pending_close`."""
        ...

    async def create_position_record(
        self, fields: Mapping[str, object], *, tx: Optional[object] = None
    ) -> Optional[int]:
        """Create and flush a Position record, returning its generated primary key."""
        ...

    async def get_latest_h1_atr(self, symbol: str, *, tx: Optional[object] = None) -> Optional[float]:
        """Read the latest persisted H1 ATR_14 indicator value for `symbol`."""
        ...

    async def create_trade_plan_with_legs(
        self,
        plan_fields: Mapping[str, object],
        legs_fields: Sequence[Mapping[str, object]],
        *,
        tx: Optional[object] = None,
    ) -> Optional[int]:
        """Create a TradePlan and its TradePlanLeg rows and commit, returning plan id."""
        ...

    async def save_executed_position(
        self,
        *,
        analysis: object,
        sizing: object,
        broker_result: Mapping[str, object],
        dry_run: bool,
        pair_group_id: Optional[str] = None,
        auto_commit: bool = True,
        order_id: Optional[str] = None,
        trailing_override_json: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> Optional[int]:
        """Persist an executed Position record via the trade audit logger."""
        ...

    async def log_execution_result(
        self,
        *,
        summary_text: str,
        analysis_id: Optional[int],
        tx: Optional[object] = None,
    ) -> None:
        """Record an execution summary entry into ActivityLog."""
        ...

    async def emit_order_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: object,
        actor: str,
        tx: Optional[object] = None,
    ) -> None:
        """Append an immutable order lifecycle event to the trading event store."""
        ...

    async def record_slave_order_log(
        self,
        *,
        symbol: str,
        params_json: str,
        approved_by: str,
        result_json: str,
    ) -> None:
        """Persist a slave trade-copier OrderLog row if persistence is initialized."""
        ...

    async def get_recent_executed_analysis_ids(self, *, limit: int = 500, tx: Optional[object] = None) -> list[int]:
        """Collect recently executed analysis IDs across positions, signals, and orders."""
        ...


@runtime_checkable
class ExecutionSyncStorePort(Protocol):
    """Typed persistence port for emergency liquidation, breakeven, and position reconciliation."""

    async def get_position_by_ticket(
        self, broker_ticket: int, *, tx: Optional[object] = None
    ) -> Optional[PositionRecordView]:
        """Fetch a Position record by broker ticket."""
        ...

    async def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        broker_ticket_or_id: Optional[int] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> list[PositionRecordView]:
        """List open Position records matching optional symbol/ticket/mode filters."""
        ...

    async def update_position_volume_by_ticket(
        self,
        broker_ticket: int,
        *,
        volume: float,
        status: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> None:
        """Update Position volume (and optional status) for `broker_ticket`."""
        ...

    async def get_open_paper_trade_by_analysis(
        self, analysis_id: int, *, tx: Optional[object] = None
    ) -> Optional[PaperTradeRecordView]:
        """Fetch an open PaperTradeRecord linked to `analysis_id`."""
        ...

    async def list_open_paper_trades(self, *, tx: Optional[object] = None) -> list[PaperTradeRecordView]:
        """List all currently open PaperTradeRecord rows."""
        ...

    async def get_latest_price_close(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        """Return latest OHLCV close price for `symbol`."""
        ...

    def add_order_log(
        self,
        *,
        action: str,
        symbol: str,
        params_json: str,
        requested_by: str,
        approved_by: str,
        result_json: str,
        tx: Optional[object] = None,
    ) -> None:
        """Stage an OrderLog audit row onto `tx`."""
        ...

    def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> None:
        """Stage an ActivityLog audit row onto `tx`."""
        ...

    async def clear_pause_and_kill_configs(self, keys: Sequence[str], *, tx: Optional[object] = None) -> None:
        """Set existing pause/kill SystemConfig keys to `'false'`."""
        ...

    async def update_circuit_breaker_component(
        self,
        *,
        component: str,
        is_active: bool,
        reason: str = "",
        cooldown_seconds: int = 300,
        now_utc: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        """Update durable `circuit_breaker_paused` JSON ledger for a single component."""
        ...

    async def find_latest_related_analysis(
        self,
        symbol: str,
        *,
        opened_at: datetime,
        tx: Optional[object] = None,
    ) -> Optional[RelatedAnalysisSummary]:
        """Find the latest buy/sell AssetAnalysis generated at or before `opened_at`."""
        ...

    def add_trade_outcome(self, fields: Mapping[str, object], *, tx: Optional[object] = None) -> None:
        """Stage a TradeOutcome record onto `tx`."""
        ...

    async def count_today_sl_hits(self, *, today_start: datetime, tx: Optional[object] = None) -> int:
        """Return combined count of paper and live SL-hit exits since `today_start`."""
        ...

    async def list_inflight_orders(self, *, tx: Optional[object] = None) -> list[OrderRecordView]:
        """List all Order rows stuck in INTENT_COMMITTED or SUBMITTED status."""
        ...

    async def ensure_reconciled_position(
        self,
        fields: Mapping[str, object],
        *,
        broker_ticket: object,
        tx: Optional[object] = None,
    ) -> bool:
        """Create and flush a reconciled Position if none exists for `broker_ticket`; returns True if created."""
        ...

    async def cancel_pending_orders_on_kill(
        self,
        *,
        reason: str,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> int:
        """Cancel active pending Order rows in persistence during Cancel-Before-Flatten."""
        ...


__all__ = [
    "AnalysisGateProxy",
    "BriefTimestampSummary",
    "CalendarEventSummary",
    "ExecutionOrderStorePort",
    "ExecutionSyncStorePort",
    "OrderRecordView",
    "PaperTradeCounts",
    "PaperTradeRecordView",
    "PositionRecordView",
    "RelatedAnalysisSummary",
]
