# ==============================================================================
# File: infrastructure/database/repositories/scheduler_market_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for SchedulerMarketStorePort (PR R3.3 Wave B3 — Cluster S1).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

from sqlalchemy import func, select

from monika.domain.ports.scheduler_market_store_port import (
    CalendarEventSnapshot,
    NewsOpenPositionSnapshot,
    SchedulerMarketStorePort,
)
from monika.infrastructure.data_ingestion.scrapers.models import (
    CalendarEvent,
    FedMeeting,
    ScrapedNews,
    ScrapedTweet,
)
from monika.infrastructure.database import adapters as db_adapters
from monika.infrastructure.database import cost_tracker as cost_tracker_mod
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    ActivityLog,
    DXYData,
    EconomicCalendar,
    FedWatchProbability,
    NewsItem,
    Position,
    PriceOHLCV,
    SystemConfig,
    TradeOutcome,
    VIXData,
)
from monika.infrastructure.database.safe_ops import _safe_expunge_all, safe_commit


def _to_cal_snapshot(row: Any) -> CalendarEventSnapshot:
    return CalendarEventSnapshot(
        id=int(row.id),
        event_name=str(row.event_name or ""),
        event_time=row.event_time,
        currency=str(row.currency) if row.currency is not None else None,
        impact=str(row.impact) if row.impact is not None else None,
        actual=str(row.actual) if row.actual is not None else None,
        forecast=str(row.forecast) if row.forecast is not None else None,
        previous=str(row.previous) if row.previous is not None else None,
    )


class SqlAlchemySchedulerMarketRepository(SchedulerMarketStorePort):
    """Concrete SQLAlchemy store for market sync, calendar, post-release, news, and scrapers."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            if read_only:
                async with db_mod.get_session(read_only=True) as session:
                    try:
                        yield session
                    finally:
                        await _safe_expunge_all(session)
            else:
                async with db_mod.get_write_session() as session:
                    try:
                        yield session
                    finally:
                        await _safe_expunge_all(session)

        return _scope()

    def open_deferred_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session(read_only=False) as session:
                try:
                    yield session
                finally:
                    await _safe_expunge_all(session)

        return _scope()

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        session: Any = tx
        await safe_commit(session, label=label)

    async def safe_expunge_tx(self, tx: object) -> None:
        session: Any = tx
        await _safe_expunge_all(session)

    async def batch_save_calendar(self, tx: object, events: Sequence[object]) -> int:
        session: Any = tx
        typed_events = [item for item in events if isinstance(item, CalendarEvent)]
        return int(await db_adapters.batch_save_calendar(session, typed_events, record_fetch_heartbeat=True))

    async def batch_save_news(self, tx: object, items: Sequence[object]) -> int:
        session: Any = tx
        typed_items = [item for item in items if isinstance(item, ScrapedNews)]
        return int(await db_adapters.batch_save_news(session, typed_items))

    async def batch_save_fedwatch(self, tx: object, meetings: Sequence[object]) -> int:
        session: Any = tx
        typed_meetings = [item for item in meetings if isinstance(item, FedMeeting)]
        return int(await db_adapters.batch_save_fedwatch(session, typed_meetings))

    async def batch_save_tweets(self, tx: object, tweets: Sequence[object]) -> int:
        session: Any = tx
        typed_tweets = [item for item in tweets if isinstance(item, ScrapedTweet)]
        return int(await db_adapters.batch_save_tweets(session, typed_tweets))

    async def list_pending_high_impact_calendar(
        self,
        *,
        min_time: datetime,
        max_time: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(EconomicCalendar)
                    .where(func.lower(EconomicCalendar.impact) == "high")
                    .where(EconomicCalendar.event_time <= max_time)
                    .where(EconomicCalendar.event_time >= min_time)
                    .where(EconomicCalendar.actual.is_(None))
                )
            )
            .scalars()
            .all()
        )
        return [_to_cal_snapshot(r) for r in rows]

    async def list_high_impact_calendar_at(
        self,
        *,
        event_time: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(EconomicCalendar)
                    .where(EconomicCalendar.event_time == event_time)
                    .where(func.lower(EconomicCalendar.impact) == "high")
                )
            )
            .scalars()
            .all()
        )
        return [_to_cal_snapshot(r) for r in rows]

    async def list_released_high_impact_calendar(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        tx: object,
    ) -> list[CalendarEventSnapshot]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(EconomicCalendar)
                    .where(EconomicCalendar.impact.in_(["high", "High", "HIGH"]))
                    .where(EconomicCalendar.actual.isnot(None))
                    .where(EconomicCalendar.event_time >= window_start)
                    .where(EconomicCalendar.event_time <= window_end)
                )
            )
            .scalars()
            .all()
        )
        return [_to_cal_snapshot(r) for r in rows]

    async def update_calendar_actuals(
        self,
        *,
        updates: Sequence[tuple[int, str, Optional[str], Optional[str]]],
        tx: object,
    ) -> list[dict[str, object]]:
        session: Any = tx
        captured: list[dict[str, object]] = []
        now_utc = datetime.now(timezone.utc)
        for event_id, act, fc, prev in updates:
            ev = (
                await session.execute(select(EconomicCalendar).where(EconomicCalendar.id == event_id))
            ).scalar_one_or_none()
            if ev is not None:
                ev.actual = act
                ev.forecast = fc
                ev.previous = prev
                ev.fetched_at = now_utc
                captured.append(
                    {
                        "event_name": ev.event_name,
                        "actual": act,
                        "forecast": fc,
                        "previous": prev,
                        "currency": ev.currency,
                        "impact": ev.impact,
                    }
                )
        if captured:
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
            ).scalar_one_or_none()
            if cfg is not None:
                cfg.value = now_utc.isoformat()
            else:
                session.add(SystemConfig(key="last_calendar_fetch_at", value=now_utc.isoformat()))
        await session.commit()
        return captured

    async def get_latest_calendar_fetched_at(self, *, tx: object) -> Optional[datetime]:
        session: Any = tx
        max_fetched: Optional[datetime] = (
            await session.execute(select(func.max(EconomicCalendar.fetched_at)))
        ).scalar()
        cfg_row = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
        ).scalar_one_or_none()
        cfg_dt: Optional[datetime] = None
        if cfg_row is not None and cfg_row.value:
            try:
                parsed = datetime.fromisoformat(cfg_row.value)
                cfg_dt = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                cfg_dt = None
        if max_fetched is not None and max_fetched.tzinfo is None:
            max_fetched = max_fetched.replace(tzinfo=timezone.utc)
        if max_fetched is None:
            return cfg_dt
        if cfg_dt is None:
            return max_fetched
        return max(max_fetched, cfg_dt)

    async def get_latest_fedwatch_fetched_at(self, *, tx: object) -> Optional[datetime]:
        session: Any = tx
        res = await session.execute(select(func.max(FedWatchProbability.fetched_at)))
        return res.scalar()

    async def count_upcoming_high_impact_calendar(
        self,
        *,
        min_time: datetime,
        min_fetched_at: Optional[datetime] = None,
        tx: object,
    ) -> int:
        session: Any = tx
        stmt = (
            select(func.count(EconomicCalendar.id))
            .where(func.lower(EconomicCalendar.impact) == "high")
            .where(EconomicCalendar.event_time >= min_time)
        )
        if min_fetched_at is not None:
            stmt = stmt.where(EconomicCalendar.fetched_at >= min_fetched_at)
        res = await session.execute(stmt)
        return int(res.scalar() or 0)

    async def get_next_high_impact_calendar_time(
        self,
        *,
        now: datetime,
        lookback_seconds: float = 0.0,
        include_released: bool = False,
        tx: object,
    ) -> Optional[datetime]:
        session: Any = tx
        cutoff = now - timedelta(seconds=max(0.0, float(lookback_seconds)))
        stmt = (
            select(func.min(EconomicCalendar.event_time))
            .where(func.lower(EconomicCalendar.impact) == "high")
            .where(EconomicCalendar.event_time >= cutoff)
        )
        if not include_released:
            stmt = stmt.where(EconomicCalendar.actual.is_(None))
        res = await session.execute(stmt)
        val = res.scalar()
        if val is not None and val.tzinfo is None:
            val = val.replace(tzinfo=timezone.utc)
        return val

    async def has_high_impact_calendar_near(
        self,
        *,
        center_time: datetime,
        window_hours: float = 2.0,
        tx: object,
    ) -> bool:
        session: Any = tx
        row = (
            await session.execute(
                select(EconomicCalendar)
                .where(func.lower(EconomicCalendar.impact) == "high")
                .where(EconomicCalendar.event_time >= center_time - timedelta(hours=window_hours))
                .where(EconomicCalendar.event_time <= center_time + timedelta(hours=window_hours))
                .limit(1)
            )
        ).scalar_one_or_none()
        return row is not None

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
    ) -> None:
        session: Any = tx
        session.add(
            NewsItem(
                source="calendar_poller",
                title=title,
                summary=summary,
                url=url,
                published_at=published_at,
                currency_tags=currency_tags,
                fetched_at=published_at,
                impact=impact,
                sentiment=None,
            )
        )
        await session.commit()

    async def fetch_recent_closes_for_regime(
        self,
        *,
        symbols: Sequence[str],
        timeframe: str,
        limit: int,
        tx: object,
    ) -> list[tuple[str, datetime, float]]:
        session: Any = tx
        ts_expr = func.coalesce(PriceOHLCV.canonical_timestamp, PriceOHLCV.timestamp)
        stmt = (
            select(PriceOHLCV.symbol, ts_expr, PriceOHLCV.close)
            .where(PriceOHLCV.symbol.in_(list(symbols)), PriceOHLCV.timeframe == timeframe)
            .order_by(ts_expr.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        return [(str(r[0]), r[1], float(r[2])) for r in rows if r[2] is not None]

    async def count_ohlcv_bars(self, *, symbol: str, timeframe: str, tx: object) -> int:
        session: Any = tx
        stmt = select(func.count(PriceOHLCV.id)).where(
            PriceOHLCV.symbol == symbol,
            PriceOHLCV.timeframe == timeframe,
        )
        return int((await session.execute(stmt)).scalar_one() or 0)

    async def count_vix_rows(self, *, tx: object) -> int:
        session: Any = tx
        return int((await session.execute(select(func.count(VIXData.id)))).scalar_one() or 0)

    async def count_dxy_rows(self, *, tx: object) -> int:
        session: Any = tx
        return int((await session.execute(select(func.count(DXYData.id)))).scalar_one() or 0)

    async def fetch_new_news_since(self, *, since: datetime, tx: object) -> list[object]:
        session: Any = tx
        result = await session.execute(
            select(NewsItem)
            .where(NewsItem.fetched_at > since)
            .where(NewsItem.source != "calendar_poller")
            .order_by(NewsItem.fetched_at.asc())
        )
        return list(result.scalars().all())

    async def fetch_news_by_ids_or_urls(
        self,
        *,
        item_ids: Sequence[int],
        urls: Sequence[str],
        tx: object,
    ) -> list[object]:
        session: Any = tx
        if item_ids:
            return list(
                (await session.execute(select(NewsItem).where(NewsItem.id.in_(list(item_ids))))).scalars().all()
            )
        if urls:
            return list((await session.execute(select(NewsItem).where(NewsItem.url.in_(list(urls))))).scalars().all())
        return []

    async def filter_existing_news_urls(
        self,
        urls: Sequence[str],
        *,
        tx: Optional[object] = None,
    ) -> set[str]:
        """Return subset of `urls` already persisted in `news_items` (chunked max 500 per IN query)."""
        clean_urls = list(dict.fromkeys(str(u) for u in urls if u))
        if not clean_urls:
            return set()

        async def _query(session: Any) -> set[str]:
            found: set[str] = set()
            for idx in range(0, len(clean_urls), 500):
                chunk = clean_urls[idx : idx + 500]
                rows = (await session.execute(select(NewsItem.url).where(NewsItem.url.in_(chunk)))).scalars().all()
                found.update(str(u) for u in rows if u)
            return found

        if tx is not None:
            return await _query(tx)
        async with self.open_tx(read_only=True) as session:
            return await _query(session)

    async def is_ai_budget_paused(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
    ) -> bool:
        session: Any = tx
        return bool(
            cost_tracker_mod.CostTracker.is_budget_paused_cached()
            or await cost_tracker_mod.CostTracker.is_budget_paused(session, settings=dict(settings))
        )

    async def evaluate_ai_budget(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
    ) -> dict[str, object]:
        session: Any = tx
        raw = await cost_tracker_mod.CostTracker.evaluate_budget(session, settings=dict(settings))
        return {str(k): v for k, v in raw.items()} if isinstance(raw, dict) else {}

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        session: Any = tx
        await TradingEventStore.emit(
            session=session,
            event_type=event_type,
            payload=dict(payload),
            correlation_id=correlation_id,
            actor=actor,
        )

    async def count_open_positions(self, *, tx: object) -> int:
        session: Any = tx
        cnt = (
            await session.execute(select(func.count(Position.id)).where(Position.status == "open"))
        ).scalar_one_or_none()
        return int(cnt or 0)

    async def list_open_position_symbols(
        self,
        *,
        symbols: Optional[Sequence[str]] = None,
        tx: object,
    ) -> list[str]:
        session: Any = tx
        if symbols is not None:
            rows = (
                (
                    await session.execute(
                        select(Position.symbol)
                        .where(Position.symbol.in_(list(symbols)))
                        .where(Position.status == "open")
                    )
                )
                .scalars()
                .all()
            )
            return [str(s) for s in rows if s]
        rows = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
        return list({str(p.symbol) for p in rows if getattr(p, "symbol", None)})

    async def list_open_positions_for_symbols(
        self,
        *,
        symbols: Sequence[str],
        tx: object,
    ) -> list[NewsOpenPositionSnapshot]:
        session: Any = tx
        positions = (
            (
                await session.execute(
                    select(Position).where(Position.status == "open").where(Position.symbol.in_(list(symbols)))
                )
            )
            .scalars()
            .all()
        )
        return [
            NewsOpenPositionSnapshot(
                ticket=pos.mt5_ticket,
                symbol=str(pos.symbol),
                direction=str(pos.direction or ""),
                entry_price=float(pos.entry_price or 0.0),
                sl=pos.sl,
                tp=pos.tp,
                current_price=getattr(pos, "current_price", None),
                trailing_override_json=getattr(pos, "trailing_override_json", None),
                source_strategy_id=getattr(pos, "source_strategy_id", None),
                decision_source=getattr(pos, "decision_source", None),
            )
            for pos in positions
        ]

    async def count_trade_outcomes_between(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
        tx: object,
    ) -> int:
        session: Any = tx
        cnt = (
            await session.execute(
                select(func.count(TradeOutcome.id))
                .where(TradeOutcome.opened_at >= start_at)
                .where(TradeOutcome.opened_at < end_at)
            )
        ).scalar_one_or_none()
        return int(cnt or 0)

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        session.add(
            ActivityLog(
                category=category,
                description=description,
                actor=actor,
            )
        )
        if commit:
            await session.commit()


__all__ = ["SqlAlchemySchedulerMarketRepository"]
