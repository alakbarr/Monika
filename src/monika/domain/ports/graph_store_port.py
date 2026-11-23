# ==============================================================================
# File: domain/ports/graph_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for LangGraph Trading & Reactive Workflows
(PR R3.5 Slice D2).

Defines strictly typed Protocols and immutable Domain DTOs isolating
`application/graph/**` from persistence engines, ORM models, EventStore, and CostTracker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class GraphPositionSnapshot:
    """Detached open broker position snapshot consumed by graph nodes."""

    symbol: str
    direction: str
    broker_ticket: Optional[int]
    entry_price: Optional[float]
    stop_loss: Optional[float]
    volume: float


@dataclass(frozen=True)
class GraphRiskStateSnapshot:
    """Detached daily risk state snapshot consumed by debate risk evaluators."""

    daily_pnl: float
    current_drawdown: float


@runtime_checkable
class GraphStorePort(Protocol):
    """Canonical persistence port backing `application/graph/**` workflows and nodes."""

    def open_tx(self) -> AsyncContextManager[object]:
        """Open a transactional database context."""
        ...

    async def commit_tx(self, *, tx: object) -> None:
        """Commit pending changes on the active transaction."""
        ...

    async def rollback_tx(self, *, tx: object) -> None:
        """Roll back pending changes on the active transaction."""
        ...

    async def flush_tx(self, *, tx: object) -> None:
        """Flush pending changes on the active transaction without committing."""
        ...

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        """Return stored string value for exact SystemConfig `key`, if present."""
        ...

    async def get_latest_system_config_value_by_prefix(
        self,
        key_prefix: str,
        *,
        tx: object,
    ) -> Optional[str]:
        """Return most recently updated SystemConfig value matching `key_prefix`."""
        ...

    async def upsert_system_config(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = True,
    ) -> None:
        """Insert or update a SystemConfig key/value pair."""
        ...

    async def get_latest_calendar_fetch_time(
        self,
        *,
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        """Return latest economic calendar `fetched_at` timestamp <= `as_of`."""
        ...

    async def has_calendar_coverage(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        tx: object,
    ) -> bool:
        """Return True if at least one calendar event exists within [window_start, window_end]."""
        ...

    async def count_swing_points(
        self,
        *,
        symbol: str,
        timeframe: str,
        tx: object,
    ) -> int:
        """Count stored SwingPoint records for `symbol` and `timeframe`."""
        ...

    async def list_structural_sl_levels(
        self,
        *,
        symbol: str,
        direction: str,
        as_of: datetime,
        limit: int = 5,
        tx: object,
    ) -> list[float]:
        """Return recent structural SwingPoint and OrderBlock invalidation price levels."""
        ...

    async def get_latest_price_close(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]:
        """Return latest OHLCV close price for `symbol`/`timeframe` at or before `as_of`."""
        ...

    async def list_recent_hlc_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 15,
        tx: object,
    ) -> list[tuple[float, float, float]]:
        """Return recent `(high, low, close)` tuples ordered newest-first."""
        ...

    async def get_latest_vix_close(
        self,
        *,
        as_of: Optional[datetime] = None,
        tx: object,
    ) -> Optional[float]:
        """Return latest VIX closing level, optionally bounded by `as_of`."""
        ...

    async def list_recent_dxy_closes(
        self,
        *,
        as_of: datetime,
        limit: int = 5,
        tx: object,
    ) -> list[float]:
        """Return recent DXY closing levels <= `as_of`, ordered newest-first."""
        ...

    async def list_active_user_market_intel(
        self,
        *,
        now: datetime,
        max_age_cutoff: datetime,
        tx: object,
    ) -> list[dict[str, object]]:
        """Return serialized active user market intelligence directives."""
        ...

    async def get_latest_fundamental_brief(
        self,
        *,
        as_of: Optional[datetime] = None,
        offset: int = 0,
        tx: object,
    ) -> Optional[object]:
        """Return latest FundamentalBrief record (optionally bounded by `as_of` and `offset`)."""
        ...

    async def get_fundamental_brief_by_id(
        self,
        brief_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        """Return FundamentalBrief record matching `brief_id`, if present."""
        ...

    async def get_asset_analysis(
        self,
        analysis_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        """Load an AssetAnalysis record by primary key."""
        ...

    async def find_asset_analysis_by_id(
        self,
        analysis_id: object,
        *,
        tx: object,
    ) -> Optional[object]:
        """Query an AssetAnalysis record by ID using a select statement."""
        ...

    async def create_asset_analysis(
        self,
        *,
        symbol: str,
        brief_id: Optional[int],
        decision: str,
        confidence: float,
        risk_multiplier: float,
        entry_price: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        decision_source: str,
        source_strategy_id: str,
        arbitration_reason: str,
        market_regime_at_analysis: str,
        tx: object,
    ) -> object:
        """Create, add, and flush a new AssetAnalysis record and return it."""
        ...

    async def count_open_positions(self, *, tx: object) -> int:
        """Count currently open broker positions."""
        ...

    async def list_open_positions(self, *, tx: object) -> list[GraphPositionSnapshot]:
        """Return snapshots of all currently open broker positions."""
        ...

    async def list_recent_closed_paper_exit_reasons(
        self,
        *,
        symbol: str,
        limit: int = 5,
        tx: object,
    ) -> list[str]:
        """Return recent closed paper trade exit reasons ('sl_hit'/'tp_hit') newest-first."""
        ...

    async def get_latest_risk_state_since(
        self,
        *,
        since: datetime,
        tx: object,
    ) -> Optional[GraphRiskStateSnapshot]:
        """Return latest RiskState snapshot with date >= `since`."""
        ...

    async def record_activity_log(
        self,
        *,
        timestamp: datetime,
        category: str,
        actor: str,
        description: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        """Append an ActivityLog entry."""
        ...

    async def add_debate_transcript(
        self,
        *,
        cycle_id: str,
        symbol: str,
        timeframe: str,
        bull_perspective: object,
        bear_perspective: object,
        judge_adjudication: object,
        final_decision: str,
        confidence: float,
        confluence_score: float,
        risk_multiplier: float,
        meta: Mapping[str, object],
        tx: object,
        flush: bool = False,
    ) -> Optional[int]:
        """Persist a DebateTranscript record and optionally flush to return its ID."""
        ...

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        """Emit an event via the append-only trading event store on the active transaction."""
        ...

    async def log_cycle_cost(
        self,
        *,
        stage1_in: int,
        stage1_out: int,
        stage2_in: int,
        stage2_out: int,
        settings: Mapping[str, object],
        cycle_id: Optional[str],
        tx: object,
    ) -> float:
        """Record cycle token usage cost and return computed USD cost."""
        ...


__all__ = [
    "GraphPositionSnapshot",
    "GraphRiskStateSnapshot",
    "GraphStorePort",
]
