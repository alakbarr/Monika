# ==============================================================================
# File: infrastructure/database/repositories/tool_market_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for ToolMarketStorePort (PR R3.4 Slice D).

Implements market OHLCV, structure, SMC, and technical indicator reads directly,
inheriting macro, news, config, telemetry, and trade-history queries from
`_ToolMarketMacroComponent`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import desc, or_, select

from monika.domain.ports.tool_market_store_port import ToolMarketStorePort
from monika.infrastructure.database.models import (
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PriceOHLCV,
    SRZone,
    StructureBreak,
    SwingPoint,
    TechnicalIndicator,
)
from monika.infrastructure.database.repositories._tool_market_macro_mixin import _ToolMarketMacroComponent


class SqlAlchemyToolMarketRepository(_ToolMarketMacroComponent, ToolMarketStorePort):
    """Concrete SQLAlchemy store for market, SMC, macro, news, quant, and system-info tools."""

    async def list_ohlcv_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        ascending: bool = False,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
        if since is not None:
            stmt = stmt.where(PriceOHLCV.timestamp >= since)
        if until is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= until)
        stmt = stmt.order_by(PriceOHLCV.timestamp.asc() if ascending else PriceOHLCV.timestamp.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_ohlcv_bar(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        until: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(PriceOHLCV.timeframe == timeframe)
        if until is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= until)
        stmt = stmt.order_by(desc(PriceOHLCV.timestamp)).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_latest_ohlcv_close(
        self,
        *,
        symbol: str,
        timeframes: Optional[Sequence[str]] = None,
        until: Optional[datetime] = None,
        tx: object,
    ) -> Optional[float]:
        session: Any = tx
        stmt = select(PriceOHLCV.close).where(PriceOHLCV.symbol == symbol)
        if timeframes:
            stmt = stmt.where(PriceOHLCV.timeframe.in_(list(timeframes)))
        if until is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= until)
        stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1)
        val = (await session.execute(stmt)).scalar_one_or_none()
        return float(val) if val is not None else None

    async def list_ohlcv_closes(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        tx: object,
    ) -> list[float]:
        session: Any = tx
        stmt = (
            select(PriceOHLCV.close)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [float(c) for c in rows]

    async def list_ohlcv_timestamp_closes(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 100,
        tx: object,
    ) -> list[tuple[object, float]]:
        session: Any = tx
        stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).all()
        return [(r[0], float(r[1])) for r in rows]

    async def list_swing_points(
        self,
        *,
        symbol: str,
        timeframe: str,
        until: Optional[datetime] = None,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(SwingPoint).where(SwingPoint.symbol == symbol, SwingPoint.timeframe == timeframe)
        if until is not None:
            stmt = stmt.where(SwingPoint.timestamp <= until)
        stmt = stmt.order_by(SwingPoint.timestamp.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_structure_breaks(
        self,
        *,
        symbol: str,
        timeframe: str,
        until: Optional[datetime] = None,
        limit: int = 5,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(StructureBreak).where(StructureBreak.symbol == symbol, StructureBreak.timeframe == timeframe)
        if until is not None:
            stmt = stmt.where(StructureBreak.formed_at <= until)
        stmt = stmt.order_by(StructureBreak.formed_at.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_sr_zones(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        order_by: Optional[str] = None,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(SRZone).where(SRZone.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(SRZone.timeframe == timeframe)
        if as_of is not None:
            stmt = stmt.where(or_(SRZone.last_touched.is_(None), SRZone.last_touched <= as_of))
        if order_by == "last_touched":
            stmt = stmt.order_by(desc(SRZone.last_touched))
        elif order_by == "strength":
            stmt = stmt.order_by(desc(SRZone.strength))
        return list((await session.execute(stmt.limit(limit))).scalars().all())

    async def list_order_blocks(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        since: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        unmitigated_only: bool = False,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(OrderBlock).where(OrderBlock.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(OrderBlock.timeframe == timeframe)
        if since is not None:
            stmt = stmt.where(OrderBlock.formed_at >= since)
        if as_of is not None:
            stmt = stmt.where(OrderBlock.formed_at <= as_of)
        if unmitigated_only:
            if as_of is not None:
                stmt = stmt.where(or_(OrderBlock.mitigated_at.is_(None), OrderBlock.mitigated_at > as_of))
            else:
                stmt = stmt.where(OrderBlock.mitigated_at.is_(None))
        stmt = stmt.order_by(OrderBlock.formed_at.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_fvg_zones(
        self,
        *,
        symbol: str,
        timeframe: Optional[str] = None,
        as_of: Optional[datetime] = None,
        unfilled_only: bool = False,
        order_desc: bool = True,
        limit: int = 30,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(FVGZone).where(FVGZone.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(FVGZone.timeframe == timeframe)
        if as_of is not None:
            stmt = stmt.where(FVGZone.formed_at <= as_of)
        if unfilled_only:
            if as_of is not None:
                stmt = stmt.where(or_(FVGZone.filled_at.is_(None), FVGZone.filled_at > as_of))
            else:
                stmt = stmt.where(FVGZone.filled_at.is_(None))
        if order_desc:
            stmt = stmt.order_by(FVGZone.formed_at.desc())
        return list((await session.execute(stmt.limit(limit))).scalars().all())

    async def list_liquidity_zones(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(LiquidityZone)
            .where(LiquidityZone.symbol == symbol, LiquidityZone.timeframe == timeframe)
            .order_by(LiquidityZone.identified_at.desc())
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_technical_indicator(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        until: datetime,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        stmt = (
            select(TechnicalIndicator)
            .where(
                TechnicalIndicator.symbol == symbol,
                TechnicalIndicator.timeframe == timeframe,
                TechnicalIndicator.indicator_name == indicator_name,
                TechnicalIndicator.timestamp <= until,
            )
            .order_by(TechnicalIndicator.timestamp.desc())
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()


__all__ = ["SqlAlchemyToolMarketRepository"]

_ToolMarketMacroMixin = _ToolMarketMacroComponent
