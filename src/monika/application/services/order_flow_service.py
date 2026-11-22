# ==============================================================================
# File: application/services/order_flow_service.py
# Monika Order Flow Application Service
# ==============================================================================

"""
Order Flow Application Service.

Orchestrates DOM L2 querying via Mt5OrderFlowAdapter, time-filtered DB lookups,
and Lee-Ready Tick Rule CVD computation via pure domain OrderFlowEngine.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import pandas as pd
from sqlalchemy import select

from monika.domain.indicators.order_flow import OrderFlowEngine, OrderFlowSnapshot
from monika.infrastructure.brokers.mt5_order_flow_adapter import Mt5OrderFlowAdapter
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator

logger = logging.getLogger("TradingAgent.Services.OrderFlow")


class OrderFlowService:
    """Application Service for Order Flow querying and execution."""

    @staticmethod
    async def analyze_order_flow(
        session: Any = None,
        symbol: str = "",
        lookback: int = 200,
        df: Any = None,
        timeframe: str = "H1",
        mt5_client: Any = None,
        as_of: Optional[Any] = None,
    ) -> OrderFlowSnapshot:
        """Compute OrderFlowSnapshot from live DOM L2 if supported, else DB/in-memory Lee-Ready CVD."""
        import monika.core.primitives.clock as clock

        eff_as_of = clock.ensure_utc(as_of) or clock.now()
        if mt5_client is not None:
            adapter = Mt5OrderFlowAdapter(mt5_client=mt5_client)
            books = await adapter.fetch_dom_books(symbol)
            if books:
                return OrderFlowEngine.compute_dom_l2_snapshot(symbol, books, as_of=eff_as_of)

        if df is None and session is not None:
            try:
                res = await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
                    .where(PriceOHLCV.timestamp <= eff_as_of)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(lookback)
                )
                rows = res.scalars().all()
                if rows and len(rows) >= 2:
                    ordered = list(reversed(rows))
                    df = pd.DataFrame(
                        {
                            "close": [float(r.close) for r in ordered],
                            "volume": [float(r.volume or 0.0) for r in ordered],
                        }
                    )
            except Exception as exc:
                logger.debug("Failed querying PriceOHLCV fallback for %s order flow: %s", symbol, exc)

        return OrderFlowEngine.compute_tick_rule_cvd(symbol=symbol, df=df, lookback=lookback, as_of=eff_as_of)

    @staticmethod
    async def fetch_latest_order_flow(session: Any, symbol: str, as_of: Optional[Any] = None) -> OrderFlowSnapshot:
        """Fetch latest point-in-time OrderFlowSnapshot from DB or compute on-the-fly."""
        row = None
        if session is not None:
            try:
                stmt = (
                    select(TechnicalIndicator)
                    .where(TechnicalIndicator.symbol == symbol)
                    .where(TechnicalIndicator.indicator_name == "ORDER_FLOW_SNAPSHOT")
                )
                if as_of is not None:
                    stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
                stmt = stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1)
                res = await session.execute(stmt)
                row = res.scalar_one_or_none()
            except Exception as exc:
                logger.debug("Error fetching cached order flow for %s: %s", symbol, exc)

        if row and getattr(row, "value_json", None):
            try:
                data = json.loads(row.value_json)
                return OrderFlowSnapshot(
                    symbol=symbol,
                    mode=data.get("mode", "SYNTHETIC_TICK_RULE"),
                    order_book_imbalance=float(data.get("order_book_imbalance", 0.0)),
                    cvd_session_delta=float(data.get("cvd_session_delta", 0.0)),
                    cvd_divergence=data.get("cvd_divergence", "NONE"),
                    top_of_book_depth=data.get("top_of_book_depth", {}),
                    vpin=float(data["vpin"]) if data.get("vpin") is not None else None,
                )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return await OrderFlowService.analyze_order_flow(session=session, symbol=symbol, as_of=as_of)


fetch_latest_order_flow = OrderFlowService.fetch_latest_order_flow
