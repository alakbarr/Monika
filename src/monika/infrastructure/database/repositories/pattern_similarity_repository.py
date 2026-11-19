# ==============================================================================
# File: infrastructure/database/repositories/pattern_similarity_repository.py
# ==============================================================================

"""
SQLAlchemy Pattern Similarity Data Repository (`D1-A`).

Implements PatternSimilarityDataPort, isolating ORM/web-search dependencies
out of `domain/indicators/pattern_similarity/`.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, TypeVar

from sqlalchemy import case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.ports import PatternSimilarityDataPort
from monika.infrastructure.database.db import get_read_session, get_write_session
from monika.infrastructure.database.models import (
    DXYData,
    InterestRate,
    MarketChronicle,
    PriceOHLCV,
    VIXData,
)

logger = logging.getLogger("TradingAgent.PatternSimilarityRepository")

_T = TypeVar("_T")


class SqlAlchemyPatternSimilarityRepository(PatternSimilarityDataPort):
    """Concrete SQLAlchemy & web-search repository fulfilling PatternSimilarityDataPort."""

    def __init__(
        self,
        session: Optional[AsyncSession] = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.session: Optional[AsyncSession] = session
        self.settings: Dict[str, Any] = settings or {}

    async def _run_read(
        self,
        session: Optional[Any],
        fn: Callable[[AsyncSession], Awaitable[_T]],
    ) -> _T:
        """Execute a read query on a caller-provided session or isolated read-only session."""
        sess: Optional[AsyncSession] = session or self.session
        if sess is not None:
            return await fn(sess)
        async with get_read_session() as read_session:
            return await fn(read_session)

    async def _run_write(
        self,
        session: Optional[Any],
        fn: Callable[[AsyncSession], Awaitable[_T]],
    ) -> _T:
        """Execute a write mutation on a caller-provided session or exclusive write session."""
        sess: Optional[AsyncSession] = session or self.session
        if sess is not None:
            return await fn(sess)
        async with get_write_session() as write_session:
            return await fn(write_session)

    async def get_vix_value(
        self,
        match_date: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> Optional[Tuple[float, datetime]]:
        """Fetch latest VIX (close, date) on or before match_date."""
        return await self._run_read(session, lambda s: self._query_vix_value(s, match_date))

    async def _query_vix_value(
        self,
        session: AsyncSession,
        match_date: Optional[datetime],
    ) -> Optional[Tuple[float, datetime]]:
        stmt = select(VIXData)
        if match_date is not None:
            stmt = stmt.where(VIXData.date <= match_date)
        row = (await session.execute(stmt.order_by(desc(VIXData.date)).limit(1))).scalar_one_or_none()
        if row and row.close and row.close > 0 and row.date is not None:
            dt = row.date if row.date.tzinfo is not None else row.date.replace(tzinfo=UTC)
            return float(row.close), dt
        return None

    async def get_dxy_series(
        self,
        match_date: Optional[datetime] = None,
        limit: int = 15,
        session: Optional[Any] = None,
    ) -> List[Tuple[datetime, float]]:
        """Fetch recent DXY (date, close) points ordered oldest-to-newest."""
        return await self._run_read(session, lambda s: self._query_dxy_series(s, match_date, limit))

    async def _query_dxy_series(
        self,
        session: AsyncSession,
        match_date: Optional[datetime],
        limit: int,
    ) -> List[Tuple[datetime, float]]:
        stmt = select(DXYData)
        if match_date is not None:
            stmt = stmt.where(DXYData.date <= match_date)
        rows = list((await session.execute(stmt.order_by(desc(DXYData.date)).limit(limit))).scalars().all())
        result: List[Tuple[datetime, float]] = []
        for r in reversed(rows):
            if r.date is not None and r.close is not None:
                dt = r.date if r.date.tzinfo is not None else r.date.replace(tzinfo=UTC)
                result.append((dt, float(r.close)))
        return result

    async def get_interest_rate_history(
        self,
        bank: str = "FED",
        match_date: Optional[datetime] = None,
        limit: int = 2,
        session: Optional[Any] = None,
    ) -> List[Tuple[datetime, float]]:
        """Fetch recent central bank interest rate decisions (newest first)."""
        return await self._run_read(session, lambda s: self._query_interest_rate_history(s, bank, match_date, limit))

    async def _query_interest_rate_history(
        self,
        session: AsyncSession,
        bank: str,
        match_date: Optional[datetime],
        limit: int,
    ) -> List[Tuple[datetime, float]]:
        stmt = select(InterestRate).where(InterestRate.bank == bank)
        if match_date is not None:
            stmt = stmt.where(InterestRate.effective_date <= match_date)
        rows = (await session.execute(stmt.order_by(desc(InterestRate.effective_date)).limit(limit))).scalars().all()
        result: List[Tuple[datetime, float]] = []
        for r in rows:
            if r.effective_date is not None and r.rate_percent is not None:
                dt = r.effective_date if r.effective_date.tzinfo is not None else r.effective_date.replace(tzinfo=UTC)
                result.append((dt, float(r.rate_percent)))
        return result

    async def get_market_chronicles(
        self,
        start_date: datetime,
        end_date: datetime,
        limit: int = 3,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch MarketChronicle rows within [start_date, end_date]."""
        return await self._run_read(session, lambda s: self._query_market_chronicles(s, start_date, end_date, limit))

    async def _query_market_chronicles(
        self,
        session: AsyncSession,
        start_date: datetime,
        end_date: datetime,
        limit: int,
    ) -> List[Dict[str, Any]]:
        severity_rank = case(
            {"critical": 4, "high": 3, "medium": 2, "low": 1},
            value=func.lower(MarketChronicle.severity),
            else_=0,
        )
        stmt = (
            select(MarketChronicle)
            .where(MarketChronicle.event_date.between(start_date, end_date))
            .order_by(desc(severity_rank), desc(MarketChronicle.event_date))
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "category": str(getattr(c, "category", "") or ""),
                "headline": str(getattr(c, "headline", "") or ""),
                "severity": getattr(c, "severity", None),
                "event_date": getattr(c, "event_date", None),
            }
            for c in rows
        ]

    async def cache_market_chronicle(
        self,
        event_date: datetime,
        category: str,
        headline: str,
        narrative: str,
        currencies_affected: str,
        severity: str = "medium",
        session: Optional[Any] = None,
    ) -> bool:
        """Persist an auto-curated MarketChronicle archive row."""
        try:
            await self._run_write(
                session,
                lambda s: self._write_market_chronicle(
                    s,
                    event_date=event_date,
                    category=category,
                    headline=headline,
                    narrative=narrative,
                    currencies_affected=currencies_affected,
                    severity=severity,
                ),
            )
            return True
        except Exception as err:
            logger.debug(f"Could not persist MarketChronicle cache: {err}")
            return False

    async def _write_market_chronicle(
        self,
        session: AsyncSession,
        event_date: datetime,
        category: str,
        headline: str,
        narrative: str,
        currencies_affected: str,
        severity: str,
    ) -> None:
        entry = MarketChronicle(
            event_date=event_date,
            category=category,
            headline=headline,
            narrative=narrative,
            currencies_affected=currencies_affected,
            severity=severity,
            is_ongoing=False,
            created_at=clock.now(),
        )
        session.add(entry)
        await session.flush()

    async def get_ohlcv_bars(
        self,
        symbol: str,
        timeframe: str,
        limit: Optional[int] = None,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        lookback_years: Optional[float] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch chronological OHLCV bar dicts [timestamp, open, high, low, close, volume]."""
        return await self._run_read(
            session,
            lambda s: self._query_ohlcv_bars(
                s,
                symbol=symbol,
                timeframe=timeframe,
                limit=limit,
                since=since,
                until=until,
                lookback_years=lookback_years,
            ),
        )

    async def _query_ohlcv_bars(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        limit: Optional[int],
        since: Optional[datetime],
        until: Optional[datetime],
        lookback_years: Optional[float],
    ) -> List[Dict[str, Any]]:
        eff_since = since
        if eff_since is None and lookback_years is not None:
            stmt_max = select(func.max(PriceOHLCV.timestamp)).where(
                PriceOHLCV.symbol == symbol,
                PriceOHLCV.timeframe == timeframe,
            )
            if until is not None:
                stmt_max = stmt_max.where(PriceOHLCV.timestamp <= until)
            max_ts_val = (await session.execute(stmt_max)).scalar()
            ref_time = max_ts_val if max_ts_val else (until if until is not None else clock.now())
            eff_since = ref_time - timedelta(days=int(lookback_years * 365))

        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
        if eff_since is not None:
            stmt = stmt.where(PriceOHLCV.timestamp >= eff_since)
        if until is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= until)

        if limit is not None and eff_since is None:
            rows = list((await session.execute(stmt.order_by(desc(PriceOHLCV.timestamp)).limit(limit))).scalars().all())
            rows.reverse()
        else:
            stmt = stmt.order_by(PriceOHLCV.timestamp.asc())
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = list((await session.execute(stmt)).scalars().all())

        return [
            {
                "timestamp": r.timestamp,
                "open": float(r.open),
                "high": float(r.high),
                "low": float(r.low),
                "close": float(r.close),
                "volume": float(r.volume or 0.0),
            }
            for r in rows
        ]

    async def search_web_finance(
        self,
        query: str,
        max_results: int = 2,
        settings: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Perform bounded financial news web search via infrastructure web search adapter."""
        try:
            from monika.infrastructure.data_ingestion.sources.web_search import get_web_search_service

            search_service = get_web_search_service(settings if settings is not None else self.settings)
            if not search_service:
                return []
            search_res = await asyncio.wait_for(
                search_service.search(query=query, topic="finance", max_results=max_results),
                timeout=8.0,
            )
            if isinstance(search_res, dict):
                raw_items = search_res.get("results", [])
            elif isinstance(search_res, list):
                raw_items = search_res
            else:
                raw_items = []
            return [item for item in raw_items if isinstance(item, dict)]
        except Exception as err:
            logger.debug(f"Pattern similarity web search unavailable: {err}")
            return []
