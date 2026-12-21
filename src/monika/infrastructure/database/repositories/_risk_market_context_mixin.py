"""Market context (OHLCV, VIX, DXY, yields, calendar, VPIN, SL history) mixin for SqlAlchemyRiskRepository."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.infrastructure.database.models import (
    DXYData,
    EconomicCalendar,
    PaperTradeRecord,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TimesFMForecast,
    TradeOutcome,
    TreasuryYield,
    UserPreference,
    VIXData,
)
from monika.infrastructure.database.repositories._risk_base import (
    _RiskRepositoryBase,
    _as_utc,
    logger,
)


class _RiskMarketContextComponent(_RiskRepositoryBase):
    async def get_recent_vix(
        self,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> Optional[float]:
        """Retrieve most recent VIX index value."""
        return await self._run_read(session, lambda s: self._query_vix(s, as_of=as_of))

    async def _query_vix(self, session: AsyncSession, as_of: Optional[datetime] = None) -> Optional[float]:
        eod_cutoff = clock.get_eod_cutoff(as_of or clock.now())
        stmt = select(VIXData).where(VIXData.date <= eod_cutoff).order_by(desc(VIXData.date)).limit(1)
        res = await session.execute(stmt)
        vix_row = res.scalar_one_or_none()
        if vix_row and vix_row.close is not None:
            return float(vix_row.close)
        return None

    async def get_recent_vix_term_structure(
        self,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> tuple[float | None, float | None, int | None]:
        """Retrieve ``(vix, vix3m, nyse_trading_days_age)`` with strict dual-series fail-closed staleness."""
        from monika.infrastructure.database.repositories._vix_term_structure_query import query_vix_term_structure

        return await self._run_read(session, lambda s: query_vix_term_structure(s, as_of=as_of))

    async def get_recent_price_bars(
        self,
        symbol: str,
        timeframe: str = "H1",
        limit: int = 100,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve price history OHLCV bars."""
        return await self._run_read(
            session,
            lambda s: self._query_price_bars(s, symbol, timeframe, limit, as_of=as_of),
        )

    async def _query_price_bars(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        limit: int,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        conditions = [PriceOHLCV.symbol == symbol.upper().strip(), PriceOHLCV.timeframe == timeframe]
        if as_of is not None:
            conditions.append(PriceOHLCV.timestamp <= as_of)
        stmt = select(PriceOHLCV).where(*conditions).order_by(desc(PriceOHLCV.timestamp)).limit(limit)
        res = await session.execute(stmt)
        bars: List[Dict[str, Any]] = []
        for row in reversed(res.scalars().all()):
            bars.append(
                {
                    "time": row.timestamp.isoformat() if hasattr(row.timestamp, "isoformat") else str(row.timestamp),
                    "open": float(row.open),
                    "high": float(row.high),
                    "low": float(row.low),
                    "close": float(row.close),
                    "volume": float(row.volume or 0.0),
                }
            )
        return bars

    async def get_economic_calendar_events(
        self,
        start_time: datetime,
        end_time: datetime,
        currencies: Optional[List[str]] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve high and medium impact economic calendar events in time window."""
        return await self._run_read(
            session,
            lambda s: self._query_calendar_events(s, start_time, end_time, currencies),
        )

    async def _query_calendar_events(
        self,
        session: AsyncSession,
        start_time: datetime,
        end_time: datetime,
        currencies: Optional[List[str]],
    ) -> List[Dict[str, Any]]:
        stmt = (
            select(EconomicCalendar)
            .where(EconomicCalendar.event_time >= start_time, EconomicCalendar.event_time <= end_time)
            .order_by(EconomicCalendar.event_time.asc())
        )
        if currencies:
            curr_upper = [c.upper() for c in currencies]
            stmt = stmt.where(EconomicCalendar.currency.in_(curr_upper))
        res = await session.execute(stmt)
        events: List[Dict[str, Any]] = []
        for row in res.scalars().all():
            events.append(
                {
                    "id": row.id,
                    "title": getattr(row, "event_name", None) or getattr(row, "title", "") or "",
                    "currency": row.currency,
                    "impact": row.impact,
                    "event_time": row.event_time,
                    "forecast": row.forecast,
                    "previous": row.previous,
                }
            )
        return events

    async def get_latest_timesfm_forecast(
        self,
        symbol: str,
        timeframe: str = "H1",
        max_age_hours: float = 8.0,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve most recent cached TimesFM forecast quantiles for symbol."""
        return await self._run_read(
            session,
            lambda s: self._query_timesfm_forecast(s, symbol, timeframe, max_age_hours, as_of=as_of),
        )

    async def _query_timesfm_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        max_age_hours: float,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        cutoff_base = as_of if as_of is not None else clock.now()
        cutoff = cutoff_base - timedelta(hours=max_age_hours)
        stmt = (
            select(TimesFMForecast)
            .where(TimesFMForecast.symbol == symbol, TimesFMForecast.timeframe == timeframe)
            .where(TimesFMForecast.is_fallback.is_(False))
            .where(TimesFMForecast.generated_at >= cutoff)
        )
        if as_of is not None:
            stmt = stmt.where(TimesFMForecast.generated_at <= as_of)
        stmt = stmt.order_by(desc(TimesFMForecast.generated_at)).limit(1)
        res = await session.execute(stmt)
        rec = res.scalar_one_or_none()
        if rec and rec.quantiles_json:
            try:
                from monika.infrastructure.ml.timesfm.quantiles import extract_quantile_series

                parsed_q = json.loads(rec.quantiles_json)
                sota_meta: Optional[Dict[str, Any]] = None
                if isinstance(parsed_q, dict):
                    raw_meta = parsed_q.get("_sota_meta")
                    if isinstance(raw_meta, dict):
                        sota_meta = raw_meta
                    quantiles: Any = extract_quantile_series(parsed_q) or {
                        k: v for k, v in parsed_q.items() if k != "_sota_meta"
                    }
                else:
                    quantiles = parsed_q
                raw_env = getattr(rec, "reachability_envelope", None)
                envelope = json.loads(raw_env) if isinstance(raw_env, str) and raw_env else []

                def _num_or(val: Any, default: float) -> float:
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        return float(val)
                    return default

                raw_exp = getattr(rec, "expected_range", None)
                raw_skew = getattr(rec, "quantile_skew", None)
                raw_vol = getattr(rec, "volatility_expansion_ratio", None)
                raw_horizon = getattr(rec, "horizon_steps", None)
                raw_backend = getattr(rec, "model_backend", None)
                out_dict: Dict[str, Any] = {
                    "id": getattr(rec, "id", None),
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "generated_at": getattr(rec, "generated_at", None),
                    "horizon_steps": int(raw_horizon) if isinstance(raw_horizon, int) else 24,
                    "quantiles": quantiles,
                    "expected_range": _num_or(raw_exp, 0.0),
                    "quantile_skew": _num_or(raw_skew, 0.0),
                    "volatility_expansion_ratio": _num_or(raw_vol, 1.0),
                    "reachability_envelope": envelope,
                    "model_backend": raw_backend if isinstance(raw_backend, str) else "neural_timesfm_3.0",
                    "is_fallback": False,
                }
                if sota_meta is not None:
                    out_dict["sota_meta"] = sota_meta
                return out_dict
            except ValueError, TypeError:
                return None
        return None

    async def get_recent_stop_losses(
        self,
        symbol: str,
        window_minutes: int = 60,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
        is_paper: Optional[bool] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        """Count realized stop-loss hits in window_minutes up to as_of."""
        return await self._run_read(
            session,
            lambda s: self._query_recent_stop_losses(
                s,
                symbol=symbol,
                window_minutes=window_minutes,
                as_of=as_of,
                is_paper=is_paper,
                source_strategy_id=source_strategy_id,
            ),
        )

    async def _query_recent_stop_losses(
        self,
        session: AsyncSession,
        symbol: str,
        window_minutes: int,
        as_of: Optional[datetime] = None,
        is_paper: Optional[bool] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        now = as_of or clock.now()
        cutoff = now - timedelta(minutes=window_minutes)
        sym_clean = symbol.upper().strip()
        total = 0

        if is_paper is not True:
            live_stmt = (
                select(func.count(TradeOutcome.id))
                .where(TradeOutcome.symbol == sym_clean)
                .where(TradeOutcome.closed_at >= cutoff)
                .where(TradeOutcome.closed_at <= now)
                .where(TradeOutcome.exit_reason.ilike("%sl%"))
            )
            if source_strategy_id and hasattr(TradeOutcome, "source_strategy_id"):
                live_stmt = live_stmt.where(TradeOutcome.source_strategy_id == source_strategy_id)
            total += int((await session.execute(live_stmt)).scalar() or 0)

        if is_paper is not False:
            paper_stmt = (
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.symbol == sym_clean)
                .where(PaperTradeRecord.closed_at >= cutoff)
                .where(PaperTradeRecord.closed_at <= now)
                .where(PaperTradeRecord.exit_reason.ilike("%sl%"))
            )
            if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
                paper_stmt = paper_stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
            total += int((await session.execute(paper_stmt)).scalar() or 0)

        return total

    async def get_latest_stop_loss_hit(
        self,
        symbol: str,
        cutoff: datetime,
        as_of: Optional[datetime] = None,
        is_paper: Optional[bool] = None,
        source_strategy_id: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> Optional[datetime]:
        """Return most recent closed_at timestamp of an sl_hit outcome after cutoff."""
        return await self._run_read(
            session,
            lambda s: self._query_latest_stop_loss_hit(
                s,
                symbol=symbol,
                cutoff=cutoff,
                as_of=as_of,
                is_paper=is_paper,
                source_strategy_id=source_strategy_id,
            ),
        )

    async def _query_latest_stop_loss_hit(
        self,
        session: AsyncSession,
        symbol: str,
        cutoff: datetime,
        as_of: Optional[datetime] = None,
        is_paper: Optional[bool] = None,
        source_strategy_id: Optional[str] = None,
    ) -> Optional[datetime]:
        if is_paper is not True:
            outcome_stmt = (
                select(TradeOutcome.closed_at)
                .where(TradeOutcome.symbol == symbol)
                .where(TradeOutcome.exit_reason == "sl_hit")
                .where(TradeOutcome.closed_at >= cutoff)
            )
            if as_of is not None:
                outcome_stmt = outcome_stmt.where(TradeOutcome.closed_at <= as_of)
            if source_strategy_id and hasattr(TradeOutcome, "source_strategy_id"):
                outcome_stmt = outcome_stmt.where(TradeOutcome.source_strategy_id == source_strategy_id)
            row = (
                await session.execute(outcome_stmt.order_by(desc(TradeOutcome.closed_at)).limit(1))
            ).scalar_one_or_none()
            if row is not None:
                return row

        if is_paper is not False:
            paper_stmt = (
                select(PaperTradeRecord.closed_at)
                .where(PaperTradeRecord.symbol == symbol)
                .where(PaperTradeRecord.exit_reason == "sl_hit")
                .where(PaperTradeRecord.closed_at >= cutoff)
            )
            if as_of is not None:
                paper_stmt = paper_stmt.where(PaperTradeRecord.closed_at <= as_of)
            if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
                paper_stmt = paper_stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
            row = (
                await session.execute(paper_stmt.order_by(desc(PaperTradeRecord.closed_at)).limit(1))
            ).scalar_one_or_none()
            if row is not None:
                return row

        return None

    async def get_symbol_closes(
        self,
        symbols: List[str],
        timeframe: str = "H1",
        limit: int = 100,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[float]]:
        """Batch-fetch closing prices per symbol using a single SQL window query."""
        return await self._run_read(
            session,
            lambda s: self._query_symbol_closes(s, symbols, timeframe, limit, as_of=as_of),
        )

    async def _query_symbol_closes(
        self,
        session: AsyncSession,
        symbols: List[str],
        timeframe: str,
        limit: int,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[float]]:
        if not symbols:
            return {}
        sym_map = {sym.upper().strip(): sym for sym in symbols if sym}
        clean_syms = list(sym_map.keys())
        if not clean_syms:
            return {}

        rn = (
            func.row_number()
            .over(
                partition_by=PriceOHLCV.symbol,
                order_by=desc(PriceOHLCV.timestamp),
            )
            .label("rn")
        )
        inner = select(
            PriceOHLCV.symbol.label("symbol"),
            PriceOHLCV.timestamp.label("timestamp"),
            PriceOHLCV.close.label("close"),
            rn,
        ).where(PriceOHLCV.symbol.in_(clean_syms), PriceOHLCV.timeframe == timeframe)
        if as_of is not None:
            inner = inner.where(PriceOHLCV.timestamp <= as_of)
        subq = inner.subquery()
        stmt = (
            select(subq.c.symbol, subq.c.close)
            .where(subq.c.rn <= limit)
            .order_by(subq.c.symbol.asc(), subq.c.timestamp.asc())
        )
        rows = (await session.execute(stmt)).all()
        grouped: Dict[str, List[float]] = {orig: [] for orig in symbols}
        for sym_val, close_val in rows:
            orig_key = sym_map.get(str(sym_val).upper().strip(), str(sym_val))
            grouped.setdefault(orig_key, []).append(float(close_val))
        return grouped

    async def get_macro_regime_inputs(
        self,
        eod_cutoff: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return latest DXY close, real 10Y yield, and nominal 10Y yield up to eod_cutoff."""
        return await self._run_read(session, lambda s: self._query_macro_regime_inputs(s, eod_cutoff))

    async def _query_macro_regime_inputs(self, session: AsyncSession, eod_cutoff: datetime) -> Dict[str, Any]:
        dxy_val: Optional[float] = None
        dxy_row = (
            await session.execute(
                select(DXYData).where(DXYData.date <= eod_cutoff).order_by(DXYData.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if dxy_row and getattr(dxy_row, "close", None) is not None:
            dxy_val = float(dxy_row.close)

        real_yield_val: Optional[float] = None
        nominal_yield_val: Optional[float] = None
        for tenor in ("10Y_REAL", "10Y"):
            yield_row = (
                await session.execute(
                    select(TreasuryYield)
                    .where(TreasuryYield.tenor == tenor, TreasuryYield.date <= eod_cutoff)
                    .order_by(TreasuryYield.date.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if yield_row and getattr(yield_row, "yield_percent", None) is not None:
                val = float(yield_row.yield_percent)
                if tenor == "10Y_REAL":
                    real_yield_val = val
                    break
                nominal_yield_val = val
                break

        return {
            "dxy_val": dxy_val,
            "real_yield_val": real_yield_val,
            "nominal_yield_val": nominal_yield_val,
        }

    async def get_latest_vpin(
        self,
        symbol: str,
        as_of: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> Optional[float]:
        """Return latest VPIN value (or NaN if present and non-finite) or None if missing."""
        return await self._run_read(session, lambda s: self._query_latest_vpin(s, symbol, as_of))

    async def _query_latest_vpin(
        self,
        session: AsyncSession,
        symbol: str,
        as_of: Optional[datetime],
    ) -> Optional[float]:
        stmt = (
            select(TechnicalIndicator)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.indicator_name == "ORDER_FLOW_SNAPSHOT")
        )
        if as_of is not None:
            stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
        row = (await session.execute(stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1))).scalar_one_or_none()
        if row and row.value_json:
            data = json.loads(row.value_json)
            raw_vpin = data.get("vpin")
            if raw_vpin is not None:
                return float(raw_vpin)
        return None

    async def get_daily_ohlcv_volumes(
        self,
        symbol: str,
        since: datetime,
        limit: int = 20,
        as_of: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> List[float]:
        """Return recent daily OHLCV volumes for ADV liquidity validation."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_ohlcv_volumes(s, symbol, since, limit, as_of),
        )

    async def _query_daily_ohlcv_volumes(
        self,
        session: AsyncSession,
        symbol: str,
        since: datetime,
        limit: int,
        as_of: Optional[datetime],
    ) -> List[float]:
        stmt = (
            select(PriceOHLCV.volume)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe.in_(["D1", "D", "1D"]))
            .where(PriceOHLCV.timestamp >= since)
        )
        if as_of is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= as_of)
        rows = (await session.execute(stmt.order_by(PriceOHLCV.timestamp.desc()).limit(limit))).scalars().all()
        vols: List[float] = []
        for v in rows:
            fv = float(v)
            if math.isfinite(fv) and fv >= 0:
                vols.append(fv)
        return vols

    async def get_economic_calendar_status(
        self,
        currencies: List[str],
        now: datetime,
        window_minutes: int,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return calendar freshness metadata, user blacklists, and events inside check window."""
        return await self._run_read(
            session,
            lambda s: self._query_economic_calendar_status(s, currencies, now, window_minutes),
        )

    async def _query_economic_calendar_status(
        self,
        session: AsyncSession,
        currencies: List[str],
        now: datetime,
        window_minutes: int,
    ) -> Dict[str, Any]:
        window = timedelta(minutes=window_minutes)
        from monika.infrastructure.database.safe_ops import isolated_savepoint

        latest_calendar_fetch: Optional[datetime] = None
        try:
            async with isolated_savepoint(session):
                latest_fetch_cfg = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
                ).scalar_one_or_none()
            if latest_fetch_cfg and latest_fetch_cfg.value:
                latest_calendar_fetch = _as_utc(datetime.fromisoformat(latest_fetch_cfg.value))
        except Exception as e:
            logger.debug(f"Could not read last_calendar_fetch_at from SystemConfig: {e}")

        if latest_calendar_fetch is None:
            max_fetched = (
                await session.execute(
                    select(func.max(EconomicCalendar.fetched_at))
                    .where(EconomicCalendar.fetched_at <= now)
                    .where(func.upper(EconomicCalendar.currency) != "EQ_EARN")
                )
            ).scalar_one_or_none()
            if max_fetched is not None:
                latest_calendar_fetch = _as_utc(max_fetched)

        total_events = int(
            (
                await session.execute(
                    select(func.count(EconomicCalendar.id))
                    .where(EconomicCalendar.fetched_at <= now)
                    .where(func.upper(EconomicCalendar.currency) != "EQ_EARN")
                )
            ).scalar_one_or_none()
            or 0
        )

        if total_events == 0 and latest_calendar_fetch is None:
            return {
                "latest_calendar_fetch": None,
                "total_events": 0,
                "has_future_coverage": False,
                "blacklisted_terms": [],
                "blacklist_events": [],
                "upcoming_high_impact": None,
            }

        future_coverage = (
            await session.execute(
                select(EconomicCalendar.id)
                .where(EconomicCalendar.event_time >= now - timedelta(hours=1))
                .where(EconomicCalendar.event_time <= now + timedelta(hours=12))
                .where(func.upper(EconomicCalendar.currency) != "EQ_EARN")
                .limit(1)
            )
        ).scalar_one_or_none()

        blacklisted_terms: List[str] = []
        blacklist_events: List[Dict[str, Any]] = []
        try:
            async with isolated_savepoint(session):
                blacklists = (
                    (
                        await session.execute(
                            select(UserPreference).where(
                                UserPreference.is_active.is_(True),
                                (UserPreference.category == "event_blacklist")
                                | (UserPreference.key == "event_blacklist"),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for pref in blacklists:
                    try:
                        data = json.loads(pref.value_json)
                        if isinstance(data, list):
                            blacklisted_terms.extend([str(x).upper() for x in data])
                        elif isinstance(data, str):
                            blacklisted_terms.append(data.upper())
                    except Exception:
                        if pref.value_json:
                            blacklisted_terms.append(str(pref.value_json).upper())

                if blacklisted_terms and currencies:
                    rows = (
                        (
                            await session.execute(
                                select(EconomicCalendar)
                                .where(EconomicCalendar.currency.in_(currencies))
                                .where(EconomicCalendar.event_time >= now - window)
                                .where(EconomicCalendar.event_time <= now + window)
                            )
                        )
                        .scalars()
                        .all()
                    )
                    for ev in rows:
                        if ev.event_time is not None:
                            blacklist_events.append(
                                {
                                    "event_name": ev.event_name or "",
                                    "currency": ev.currency,
                                    "event_time": _as_utc(ev.event_time),
                                }
                            )
        except Exception as e:
            logger.debug(f"[RiskRepository] UserPreference blacklist check error: {e}")

        upcoming_dict: Optional[Dict[str, Any]] = None
        if currencies:
            upcoming = (
                await session.execute(
                    select(EconomicCalendar)
                    .where(EconomicCalendar.impact.in_(["high", "High", "HIGH"]))
                    .where(EconomicCalendar.currency.in_(currencies))
                    .where(EconomicCalendar.event_time >= now - window)
                    .where(EconomicCalendar.event_time <= now + window)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if upcoming is not None and upcoming.event_time is not None:
                upcoming_dict = {
                    "event_name": getattr(upcoming, "event_name", None) or getattr(upcoming, "title", "") or "",
                    "currency": upcoming.currency,
                    "impact": upcoming.impact,
                    "event_time": _as_utc(upcoming.event_time),
                }

        return {
            "latest_calendar_fetch": latest_calendar_fetch,
            "total_events": total_events,
            "has_future_coverage": future_coverage is not None,
            "blacklisted_terms": blacklisted_terms,
            "blacklist_events": blacklist_events,
            "upcoming_high_impact": upcoming_dict,
        }

    async def get_series_points(
        self,
        symbol: str,
        timeframe: str = "H1",
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
        descending: bool = False,
        series_kind: str = "ohlcv",
        session: Optional[Any] = None,
    ) -> List[Tuple[datetime, float]]:
        """Return (timestamp, value) series points from OHLCV, DXYData, or TreasuryYield."""
        return await self._run_read(
            session,
            lambda s: self._query_series_points(
                s,
                symbol=symbol,
                timeframe=timeframe,
                start_time=start_time,
                end_time=end_time,
                limit=limit,
                descending=descending,
                series_kind=series_kind,
            ),
        )

    async def _query_series_points(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        start_time: Optional[datetime],
        end_time: Optional[datetime],
        limit: Optional[int],
        descending: bool,
        series_kind: str,
    ) -> List[Tuple[datetime, float]]:
        kind = series_kind.lower().strip()
        if kind == "dxy":
            stmt = select(DXYData.date, DXYData.close)
            if start_time is not None:
                stmt = stmt.where(DXYData.date >= start_time)
            if end_time is not None:
                stmt = stmt.where(DXYData.date <= end_time)
            stmt = stmt.order_by(DXYData.date.desc() if descending else DXYData.date.asc())
        elif kind == "yield":
            stmt = select(TreasuryYield.date, TreasuryYield.yield_percent).where(TreasuryYield.tenor == symbol)
            if start_time is not None:
                stmt = stmt.where(TreasuryYield.date >= start_time)
            if end_time is not None:
                stmt = stmt.where(TreasuryYield.date <= end_time)
            stmt = stmt.order_by(TreasuryYield.date.desc() if descending else TreasuryYield.date.asc())
        else:
            stmt = select(PriceOHLCV.timestamp, PriceOHLCV.close).where(
                PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe
            )
            if start_time is not None:
                stmt = stmt.where(PriceOHLCV.timestamp >= start_time)
            if end_time is not None:
                stmt = stmt.where(PriceOHLCV.timestamp <= end_time)
            stmt = stmt.order_by(PriceOHLCV.timestamp.desc() if descending else PriceOHLCV.timestamp.asc())

        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).all()
        return [(ts, float(val)) for ts, val in rows if ts is not None and val is not None]

    async def get_latest_vix_record(
        self,
        as_of: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return latest VIX close and timestamp on or before as_of."""
        return await self._run_read(session, lambda s: self._query_latest_vix_record(s, as_of))

    async def _query_latest_vix_record(
        self,
        session: AsyncSession,
        as_of: Optional[datetime],
    ) -> Optional[Dict[str, Any]]:
        stmt = select(VIXData)
        if as_of is not None:
            stmt = stmt.where(VIXData.date <= as_of)
        vix_row = (await session.execute(stmt.order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        if vix_row is None:
            return None
        return {"close": getattr(vix_row, "close", None), "date": getattr(vix_row, "date", None)}


_RiskMarketContextMixin = _RiskMarketContextComponent
