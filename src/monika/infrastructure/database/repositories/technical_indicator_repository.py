# ==============================================================================
# File: infrastructure/database/repositories/technical_indicator_repository.py
# ==============================================================================

"""SQLAlchemy implementation of TechnicalIndicatorStorePort with savepoint isolation."""

from __future__ import annotations

import inspect
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncContextManager, AsyncIterator, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Row

from monika.core.serialization import fast_json
from monika.domain.market.market_data_bus import MarketDataBus
from monika.domain.ports.indicator_store_port import TechnicalIndicatorStorePort
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator
from monika.infrastructure.database.safe_ops import safe_bulk_upsert, safe_expunge_all

logger = logging.getLogger(__name__)

_KEY_SERIES_INDICATORS: frozenset[str] = frozenset(
    {
        "RSI_14",
        "MACD_12_26_9",
        "MACD",
        "STOCH_14_3",
        "STOCH",
        "ADX_14",
        "ADX",
        "EMA_20",
        "EMA_50",
        "EMA_200",
        "SMA_20",
        "SMA_50",
        "BB_20_2",
        "AC1_20",
        "YANG_ZHANG_VOL_20",
    }
)


def _extract_scalar(val: object) -> Optional[float]:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, dict):
        for k in ("rsi", "histogram", "macd", "adx", "k", "pct_b", "atr", "value"):
            v = val.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
    return None


class SqlAlchemyTechnicalIndicatorRepository(TechnicalIndicatorStorePort):
    """Concrete SQLAlchemy store for technical indicator persistence and queries."""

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

    async def fetch_latest_timestamps(
        self,
        symbols: Sequence[str],
        timeframes: Sequence[str],
        *,
        tx: Optional[object] = None,
    ) -> tuple[dict[tuple[str, str], datetime], dict[tuple[str, str], datetime]]:
        latest_price_map: dict[tuple[str, str], datetime] = {}
        latest_ind_map: dict[tuple[str, str], datetime] = {}
        session: Any = tx
        if session is None:
            return latest_price_map, latest_ind_map

        ts_col = func.coalesce(PriceOHLCV.canonical_timestamp, PriceOHLCV.timestamp)
        stmt_p = (
            select(PriceOHLCV.symbol, PriceOHLCV.timeframe, func.max(ts_col))
            .where(PriceOHLCV.symbol.in_(list(symbols)), PriceOHLCV.timeframe.in_(list(timeframes)))
            .group_by(PriceOHLCV.symbol, PriceOHLCV.timeframe)
        )
        stmt_i = (
            select(TechnicalIndicator.symbol, TechnicalIndicator.timeframe, func.max(TechnicalIndicator.timestamp))
            .where(
                TechnicalIndicator.symbol.in_(list(symbols)),
                TechnicalIndicator.timeframe.in_(list(timeframes)),
            )
            .group_by(TechnicalIndicator.symbol, TechnicalIndicator.timeframe)
        )
        res_p = await session.execute(stmt_p)
        res_i = await session.execute(stmt_i)

        if hasattr(res_p, "fetchall"):
            rows_p = res_p.fetchall()
            if isinstance(rows_p, list):
                for r in rows_p:
                    if isinstance(r, (tuple, list, Row)) and len(r) >= 3 and isinstance(r[2], datetime):
                        latest_price_map[(str(r[0]), str(r[1]))] = r[2]
        if not latest_price_map and hasattr(res_p, "scalar_one_or_none"):
            val_p = res_p.scalar_one_or_none()
            if isinstance(val_p, datetime) and len(symbols) == 1 and len(timeframes) == 1:
                latest_price_map[(symbols[0], timeframes[0])] = val_p

        if hasattr(res_i, "fetchall"):
            rows_i = res_i.fetchall()
            if isinstance(rows_i, list):
                for r in rows_i:
                    if isinstance(r, (tuple, list, Row)) and len(r) >= 3 and isinstance(r[2], datetime):
                        latest_ind_map[(str(r[0]), str(r[1]))] = r[2]
        if not latest_ind_map and hasattr(res_i, "scalar_one_or_none"):
            val_i = res_i.scalar_one_or_none()
            if isinstance(val_i, datetime) and len(symbols) == 1 and len(timeframes) == 1:
                latest_ind_map[(symbols[0], timeframes[0])] = val_i

        return latest_price_map, latest_ind_map

    async def load_ohlcv_raw(
        self,
        symbol: str,
        timeframe: str,
        *,
        limit: int,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> Optional[pd.DataFrame]:
        session: Any = tx
        if session is None:
            return None

        result = await session.execute(
            select(PriceOHLCV)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= cutoff)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        rows = result.scalars().all()
        if not rows:
            return None

        rows = list(reversed(rows))
        MarketDataBus.get_instance().seed_from_records(symbol, timeframe, rows)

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
                "volume": [r.volume for r in rows],
            }
        )
        df.set_index("timestamp", inplace=True)
        df.index = pd.to_datetime(df.index, utc=True)
        return df

    async def save_indicators(
        self,
        symbol: str,
        timeframe: str,
        clean_indicators: Mapping[datetime, Sequence[Mapping[str, object]]],
        *,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0

        timestamps = sorted(clean_indicators.keys())
        if not timestamps:
            return 0
        if len(timestamps) > 100:
            timestamps = timestamps[-100:]

        if len(timestamps) >= 3:
            check_ts = timestamps[-3]
            try:
                res = await session.execute(
                    select(TechnicalIndicator.id)
                    .where(TechnicalIndicator.symbol == symbol)
                    .where(TechnicalIndicator.timeframe == timeframe)
                    .where(TechnicalIndicator.timestamp == check_ts)
                    .limit(1)
                )
                existing_check = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
                if isinstance(existing_check, (int, np.integer)):
                    timestamps = timestamps[-2:]
            except Exception as e:
                logger.debug(f"Incremental indicator check failed, falling back to full save: {e}")

        await session.execute(
            delete(TechnicalIndicator)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.timeframe == timeframe)
            .where(TechnicalIndicator.timestamp.in_(timestamps))
        )

        bulk_rows: list[dict[str, Any]] = []
        for ts in timestamps:
            for entry in clean_indicators.get(ts, ()):
                val_json = entry.get("value_json")
                if val_json is None and "value" in entry:
                    val_json = fast_json.dumps(entry["value"])
                bulk_rows.append(
                    {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "timestamp": ts,
                        "indicator_name": str(entry["name"]),
                        "value_json": str(val_json or ""),
                    }
                )

        if not bulk_rows:
            return 0

        saved = await safe_bulk_upsert(
            session=session,
            model=TechnicalIndicator,
            rows=bulk_rows,
            index_elements=["symbol", "timeframe", "timestamp", "indicator_name"],
            update_cols=["value_json"],
            chunk_size=500,
        )
        await session.commit()
        await safe_expunge_all(session)
        return int(saved)

    async def save_order_flow_snapshot(
        self,
        symbol: str,
        timeframe: str,
        payload_json: str,
        timestamp: datetime,
        *,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        add_res: Any = session.add(
            TechnicalIndicator(
                symbol=symbol,
                timeframe=timeframe,
                indicator_name="ORDER_FLOW_SNAPSHOT",
                value_json=payload_json,
                timestamp=timestamp,
            )
        )
        if inspect.isawaitable(add_res):
            await add_res
        await session.commit()

    async def get_latest_indicator(
        self,
        symbol: str,
        timeframe: str,
        indicator_name: str,
        *,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        session: Any = tx
        if session is None:
            return None
        result = await session.execute(
            select(TechnicalIndicator)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.timeframe == timeframe)
            .where(TechnicalIndicator.indicator_name == indicator_name)
            .where(TechnicalIndicator.timestamp <= cutoff)
            .order_by(TechnicalIndicator.timestamp.desc())
            .limit(1)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return {"timestamp": row.timestamp, "value": fast_json.loads(row.value_json)}

    async def get_indicator_snapshot(
        self,
        symbol: str,
        timeframe: str,
        *,
        series_depth: int = 15,
        cutoff: datetime,
        tx: Optional[object] = None,
    ) -> dict[str, object]:
        session: Any = tx
        if session is None:
            return {}

        fetch_limit = max(2, min(series_depth, 30))
        recent_ts_result = await session.execute(
            select(TechnicalIndicator.timestamp)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.timeframe == timeframe)
            .where(TechnicalIndicator.timestamp <= cutoff)
            .group_by(TechnicalIndicator.timestamp)
            .order_by(TechnicalIndicator.timestamp.desc())
            .limit(fetch_limit)
        )
        recent_ts = recent_ts_result.scalars().all()
        if not recent_ts:
            return {}

        latest_ts = recent_ts[0]
        prev_ts = recent_ts[1] if len(recent_ts) > 1 else None

        rows_by_indicator: dict[str, list[Any]] = {}
        if len(recent_ts) <= 2:
            latest_rows = (
                (
                    await session.execute(
                        select(TechnicalIndicator)
                        .where(TechnicalIndicator.symbol == symbol)
                        .where(TechnicalIndicator.timeframe == timeframe)
                        .where(TechnicalIndicator.timestamp == latest_ts)
                    )
                )
                .scalars()
                .all()
            )
            prev_map: dict[str, Any] = {}
            if prev_ts:
                prev_rows = (
                    (
                        await session.execute(
                            select(TechnicalIndicator)
                            .where(TechnicalIndicator.symbol == symbol)
                            .where(TechnicalIndicator.timeframe == timeframe)
                            .where(TechnicalIndicator.timestamp == prev_ts)
                        )
                    )
                    .scalars()
                    .all()
                )
                prev_map = {r.indicator_name: r for r in prev_rows}
            for r in latest_rows:
                pair = [r]
                if r.indicator_name in prev_map:
                    pair.insert(0, prev_map[r.indicator_name])
                rows_by_indicator[r.indicator_name] = pair
        else:
            all_rows = (
                (
                    await session.execute(
                        select(TechnicalIndicator)
                        .where(TechnicalIndicator.symbol == symbol)
                        .where(TechnicalIndicator.timeframe == timeframe)
                        .where(TechnicalIndicator.timestamp.in_(recent_ts))
                        .order_by(TechnicalIndicator.timestamp.asc())
                    )
                )
                .scalars()
                .all()
            )
            for r in all_rows:
                rows_by_indicator.setdefault(r.indicator_name, []).append(r)

        snapshot: dict[str, object] = {}
        for ind_name, rows in rows_by_indicator.items():
            latest_row = next((r for r in reversed(rows) if r.timestamp == latest_ts), rows[-1])
            prev_row = next((r for r in reversed(rows) if prev_ts and r.timestamp == prev_ts), None)

            curr_val = fast_json.loads(latest_row.value_json)
            prev_val = fast_json.loads(prev_row.value_json) if prev_row else None
            curr_num = _extract_scalar(curr_val)
            prev_num = _extract_scalar(prev_val) if prev_val is not None else None

            delta: Optional[float] = None
            direction = "flat"
            if curr_num is not None and prev_num is not None:
                delta = round(curr_num - prev_num, 5)
                threshold = 0.0001 if abs(curr_num) < 10 else 0.01
                if delta > threshold:
                    direction = "rising"
                elif delta < -threshold:
                    direction = "falling"

            entry: dict[str, object] = {
                "timestamp": latest_row.timestamp,
                "value": curr_val,
                "prev": prev_val,
                "delta": delta,
                "direction": direction,
            }
            if ind_name in _KEY_SERIES_INDICATORS and len(rows) > 1:
                series_vals: list[object] = []
                for r in rows:
                    parsed = fast_json.loads(r.value_json)
                    if isinstance(parsed, dict) and "histogram" in parsed:
                        series_vals.append(round(float(parsed.get("histogram", 0)), 5))
                    elif isinstance(parsed, dict) and "k" in parsed and "d" in parsed:
                        series_vals.append(
                            {
                                "k": round(float(parsed.get("k", 0)), 2),
                                "d": round(float(parsed.get("d", 0)), 2),
                            }
                        )
                    elif isinstance(parsed, dict) and "adx" in parsed:
                        series_vals.append(round(float(parsed.get("adx", 0)), 2))
                    else:
                        num = _extract_scalar(parsed)
                        if num is not None:
                            series_vals.append(round(num, 4))
                if series_vals:
                    entry["series"] = series_vals
            snapshot[ind_name] = entry
        return snapshot

    async def rollback_and_expunge(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is None:
            return
        if hasattr(session, "rollback"):
            await session.rollback()
        await self.expunge_tx(session)

    async def expunge_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "expunge_all"):
            res = session.expunge_all()
            if inspect.isawaitable(res):
                await res


__all__ = ["SqlAlchemyTechnicalIndicatorRepository"]
