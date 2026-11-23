# ==============================================================================
# File: infrastructure/database/repositories/market_structure_repository.py
# ==============================================================================

"""SQLAlchemy implementation of MarketStructureStorePort with savepoint isolation."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

import pandas as pd
from sqlalchemy import delete, or_, select

from monika.core.primitives import clock
from monika.domain.indicators.structure import (
    FVGData,
    LiquidityZoneData,
    OrderBlockData,
    StructureBreakData,
    get_fvg_max_distance,
)
from monika.domain.market.market_data_bus import MarketDataBus
from monika.domain.ports.indicator_store_port import MarketStructureStorePort
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.infrastructure.database.models import (
    FVGZone,
    LiquidityZone,
    OrderBlock,
    PriceOHLCV,
    SRZone,
    StructureBreak,
    SwingPoint,
)

logger = logging.getLogger(__name__)


def _to_float(val: object) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return float(str(val))


class SqlAlchemyMarketStructureRepository(MarketStructureStorePort):
    """Concrete SQLAlchemy store for market structure primitives."""

    def isolated_savepoint(self, tx: Optional[object] = None) -> AsyncContextManager[None]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[None]:
            session: Any = tx
            if session is not None and hasattr(session, "begin_nested"):
                nested = session.begin_nested()
                if hasattr(nested, "__aenter__"):
                    async with nested:
                        yield
                    return
            yield

        return _scope()

    async def prune_old_data(
        self,
        symbol: str,
        timeframe: str,
        cutoff: datetime,
        *,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        await session.execute(
            delete(SwingPoint)
            .where(SwingPoint.symbol == symbol)
            .where(SwingPoint.timeframe == timeframe)
            .where(SwingPoint.timestamp < cutoff)
        )
        await session.execute(
            delete(LiquidityZone)
            .where(LiquidityZone.symbol == symbol)
            .where(LiquidityZone.timeframe == timeframe)
            .where(LiquidityZone.identified_at < cutoff)
        )

    async def load_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int = 500,
        tx: Optional[object] = None,
    ) -> Optional[pd.DataFrame]:
        bus = MarketDataBus.get_instance()
        cached_df = bus.get_candles_df(symbol, timeframe, count=limit)
        if cached_df is not None and len(cached_df) >= 50:
            df = cached_df[["open", "high", "low", "close"]].copy()
            return df.loc[~df.index.duplicated(keep="last")]

        session: Any = tx
        if session is None:
            return None

        result = await session.execute(
            select(PriceOHLCV)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= clock.now())
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        rows = result.scalars().all()
        if not rows:
            return None

        rows = list(reversed(rows))
        bus.seed_from_records(symbol, timeframe, rows)

        def _get_ts(r: Any) -> Any:
            c = getattr(r, "canonical_timestamp", None)
            return c if isinstance(c, datetime) else getattr(r, "timestamp", None)

        df = pd.DataFrame(
            {
                "timestamp": [_get_ts(r) for r in rows],
                "open": [r.open for r in rows],
                "high": [r.high for r in rows],
                "low": [r.low for r in rows],
                "close": [r.close for r in rows],
            }
        )
        df.set_index("timestamp", inplace=True)
        return df.loc[~df.index.duplicated(keep="last")]

    async def fetch_unfilled_fvgs(
        self,
        symbol: str,
        timeframe: str,
        *,
        tx: Optional[object] = None,
    ) -> list[FVGData]:
        session: Any = tx
        if session is None:
            return []
        raw_fvgs = (
            (
                await session.execute(
                    select(FVGZone).where(
                        FVGZone.symbol == symbol,
                        FVGZone.timeframe == timeframe,
                        FVGZone.filled_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [
            FVGData(
                symbol=f.symbol,
                timeframe=f.timeframe,
                gap_high=float(f.gap_high),
                gap_low=float(f.gap_low),
                direction=str(f.direction),
                formed_at=f.formed_at,
                filled_at=f.filled_at,
            )
            for f in raw_fvgs
        ]

    async def fetch_unmitigated_order_blocks(
        self,
        symbol: str,
        timeframe: str,
        *,
        tx: Optional[object] = None,
    ) -> list[OrderBlockData]:
        session: Any = tx
        if session is None:
            return []
        raw_obs = (
            (
                await session.execute(
                    select(OrderBlock).where(
                        OrderBlock.symbol == symbol,
                        OrderBlock.timeframe == timeframe,
                        OrderBlock.mitigated_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [
            OrderBlockData(
                symbol=o.symbol,
                timeframe=o.timeframe,
                direction=str(o.direction),
                price_high=float(o.price_high),
                price_low=float(o.price_low),
                formed_at=o.formed_at,
                mitigated_at=o.mitigated_at,
            )
            for o in raw_obs
        ]

    async def save_swings(
        self,
        symbol: str,
        timeframe: str,
        highs: pd.DataFrame,
        lows: pd.DataFrame,
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        await session.execute(
            delete(SwingPoint).where(SwingPoint.symbol == symbol).where(SwingPoint.timeframe == timeframe)
        )
        swing_objects: list[SwingPoint] = []

        for df_part, swing_type in ((highs, "high"), (lows, "low")):
            if df_part.empty:
                continue
            has_confirmed = "confirmed_at" in df_part.columns
            ts_confirmed_col = (
                df_part["confirmed_at"].where(
                    df_part["confirmed_at"].notna()
                    & ~df_part["confirmed_at"].astype(str).str.strip().isin(["", "nan", "NaT", "None"]),
                    df_part["timestamp"],
                )
                if has_confirmed
                else df_part["timestamp"]
            )
            prices = df_part["price"].to_numpy(dtype=float)
            timestamps = [pd.Timestamp(str(t)).to_pydatetime() for t in ts_confirmed_col]
            for ts, p in zip(timestamps, prices):
                swing_objects.append(
                    SwingPoint(
                        symbol=symbol,
                        timeframe=timeframe,
                        timestamp=ts,
                        type=swing_type,
                        price=float(p),
                    )
                )

        if swing_objects:
            session.add_all(swing_objects)
        if commit:
            await session.commit()
        return len(swing_objects)

    async def save_sr_zones(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[Mapping[str, object]],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        await session.execute(delete(SRZone).where(SRZone.symbol == symbol).where(SRZone.timeframe == timeframe))
        for zone in zones:
            session.add(
                SRZone(
                    symbol=symbol,
                    timeframe=timeframe,
                    price_high=_to_float(zone["price_high"]),
                    price_low=_to_float(zone["price_low"]),
                    strength=_to_float(zone["strength"]),
                    last_touched=zone["last_touched"],
                )
            )
        if commit:
            await session.commit()
        return len(zones)

    async def save_liquidity(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[LiquidityZoneData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        await session.execute(
            delete(LiquidityZone).where(LiquidityZone.symbol == symbol).where(LiquidityZone.timeframe == timeframe)
        )
        for zone in zones:
            session.add(
                LiquidityZone(
                    symbol=symbol,
                    timeframe=timeframe,
                    zone_high=float(zone.zone_high),
                    zone_low=float(zone.zone_low),
                    type=str(zone.type),
                    identified_at=zone.identified_at,
                )
            )
        if commit and zones:
            await session.commit()
        return len(zones)

    async def save_fvg(
        self,
        symbol: str,
        timeframe: str,
        zones: Sequence[FVGData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None or not symbol or not timeframe:
            return 0

        max_fvg_per_dir = 4
        bullish_zones = sorted(
            [z for z in zones if z.direction == "bullish" and z.filled_at is None],
            key=lambda x: x.formed_at,
            reverse=True,
        )[:max_fvg_per_dir]
        bearish_zones = sorted(
            [z for z in zones if z.direction == "bearish" and z.filled_at is None],
            key=lambda x: x.formed_at,
            reverse=True,
        )[:max_fvg_per_dir]
        filled_zones = [z for z in zones if z.filled_at is not None][-4:]
        target_zones = bullish_zones + bearish_zones + filled_zones

        cutoff_fvg = datetime.now(timezone.utc) - timedelta(days=14)
        await session.execute(
            delete(FVGZone)
            .where(FVGZone.symbol == symbol)
            .where(FVGZone.timeframe == timeframe)
            .where(FVGZone.filled_at.is_not(None))
            .where(FVGZone.filled_at < cutoff_fvg)
        )

        last_bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == timeframe)
                .where(PriceOHLCV.timestamp <= clock.now())
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        current_price = float(last_bar.close) if last_bar else None

        max_dist = get_fvg_max_distance(symbol)
        max_fvg_age_bars = {"H4": 100, "D1": 60, "H1": 200}
        now_utc = clock.now()
        tf_hours = {"H1": 1, "H4": 4, "D1": 24}.get(timeframe, 4)
        max_age_hours = max_fvg_age_bars.get(timeframe, 100) * tf_hours

        existing_records = (
            (
                await session.execute(
                    select(FVGZone)
                    .where(FVGZone.symbol == symbol)
                    .where(FVGZone.timeframe == timeframe)
                    .where((FVGZone.filled_at.is_(None)) | (FVGZone.formed_at >= cutoff_fvg))
                )
            )
            .scalars()
            .all()
        )

        spec = get_instrument_spec(symbol)
        digits = spec.digits if spec and spec.digits >= 0 else 5
        existing_map = {
            (round(float(f.gap_high), digits), round(float(f.gap_low), digits), str(f.direction)): f
            for f in existing_records
        }

        new_count = 0
        seen_keys: set[tuple[float, float, str]] = set()
        for zone in target_zones:
            key = (round(float(zone.gap_high), digits), round(float(zone.gap_low), digits), str(zone.direction))
            if key in seen_keys:
                continue
            seen_keys.add(key)

            if key in existing_map:
                db_fvg = existing_map[key]
                if zone.filled_at is not None and db_fvg.filled_at is None:
                    db_fvg.filled_at = zone.filled_at
                del existing_map[key]
            else:
                if zone.filled_at is None:
                    formed_ts = (
                        zone.formed_at.replace(tzinfo=timezone.utc) if zone.formed_at.tzinfo is None else zone.formed_at
                    )
                    if (now_utc - formed_ts).total_seconds() / 3600 > max_age_hours:
                        continue
                    if current_price:
                        midpoint = (float(zone.gap_high) + float(zone.gap_low)) / 2.0
                        distance_pct = abs(midpoint - current_price) / max(1e-8, current_price)
                        if distance_pct > max_dist:
                            continue

                session.add(
                    FVGZone(
                        symbol=symbol,
                        timeframe=timeframe,
                        gap_high=float(zone.gap_high),
                        gap_low=float(zone.gap_low),
                        direction=str(zone.direction),
                        formed_at=zone.formed_at,
                        filled_at=zone.filled_at,
                    )
                )
                new_count += 1

        if current_price:
            for fvg in existing_map.values():
                midpoint = (float(fvg.gap_high) + float(fvg.gap_low)) / 2.0
                distance_pct = abs(midpoint - current_price) / max(1e-8, current_price)
                if distance_pct > max_dist * 2:
                    await session.delete(fvg)

        if commit:
            await session.commit()
        return new_count

    async def save_order_blocks(
        self,
        symbol: str,
        timeframe: str,
        blocks: Sequence[OrderBlockData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None or not symbol or not timeframe:
            return 0

        cutoff = datetime.now(timezone.utc) - timedelta(days=90)
        await session.execute(
            delete(OrderBlock)
            .where(OrderBlock.symbol == symbol)
            .where(OrderBlock.timeframe == timeframe)
            .where(OrderBlock.mitigated_at.is_not(None))
            .where(OrderBlock.mitigated_at < cutoff)
        )
        existing_obs = (
            (
                await session.execute(
                    select(OrderBlock).where(OrderBlock.symbol == symbol, OrderBlock.timeframe == timeframe)
                )
            )
            .scalars()
            .all()
        )
        ob_spec = get_instrument_spec(symbol)
        ob_digits = ob_spec.digits if ob_spec and ob_spec.digits >= 0 else 5
        existing_map = {
            (round(float(ob.price_high), ob_digits), round(float(ob.price_low), ob_digits), str(ob.direction)): ob
            for ob in existing_obs
        }

        saved = 0
        seen_keys: set[tuple[float, float, str]] = set()
        for block in blocks:
            key = (
                round(float(block.price_high), ob_digits),
                round(float(block.price_low), ob_digits),
                str(block.direction),
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)

            if key in existing_map:
                existing_ob = existing_map[key]
                if block.mitigated_at and not existing_ob.mitigated_at:
                    existing_ob.mitigated_at = block.mitigated_at
            else:
                session.add(
                    OrderBlock(
                        symbol=symbol,
                        timeframe=timeframe,
                        direction=str(block.direction),
                        price_high=float(block.price_high),
                        price_low=float(block.price_low),
                        formed_at=block.formed_at,
                        mitigated_at=block.mitigated_at,
                    )
                )
                saved += 1

        if commit:
            await session.commit()
        return saved

    async def save_structure_breaks(
        self,
        symbol: str,
        timeframe: str,
        breaks: Sequence[StructureBreakData],
        *,
        commit: bool = True,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        await session.execute(
            delete(StructureBreak).where(StructureBreak.symbol == symbol).where(StructureBreak.timeframe == timeframe)
        )
        for brk in breaks:
            session.add(
                StructureBreak(
                    symbol=symbol,
                    timeframe=timeframe,
                    type=str(brk.type),
                    direction=str(brk.direction),
                    price=float(brk.price),
                    formed_at=brk.formed_at,
                )
            )
        if commit and breaks:
            await session.commit()
        return len(breaks)

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "commit"):
            await session.commit()

    async def rollback_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "rollback"):
            await session.rollback()

    async def get_structure_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: Optional[datetime] = None,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        session: Any = tx
        if session is None:
            return {}

        now = as_of or clock.get_simulated_now() or clock.now()
        highs = (
            (
                await session.execute(
                    select(SwingPoint)
                    .where(SwingPoint.symbol == symbol)
                    .where(SwingPoint.timeframe == timeframe)
                    .where(SwingPoint.type == "high")
                    .where(SwingPoint.timestamp <= now)
                    .order_by(SwingPoint.timestamp.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        lows = (
            (
                await session.execute(
                    select(SwingPoint)
                    .where(SwingPoint.symbol == symbol)
                    .where(SwingPoint.timeframe == timeframe)
                    .where(SwingPoint.type == "low")
                    .where(SwingPoint.timestamp <= now)
                    .order_by(SwingPoint.timestamp.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        sr = (
            (
                await session.execute(
                    select(SRZone)
                    .where(SRZone.symbol == symbol)
                    .where(SRZone.timeframe == timeframe)
                    .where(or_(SRZone.last_touched.is_(None), SRZone.last_touched <= now))
                    .order_by(SRZone.strength.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        liq = (
            (
                await session.execute(
                    select(LiquidityZone)
                    .where(LiquidityZone.symbol == symbol)
                    .where(LiquidityZone.timeframe == timeframe)
                    .where(LiquidityZone.identified_at <= now)
                    .order_by(LiquidityZone.identified_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        fvg = (
            (
                await session.execute(
                    select(FVGZone)
                    .where(FVGZone.symbol == symbol)
                    .where(FVGZone.timeframe == timeframe)
                    .where(FVGZone.formed_at <= now)
                    .where(or_(FVGZone.filled_at.is_(None), FVGZone.filled_at > now))
                    .order_by(FVGZone.formed_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        ob = (
            (
                await session.execute(
                    select(OrderBlock)
                    .where(OrderBlock.symbol == symbol)
                    .where(OrderBlock.timeframe == timeframe)
                    .where(OrderBlock.formed_at <= now)
                    .where(or_(OrderBlock.mitigated_at.is_(None), OrderBlock.mitigated_at > now))
                    .order_by(OrderBlock.formed_at.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        sb = (
            (
                await session.execute(
                    select(StructureBreak)
                    .where(StructureBreak.symbol == symbol)
                    .where(StructureBreak.timeframe == timeframe)
                    .where(StructureBreak.formed_at <= now)
                    .order_by(StructureBreak.formed_at.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        return {
            "swing_highs": [{"price": r.price, "ts": r.timestamp.isoformat()} for r in highs],
            "swing_lows": [{"price": r.price, "ts": r.timestamp.isoformat()} for r in lows],
            "sr_zones": [{"high": r.price_high, "low": r.price_low, "strength": r.strength} for r in sr],
            "liquidity_zones": [{"high": r.zone_high, "low": r.zone_low, "type": r.type} for r in liq],
            "fvg_zones": [
                {"high": r.gap_high, "low": r.gap_low, "dir": r.direction, "formed": r.formed_at.isoformat()}
                for r in fvg
            ],
            "order_blocks": [
                {"high": r.price_high, "low": r.price_low, "dir": r.direction, "formed": r.formed_at.isoformat()}
                for r in ob
            ],
            "structure_breaks": [
                {"price": r.price, "type": r.type, "dir": r.direction, "formed": r.formed_at.isoformat()} for r in sb
            ],
        }


__all__ = ["SqlAlchemyMarketStructureRepository"]
