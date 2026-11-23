# ==============================================================================
# Package: monika.application.services
# File: market_intel_service.py
# ==============================================================================

"""
Market Intelligence Application Service.
Consolidates market data fetching, Alpha Factor evaluations, regime classifications,
and economic calendar intelligence for quantitative strategies and Special Council agents.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import pandas as pd

from monika.application.bootstrap import resolve_port
from monika.application.services.vector_factor_service import VectorFactorService
from monika.domain.indicators.alpha_zoo.vector_factor_engine import VectorFactorResult
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort

logger = logging.getLogger("Monika.Application.MarketIntelService")


@dataclass(frozen=True)
class CandleDTO:
    symbol: str
    timeframe: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp: Any = None


@dataclass(frozen=True)
class EconomicEventDTO:
    event_name: str
    currency: str
    impact: str
    actual: Optional[str] = None
    forecast: Optional[str] = None
    previous: Optional[str] = None
    event_time: Any = None


def _to_float(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value))


class MarketIntelService:
    """Canonical Application Service orchestrating market telemetry and Alpha Factor flows."""

    @classmethod
    def evaluate_alpha_factors(
        cls,
        symbol: str,
        df: pd.DataFrame,
        regime: str = "ranging",
        top_k: int = 5,
    ) -> VectorFactorResult:
        """
        Evaluate quantitative alpha factor library on asset OHLCV bars using
        vectorized in-memory engine. Returns top factors and prompt context.
        """
        return VectorFactorService.evaluate_sync(df=df, symbol=symbol, regime=regime, top_k=top_k)

    @classmethod
    async def get_recent_candles(
        cls,
        session: object,
        symbol: str,
        timeframe: str = "H1",
        limit: int = 100,
    ) -> List[CandleDTO]:
        """Fetch latest cached OHLCV candles from persistence store as detached DTOs."""
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        rows = await store.list_ohlcv_bars(symbol, timeframe, limit=limit, tx=session)
        return [
            CandleDTO(
                symbol=str(r["symbol"]),
                timeframe=str(r["timeframe"]),
                open=_to_float(r["open"]),
                high=_to_float(r["high"]),
                low=_to_float(r["low"]),
                close=_to_float(r["close"]),
                volume=_to_float(r["volume"]),
                timestamp=r["timestamp"],
            )
            for r in rows
        ]

    @classmethod
    async def get_upcoming_economic_events(
        cls,
        session: object,
        currencies: Optional[List[str]] = None,
        impact_levels: Optional[List[str]] = None,
        limit: int = 20,
        as_of: Optional[Any] = None,
    ) -> List[EconomicEventDTO]:
        """Fetch upcoming economic calendar news events as detached DTOs."""
        import monika.core.primitives.clock as clock

        now = as_of or clock.now()
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        rows = await store.list_upcoming_calendar_events(
            as_of=now,
            currencies=currencies,
            impact_levels=impact_levels,
            limit=limit,
            tx=session,
        )
        return [
            EconomicEventDTO(
                event_name=str(r["event_name"]),
                currency=str(r["currency"]),
                impact=str(r["impact"]),
                actual=str(r["actual"]) if r["actual"] is not None else None,
                forecast=str(r["forecast"]) if r["forecast"] is not None else None,
                previous=str(r["previous"]) if r["previous"] is not None else None,
                event_time=r["event_time"],
            )
            for r in rows
        ]
