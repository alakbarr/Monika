# ==============================================================================
# File: domain/ports/scheduler_trade_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for OrderReconciler, PositionGuardian, and
TrailingStopManager (PR R3.3 Wave B3 — Cluster S2b).
"""

from __future__ import annotations

from datetime import datetime
from typing import AsyncContextManager, Collection, Mapping, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class TrackedPositionView(Protocol):
    """Minimal read-only domain projection of an open position record."""

    @property
    def symbol(self) -> str: ...

    @property
    def pair_group_id(self) -> Optional[str]: ...


@runtime_checkable
class SchedulerTradeStorePort(Protocol):
    """Typed store port backing order reconciliation, position protection, and trailing stop management."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a managed async transaction context."""
        ...

    def advisory_lock_on_tx(self, tx: object, key: str) -> AsyncContextManager[bool]:
        """Acquire a transactional advisory lock bound to an already-open transaction `tx`."""
        ...

    async def list_inflight_live_orders(self, *, tx: object) -> list[object]: ...

    async def find_position_by_order_or_tickets(
        self,
        *,
        order_id: object,
        tickets: Sequence[int],
        tx: object,
    ) -> Optional[object]: ...

    async def find_position_by_ticket(self, *, broker_ticket: int, tx: object) -> Optional[object]: ...

    async def create_position_record(
        self,
        *,
        order_id: Optional[object],
        analysis_id: Optional[int],
        broker_ticket: Optional[int],
        symbol: str,
        direction: str,
        volume: float,
        entry_price: float,
        sl: Optional[float],
        tp: Optional[float],
        opened_at: datetime,
        status: str,
        is_paper: bool,
        closed_at: Optional[datetime] = None,
        pnl: Optional[float] = None,
        source_strategy_id: Optional[str] = None,
        decision_source: Optional[str] = None,
        tx: object,
        flush: bool = False,
    ) -> object: ...

    async def get_latest_trade_plan_with_legs(
        self,
        *,
        analysis_id: Optional[int] = None,
        symbol: Optional[str] = None,
        statuses: Optional[Sequence[str]] = None,
        tx: object,
    ) -> Optional[object]: ...

    async def has_trade_outcome_for_position(self, *, position_id: int, tx: object) -> bool: ...

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[object]: ...

    async def add_trade_outcome(
        self,
        *,
        analysis_id: Optional[int],
        position_id: Optional[int],
        symbol: str,
        direction: str,
        entry_price: float,
        exit_price: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        pnl_usd: Optional[float],
        opened_at: Optional[datetime],
        closed_at: Optional[datetime],
        holding_hours: Optional[float],
        was_profitable: Optional[bool],
        exit_reason: str,
        source_strategy_id: Optional[str] = None,
        confluence_score: Optional[int] = None,
        priced_in_score: Optional[int] = None,
        analysis_confidence: Optional[float] = None,
        was_debate_modified: bool = False,
        decision_source: Optional[str] = None,
        tx: object,
    ) -> None: ...

    async def list_positions_by_status(
        self,
        *,
        statuses: Sequence[str],
        is_paper: Optional[bool] = None,
        symbols: Optional[Collection[str]] = None,
        pair_group_id: Optional[str] = None,
        tx: object,
    ) -> list[TrackedPositionView]: ...

    async def list_kill_switch_values(self, *, tx: object) -> list[str]: ...

    async def list_upcoming_calendar_events(
        self,
        *,
        impacts: Sequence[str],
        window_start: datetime,
        window_end: datetime,
        currencies: Optional[Sequence[str]] = None,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]: ...

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
        commit: bool = False,
    ) -> None: ...

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None: ...

    async def get_latest_atr_indicator(
        self,
        *,
        symbols: Collection[str],
        timeframes: Sequence[str],
        tx: object,
    ) -> Optional[float]: ...

    async def get_latest_close_price(
        self,
        *,
        symbols: Collection[str],
        timeframes: Sequence[str],
        tx: object,
    ) -> Optional[float]: ...

    async def list_recent_ohlcv_bars(
        self,
        *,
        symbols: Collection[str],
        timeframe: str,
        before_or_at: datetime,
        inclusive: bool = True,
        limit: int = 20,
        tx: object,
    ) -> list[object]: ...

    async def get_open_paper_trade_by_analysis(self, *, analysis_id: int, tx: object) -> Optional[object]: ...

    async def update_position_trailing_override(
        self,
        *,
        position_id: int,
        trailing_override_json: str,
        tx: object,
    ) -> bool: ...

    async def get_initial_stop_for_analysis(self, *, analysis_id: int, tx: object) -> Optional[float]: ...

    async def get_timesfm_volatility_forecast(
        self,
        *,
        symbol: str,
        settings: Mapping[str, object],
        tx: object,
        timeframe: str = "H1",
        max_age_hours: float = 8.0,
    ) -> Optional[dict[str, object]]: ...


__all__ = ["SchedulerTradeStorePort", "TrackedPositionView"]
