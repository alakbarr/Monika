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

from monika.application.bootstrap import resolve_port
from monika.domain.indicators.order_flow import OrderFlowEngine, OrderFlowSnapshot
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort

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
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        if mt5_client is not None:
            books = await store.fetch_dom_books_for_client(symbol, broker_client=mt5_client)
            if books:
                return OrderFlowEngine.compute_dom_l2_snapshot(symbol, books, as_of=eff_as_of)

        if df is None and session is not None:
            try:
                rows = await store.list_ohlcv_bars(symbol, timeframe, limit=lookback, as_of=eff_as_of, tx=session)
                if rows and len(rows) >= 2:
                    df = pd.DataFrame(
                        {
                            "close": [float(r["close"]) if isinstance(r["close"], (int, float)) else 0.0 for r in rows],
                            "volume": [
                                float(r["volume"]) if isinstance(r["volume"], (int, float)) else 0.0 for r in rows
                            ],
                        }
                    )
            except Exception as exc:
                logger.debug("Failed querying PriceOHLCV fallback for %s order flow: %s", symbol, exc)

        return OrderFlowEngine.compute_tick_rule_cvd(symbol=symbol, df=df, lookback=lookback, as_of=eff_as_of)

    @staticmethod
    async def fetch_latest_order_flow(session: Any, symbol: str, as_of: Optional[Any] = None) -> OrderFlowSnapshot:
        """Fetch latest point-in-time OrderFlowSnapshot from DB or compute on-the-fly."""
        raw_json: Optional[str] = None
        if session is not None:
            try:
                store = resolve_port("service_market_store", ServiceMarketStorePort)
                raw_json = await store.get_latest_order_flow_json(symbol, as_of=as_of, tx=session)
            except Exception as exc:
                logger.debug("Error fetching cached order flow for %s: %s", symbol, exc)

        if raw_json:
            try:
                data = json.loads(raw_json)
                return OrderFlowSnapshot(
                    symbol=symbol,
                    mode=data.get("mode", "SYNTHETIC_TICK_RULE"),
                    order_book_imbalance=float(data.get("order_book_imbalance", 0.0)),
                    cvd_session_delta=float(data.get("cvd_session_delta", 0.0)),
                    cvd_divergence=data.get("cvd_divergence", "NONE"),
                    top_of_book_depth=data.get("top_of_book_depth", {}),
                    vpin=float(data["vpin"]) if data.get("vpin") is not None else None,
                )
            except Exception as exc:
                logger.debug("Order flow snapshot persistence skipped: %s", exc)

        return await OrderFlowService.analyze_order_flow(session=session, symbol=symbol, as_of=as_of)


fetch_latest_order_flow = OrderFlowService.fetch_latest_order_flow
