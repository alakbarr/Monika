# ==============================================================================
# Package: monika.application.services
# File: portfolio_service.py
# ==============================================================================

"""
Portfolio & Position Application Service.
Consolidates position queries, performance metrics, and order history across
all user interfaces (CLI, TUI, Telegram, Web Dashboard).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from monika.application.bootstrap import resolve_port
from monika.domain.entities.order import OrderEntity
from monika.domain.entities.position import PositionEntity
from monika.domain.ports.repository import PositionRepositoryPort
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.domain.ports.service_trading_store_port import ServiceTradingStorePort

logger = logging.getLogger("Monika.Application.PortfolioService")


def PositionRepository(session: Any) -> PositionRepositoryPort:
    return resolve_port("service_trading_store", ServiceTradingStorePort).resolve_position_store(session)


class PortfolioService:
    """Canonical Application Service managing portfolio state and metrics."""

    @staticmethod
    async def get_open_positions(
        session: object,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> List[PositionEntity]:
        """Fetch all currently open positions with optional symbol and paper filter."""
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        return await store.get_open_positions(symbol=symbol, is_paper=is_paper, tx=session)

    @staticmethod
    async def get_closed_positions(
        session: object,
        limit: int = 50,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
    ) -> List[PositionEntity]:
        """Fetch recently closed positions with pagination and filters."""
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        return await store.get_closed_positions(limit=limit, symbol=symbol, is_paper=is_paper, tx=session)

    @staticmethod
    async def get_portfolio_metrics(
        session: object,
        is_paper: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Calculate high-level portfolio performance metrics (Win Rate, Total PnL, Volume)."""
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        return dict(await store.get_portfolio_metrics(is_paper=is_paper, tx=session))

    @staticmethod
    async def get_active_orders(
        session: object,
        symbol: Optional[str] = None,
        limit: int = 50,
    ) -> List[OrderEntity]:
        """Fetch pending or in-flight orders."""
        store = resolve_port("service_market_store", ServiceMarketStorePort)
        return await store.get_active_orders(symbol=symbol, limit=limit, tx=session)

    @staticmethod
    async def get_order_logs(
        session: object,
        limit: int = 50,
        action: Optional[str] = None,
    ) -> Sequence[Any]:
        """Fetch latest raw broker order audit logs."""
        return await PositionRepository(session).get_recent_order_logs(limit=limit, action=action)

    @staticmethod
    async def get_portfolio_exposure(
        session: object,
        is_paper: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Aggregate total exposure, gross lots, net lots, and by-symbol breakdown."""
        from decimal import Decimal

        positions = await PortfolioService.get_open_positions(session, is_paper=is_paper)
        q2 = Decimal("0.01")
        by_symbol: Dict[str, Dict[str, Any]] = {}
        total_long_lots = Decimal("0")
        total_short_lots = Decimal("0")
        total_unrealized_pnl = Decimal("0")

        for p in positions:
            sym = p.symbol or "UNKNOWN"
            vol = Decimal(str(p.volume if p.volume is not None else 0))
            pnl = Decimal(str(p.pnl if p.pnl is not None else 0))
            total_unrealized_pnl += pnl
            side = (getattr(p, "direction", None) or getattr(p, "side", "") or "").lower()
            if sym not in by_symbol:
                by_symbol[sym] = {
                    "long_lots": Decimal("0"),
                    "short_lots": Decimal("0"),
                    "net_lots": Decimal("0"),
                    "unrealized_pnl": Decimal("0"),
                    "count": 0,
                }
            by_symbol[sym]["count"] += 1
            by_symbol[sym]["unrealized_pnl"] += pnl
            if side in ("buy", "long"):
                by_symbol[sym]["long_lots"] += vol
                total_long_lots += vol
            else:
                by_symbol[sym]["short_lots"] += vol
                total_short_lots += vol

        for data in by_symbol.values():
            data["net_lots"] = (data["long_lots"] - data["short_lots"]).quantize(q2)
            data["long_lots"] = data["long_lots"].quantize(q2)
            data["short_lots"] = data["short_lots"].quantize(q2)
            data["unrealized_pnl"] = data["unrealized_pnl"].quantize(q2)

        # Calculate Net Currency Exposure (e.g. USD, EUR, GBP, XAU)
        from monika.domain.market.instrument_identity import resolve_instrument_identity

        by_currency_dec: Dict[str, Dict[str, Decimal]] = {}
        for p in positions:
            sym = p.symbol or "UNKNOWN"
            vol = Decimal(str(p.volume if p.volume is not None else 0))
            side = (getattr(p, "direction", None) or getattr(p, "side", "") or "").lower()
            is_long = side in ("buy", "long")

            ident = resolve_instrument_identity(sym)
            base = ident.base_currency or "UNKNOWN"
            quote = ident.quote_currency or "USD"

            for c_curr in (base, quote):
                if c_curr not in by_currency_dec:
                    by_currency_dec[c_curr] = {
                        "long_lots": Decimal("0"),
                        "short_lots": Decimal("0"),
                        "net_lots": Decimal("0"),
                    }

            if is_long:
                by_currency_dec[base]["long_lots"] += vol
                by_currency_dec[quote]["short_lots"] += vol
            else:
                by_currency_dec[base]["short_lots"] += vol
                by_currency_dec[quote]["long_lots"] += vol

        by_currency: Dict[str, Dict[str, Decimal]] = {}
        for c_curr, data in by_currency_dec.items():
            by_currency[c_curr] = {
                "long_lots": data["long_lots"].quantize(q2),
                "short_lots": data["short_lots"].quantize(q2),
                "net_lots": (data["long_lots"] - data["short_lots"]).quantize(q2),
            }

        return {
            "open_positions_count": len(positions),
            "total_gross_lots": (total_long_lots + total_short_lots).quantize(q2),
            "total_net_lots": (total_long_lots - total_short_lots).quantize(q2),
            "total_long_lots": total_long_lots.quantize(q2),
            "total_short_lots": total_short_lots.quantize(q2),
            "total_unrealized_pnl": total_unrealized_pnl.quantize(q2),
            "by_symbol": by_symbol,
            "by_currency": by_currency,
        }
