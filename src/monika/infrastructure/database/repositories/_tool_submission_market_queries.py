# ==============================================================================
# File: infrastructure/database/repositories/_tool_submission_market_queries.py
# ==============================================================================

"""
Read-only SQLAlchemy config, OHLCV, indicator, and SMC zone queries for
SqlAlchemyToolSubmissionRepository (PR R3.4 Slice B).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import func, select

from monika.domain.ports.tool_submission_store_port import (
    ToolFvgZone,
    ToolLiquidityZone,
    ToolOhlcvStats,
    ToolOrderBlock,
    ToolPriceBar,
    ToolSrZone,
    ToolSwingPoint,
)
from monika.infrastructure.database.models import (
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PriceOHLCV,
    SRZone,
    SwingPoint,
    SystemConfig,
    TechnicalIndicator,
)

logger = logging.getLogger(__name__)


class _ToolSubmissionMarketQueryComponent:
    """Read-only SQLAlchemy queries for SystemConfig, OHLCV, indicators, and SMC zones."""

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is None:
            return None
        return cfg.value

    async def get_system_config_value_safe(
        self,
        key: str,
        *,
        tx: object,
        max_retries: int = 2,
    ) -> Optional[str]:
        session: Any = tx
        if not session:
            return None
        stmt = select(SystemConfig).where(SystemConfig.key == key)
        lock = getattr(session, "_session_lock", None)
        cur_task = asyncio.current_task()
        res: Any = None

        for attempt in range(max_retries):
            try:
                if lock and getattr(lock, "_owner_task", None) is not cur_task:
                    async with lock:
                        setattr(lock, "_owner_task", cur_task)
                        try:
                            res = await session.execute(stmt)
                        finally:
                            setattr(lock, "_owner_task", None)
                else:
                    res = await session.execute(stmt)
                break
            except Exception as exc:
                err_str = str(exc).lower()
                is_concurrency = (
                    "another operation is in progress" in err_str
                    or "cannot perform operation" in err_str
                    or "concurrent operations are not permitted" in err_str
                    or "provisioning a new connection" in err_str
                    or "operation already in progress" in err_str
                    or "recursive use of cursors not allowed" in err_str
                    or "database is locked" in err_str
                )
                if is_concurrency and attempt < max_retries - 1:
                    try:
                        await session.rollback()
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                    await asyncio.sleep(0.05)
                    continue
                if "has no attribute 'execute'" in err_str or "not bound" in err_str or "nonetype" in err_str:
                    logger.debug(f"get_system_config_value_safe session error (non-fatal, returning None): {exc}")
                    return None
                raise

        cfg = res.scalar_one_or_none() if res is not None else None
        if cfg is None:
            return None
        return cfg.value

    async def get_first_system_config_value(
        self,
        keys: Sequence[str],
        *,
        tx: object,
    ) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(list(keys))))).scalars().first()
        if cfg is None:
            return None
        return cfg.value

    async def get_latest_price_close(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[float]:
        session: Any = tx
        last_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == timeframe)
                .where(PriceOHLCV.timestamp <= as_of)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last_bar is None or last_bar.close is None:
            return None
        return float(last_bar.close)

    async def get_latest_symbol_close(self, *, symbol: str, tx: object) -> Optional[float]:
        session: Any = tx
        last_px = (
            await session.execute(
                select(PriceOHLCV.close)
                .where(PriceOHLCV.symbol == symbol)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last_px is None:
            return None
        return float(last_px)

    async def list_recent_price_bars(
        self,
        *,
        symbol: str,
        timeframe: str,
        as_of: datetime,
        limit: int,
        tx: object,
    ) -> list[ToolPriceBar]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == timeframe)
                    .where(PriceOHLCV.timestamp <= as_of)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            ToolPriceBar(
                timestamp=getattr(r, "timestamp", None),
                open=getattr(r, "open", None),
                high=getattr(r, "high", None),
                low=getattr(r, "low", None),
                close=getattr(r, "close", None),
                volume=getattr(r, "volume", None),
            )
            for r in rows
        ]

    async def get_ohlcv_count_and_latest_timestamp(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        as_of: datetime,
        tx: object,
    ) -> ToolOhlcvStats:
        session: Any = tx
        stats = (
            await session.execute(
                select(
                    func.count(PriceOHLCV.id),
                    func.max(PriceOHLCV.timestamp),
                )
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe.in_(list(timeframes)))
                .where(PriceOHLCV.timestamp <= as_of)
            )
        ).first()
        bar_count = int(stats[0] or 0) if stats else 0
        latest_ts = stats[1] if stats else None
        return ToolOhlcvStats(bar_count=bar_count, latest_timestamp=latest_ts)

    async def get_latest_indicator_value_json(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        as_of: datetime,
        tx: object,
    ) -> Optional[str]:
        session: Any = tx
        row = (
            await session.execute(
                select(TechnicalIndicator)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe == timeframe)
                .where(TechnicalIndicator.indicator_name == indicator_name)
                .where(TechnicalIndicator.timestamp <= as_of)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return row.value_json

    async def list_indicator_value_jsons(
        self,
        *,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        since: datetime,
        until: datetime,
        limit: int,
        tx: object,
    ) -> list[str]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(TechnicalIndicator.value_json)
                    .where(TechnicalIndicator.symbol == symbol)
                    .where(TechnicalIndicator.timeframe == timeframe)
                    .where(TechnicalIndicator.indicator_name == indicator_name)
                    .where(TechnicalIndicator.timestamp >= since)
                    .where(TechnicalIndicator.timestamp <= until)
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def get_latest_indicator_timestamp(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        session: Any = tx
        return (
            await session.execute(
                select(TechnicalIndicator.timestamp)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe.in_(list(timeframes)))
                .where(TechnicalIndicator.timestamp <= as_of)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_unfilled_fvg_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: Optional[int],
        order_by_formed_desc: bool,
        tx: object,
    ) -> list[ToolFvgZone]:
        session: Any = tx
        stmt = (
            select(FVGZone)
            .where(FVGZone.symbol == symbol)
            .where(FVGZone.timeframe.in_(list(timeframes)))
            .where(FVGZone.filled_at.is_(None))
        )
        if order_by_formed_desc:
            stmt = stmt.order_by(FVGZone.formed_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ToolFvgZone(
                gap_low=float(r.gap_low),
                gap_high=float(r.gap_high),
                direction=getattr(r, "direction", None),
            )
            for r in rows
        ]

    async def list_unmitigated_order_blocks(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: Optional[int],
        order_by_formed_desc: bool,
        tx: object,
    ) -> list[ToolOrderBlock]:
        session: Any = tx
        stmt = (
            select(OrderBlock)
            .where(OrderBlock.symbol == symbol)
            .where(OrderBlock.timeframe.in_(list(timeframes)))
            .where(OrderBlock.mitigated_at.is_(None))
        )
        if order_by_formed_desc:
            stmt = stmt.order_by(OrderBlock.formed_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [
            ToolOrderBlock(
                price_low=float(r.price_low),
                price_high=float(r.price_high),
                direction=getattr(r, "direction", None),
            )
            for r in rows
        ]

    async def list_swing_points_around_entry(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        swing_type: str,
        entry_price: float,
        limit: int,
        tx: object,
    ) -> list[ToolSwingPoint]:
        session: Any = tx
        stmt = (
            select(SwingPoint)
            .where(SwingPoint.symbol == symbol)
            .where(SwingPoint.timeframe.in_(list(timeframes)))
            .where(SwingPoint.type == swing_type)
        )
        if swing_type == "low":
            stmt = stmt.where(SwingPoint.price <= entry_price).order_by(SwingPoint.price.desc()).limit(limit)
        else:
            stmt = stmt.where(SwingPoint.price >= entry_price).order_by(SwingPoint.price.asc()).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [ToolSwingPoint(price=float(r.price), swing_type=str(getattr(r, "type", swing_type))) for r in rows]

    async def list_recent_swing_points(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        limit: int,
        tx: object,
    ) -> list[ToolSwingPoint]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(SwingPoint)
                    .where(SwingPoint.symbol == symbol)
                    .where(SwingPoint.timeframe.in_(list(timeframes)))
                    .order_by(SwingPoint.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [ToolSwingPoint(price=float(r.price), swing_type=str(getattr(r, "type", ""))) for r in rows]

    async def list_sr_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        tx: object,
    ) -> list[ToolSrZone]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(SRZone).where(SRZone.symbol == symbol).where(SRZone.timeframe.in_(list(timeframes)))
                )
            )
            .scalars()
            .all()
        )
        return [ToolSrZone(price_low=float(r.price_low), price_high=float(r.price_high)) for r in rows]

    async def list_liquidity_zones(
        self,
        *,
        symbol: str,
        timeframes: Sequence[str],
        tx: object,
    ) -> list[ToolLiquidityZone]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(LiquidityZone)
                    .where(LiquidityZone.symbol == symbol)
                    .where(LiquidityZone.timeframe.in_(list(timeframes)))
                )
            )
            .scalars()
            .all()
        )
        return [
            ToolLiquidityZone(
                zone_low=float(r.zone_low),
                zone_high=float(r.zone_high),
                zone_type=getattr(r, "type", None),
            )
            for r in rows
        ]


__all__ = ["_ToolSubmissionMarketQueryComponent", "_ToolSubmissionMarketQueryMixin"]

_ToolSubmissionMarketQueryMixin = _ToolSubmissionMarketQueryComponent
