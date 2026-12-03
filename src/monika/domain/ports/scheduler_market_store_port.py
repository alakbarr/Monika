# ==============================================================================
# File: domain/ports/scheduler_market_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Market Data, Calendar, Post-Release, News Watcher,
and Scraper Runner Schedulers (PR R3.3 Wave B3 — Cluster S1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class CalendarEventSnapshot:
    """Typed economic calendar event row returned to schedulers."""

    id: int
    event_name: str
    event_time: Optional[datetime]
    currency: Optional[str]
    impact: Optional[str]
    actual: Optional[str]
    forecast: Optional[str]
    previous: Optional[str]


@dataclass(frozen=True)
class NewsOpenPositionSnapshot:
    """Typed open position record used for breaking-news breakeven stop protection."""

    ticket: Optional[int]
    symbol: str
    direction: str
    entry_price: float
    sl: Optional[float]
    tp: Optional[float]
    trailing_override_json: Optional[str] = None
    source_strategy_id: Optional[str] = None
    decision_source: Optional[str] = None
    current_price: Optional[float] = None


@runtime_checkable
class SchedulerMarketStorePort(Protocol):
    """Typed persistence port backing market sync, calendar polling, post-release, news, and scrapers."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        """Open a managed async transaction context."""
        ...

    def open_deferred_tx(self) -> AsyncContextManager[object]:
        """Open an unlocked deferred async session for HTTP-interleaved macro fetchers."""
        ...

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        """Commit `tx` through managed write helpers."""
        ...

    async def safe_expunge_tx(self, tx: object) -> None:
        """Expunge identity-map objects from `tx` to control memory."""
        ...

    async def batch_save_calendar(self, tx: object, events: Sequence[object]) -> int: ...

    async def batch_save_news(self, tx: object, items: Sequence[object]) -> int: ...

    async def batch_save_fedwatch(self, tx: object, meetings: Sequence[object]) -> int: ...

    async def batch_save_tweets(self, tx: object, tweets: Sequence[object]) -> int: ...

    async def list_pending_high_impact_calendar(
        self,
        *,
        min_time: datetime,
        max_time: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]: ...

    async def list_high_impact_calendar_at(
        self,
        *,
        event_time: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]: ...

    async def list_released_high_impact_calendar(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]: ...

    async def update_calendar_actuals(
        self,
        *,
        updates: Sequence[tuple[int, str, Optional[str], Optional[str]]],
        tx: object,
    ) -> list[dict[str, object]]: ...

    async def get_latest_calendar_fetched_at(self, *, tx: object) -> Optional[datetime]: ...

    async def get_latest_fedwatch_fetched_at(self, *, tx: object) -> Optional[datetime]: ...

    async def count_upcoming_high_impact_calendar(
        self,
        *,
        min_time: datetime,
        min_fetched_at: Optional[datetime] = None,
        tx: object,
    ) -> int: ...

    async def get_next_high_impact_calendar_time(
        self,
        *,
        now: datetime,
        lookback_seconds: float = 0.0,
        include_released: bool = False,
        tx: object,
    ) -> Optional[datetime]: ...

    async def has_high_impact_calendar_near(
        self,
        *,
        center_time: datetime,
        window_hours: float = 2.0,
        tx: object,
    ) -> bool: ...

    async def record_pseudo_news_item(
        self,
        *,
        title: str,
        summary: str,
        url: str,
        published_at: datetime,
        currency_tags: Optional[str],
        impact: str,
        tx: object,
    ) -> None: ...

    async def fetch_recent_closes_for_regime(
        self,
        *,
        symbols: Sequence[str],
        timeframe: str,
        limit: int,
        tx: object,
    ) -> list[tuple[str, datetime, float]]: ...

    async def count_ohlcv_bars(self, *, symbol: str, timeframe: str, tx: object) -> int: ...

    async def count_vix_rows(self, *, tx: object) -> int: ...

    async def count_dxy_rows(self, *, tx: object) -> int: ...

    async def fetch_new_news_since(self, *, since: datetime, tx: object) -> list[object]: ...

    async def fetch_news_by_ids_or_urls(
        self,
        *,
        item_ids: Sequence[int],
        urls: Sequence[str],
        tx: object,
    ) -> list[object]: ...

    async def is_ai_budget_paused(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
    ) -> bool: ...

    async def evaluate_ai_budget(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
    ) -> dict[str, object]: ...

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None: ...

    async def count_open_positions(self, *, tx: object) -> int: ...

    async def list_open_position_symbols(
        self,
        *,
        symbols: Optional[Sequence[str]] = None,
        tx: object,
    ) -> list[str]: ...

    async def list_open_positions_for_symbols(
        self,
        *,
        symbols: Sequence[str],
        tx: object,
    ) -> list[NewsOpenPositionSnapshot]: ...

    async def count_trade_outcomes_between(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
        tx: object,
    ) -> int: ...

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
        commit: bool = True,
    ) -> None: ...

    async def filter_existing_news_urls(
        self,
        urls: Sequence[str],
        *,
        tx: Optional[object] = None,
    ) -> set[str]: ...


__all__ = [
    "CalendarEventSnapshot",
    "NewsOpenPositionSnapshot",
    "SchedulerMarketStorePort",
]
