# ==============================================================================
# File: infrastructure/database/repositories/risk_repository.py
# ==============================================================================

"""
SQLAlchemy Risk Repository.

Implements RiskRepositoryPort (and RiskDataProviderProtocol) by isolating all
SQL queries and read/write session management from pure domain risk logic.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, TypeVar

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.entities.order_status import OrderStatus
from monika.domain.market.session_info import get_trading_day_start
from monika.domain.ports import RiskRepositoryPort
from monika.infrastructure.database.db import get_read_session, get_write_session
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    EconomicCalendar,
    EquityDrawdownSnapshot,
    Order,
    OrderLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SystemConfig,
    TechnicalIndicator,
    TimesFMForecast,
    TradeOutcome,
    TreasuryYield,
    UserPreference,
    VIXData,
)

logger = logging.getLogger("TradingAgent.RiskRepository")

_T = TypeVar("_T")

_ACTIVE_ORDER_STATUSES = (
    OrderStatus.ACCEPTED,
    OrderStatus.SUBMITTED,
    OrderStatus.INTENT_COMMITTED,
    OrderStatus.PARTIALLY_FILLED,
)


def _as_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes to UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class SqlAlchemyRiskRepository(RiskRepositoryPort):
    """Concrete SQLAlchemy repository fulfilling RiskRepositoryPort."""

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
        """Execute a read query on a caller-provided session or an isolated read-only session."""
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
        """Execute a write mutation on a caller-provided session or an exclusive write session."""
        sess: Optional[AsyncSession] = session or self.session
        if sess is not None:
            return await fn(sess)
        async with get_write_session() as write_session:
            return await fn(write_session)

    async def get_open_positions(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return list of active open positions as standardized dictionaries."""
        return await self._run_read(session, lambda s: self._query_open_positions(s, is_paper))

    async def _query_open_positions(
        self,
        session: AsyncSession,
        is_paper: bool,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if is_paper:
            stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "open")
            res = await session.execute(stmt)
            for rec in res.scalars().all():
                results.append(
                    {
                        "id": rec.id,
                        "symbol": rec.symbol,
                        "direction": rec.direction,
                        "lots": float(rec.requested_lot) if rec.requested_lot is not None else 0.0,
                        "entry_price": float(rec.entry_price or 0.0),
                        "stop_loss": float(rec.stop_loss or 0.0) if rec.stop_loss else None,
                        "take_profit": float(rec.take_profit or 0.0) if rec.take_profit else None,
                        "is_paper": True,
                    }
                )
        else:
            stmt = select(Position).where(Position.status == "open", Position.is_paper.is_(False))
            res = await session.execute(stmt)
            for pos in res.scalars().all():
                ticket = pos.mt5_ticket or pos.id
                results.append(
                    {
                        "id": ticket,
                        "ticket": ticket,
                        "symbol": pos.symbol,
                        "direction": str(pos.direction).upper(),
                        "lots": float(pos.volume or 0.0),
                        "entry_price": float(pos.entry_price or 0.0),
                        "stop_loss": float(pos.sl or 0.0) if pos.sl else None,
                        "take_profit": float(pos.tp or 0.0) if pos.tp else None,
                        "is_paper": False,
                    }
                )
        return results

    async def get_open_exposure_positions(
        self,
        is_paper: Optional[bool] = None,
        exclude_order_id: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return all open Position, PaperTradeRecord, and in-flight Order exposures."""
        return await self._run_read(
            session,
            lambda s: self._query_open_exposure_positions(s, is_paper, exclude_order_id),
        )

    async def _query_open_exposure_positions(
        self,
        session: AsyncSession,
        is_paper: Optional[bool],
        exclude_order_id: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        positions_list: List[Dict[str, Any]] = []
        seen_order_ids: set[Any] = set()

        def _pos_dict(p: Position, *, paper_flag: bool) -> Dict[str, Any]:
            vol = getattr(p, "volume", None)
            return {
                "id": p.id,
                "order_id": getattr(p, "order_id", None),
                "symbol": p.symbol,
                "direction": p.direction,
                "volume": vol,
                "lots": vol,
                "entry_price": getattr(p, "entry_price", None),
                "sl": getattr(p, "sl", None),
                "stop_loss": getattr(p, "sl", None),
                "source_strategy_id": getattr(p, "source_strategy_id", None),
                "decision_source": getattr(p, "decision_source", None),
                "is_paper": paper_flag,
            }

        if is_paper is None:
            res = await session.execute(select(Position).where(Position.status == "open"))
            for p in res.scalars().all():
                positions_list.append(_pos_dict(p, paper_flag=bool(getattr(p, "is_paper", False))))
            return positions_list
        if is_paper:
            seen_analysis_keys: set[tuple[str, int]] = set()
            p_res = await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))
            for p in p_res.scalars().all():
                aid = getattr(p, "analysis_id", None)
                if aid is not None:
                    seen_analysis_keys.add((str(p.symbol or "").upper(), int(aid)))
                positions_list.append(
                    {
                        "id": p.id,
                        "analysis_id": aid,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "volume": getattr(p, "requested_lot", None),
                        "lots": getattr(p, "requested_lot", None),
                        "requested_lot": getattr(p, "requested_lot", None),
                        "risk_pct": getattr(p, "risk_pct", None),
                        "initial_risk_pct": getattr(p, "initial_risk_pct", None),
                        "entry_price": getattr(p, "entry_price", None),
                        "sl": getattr(p, "stop_loss", None),
                        "stop_loss": getattr(p, "stop_loss", None),
                        "source_strategy_id": getattr(p, "source_strategy_id", None),
                        "decision_source": getattr(p, "decision_source", None),
                        "is_paper": True,
                    }
                )
            pos_res = await session.execute(
                select(Position).where(Position.status == "open", Position.is_paper.is_(True))
            )
            for p in pos_res.scalars().all():
                oid = getattr(p, "order_id", None)
                if oid is not None:
                    seen_order_ids.add(oid)
                pos_aid = getattr(p, "analysis_id", None)
                if pos_aid is not None and (str(p.symbol or "").upper(), int(pos_aid)) in seen_analysis_keys:
                    continue
                positions_list.append(_pos_dict(p, paper_flag=True))
        else:
            pos_res = await session.execute(
                select(Position).where(Position.status == "open", Position.is_paper.is_(False))
            )
            for p in pos_res.scalars().all():
                oid = getattr(p, "order_id", None)
                if oid is not None:
                    seen_order_ids.add(oid)
                positions_list.append(_pos_dict(p, paper_flag=False))

        ord_stmt = select(Order).where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        if hasattr(Order, "is_paper"):
            ord_stmt = ord_stmt.where(Order.is_paper == is_paper)
        if exclude_order_id is not None and hasattr(Order, "id"):
            ord_stmt = ord_stmt.where(Order.id != exclude_order_id)
        ord_res = await session.execute(ord_stmt)
        for o in ord_res.scalars().all():
            if exclude_order_id is not None and o.id == exclude_order_id:
                continue
            if o.id in seen_order_ids:
                continue
            vol = getattr(o, "requested_volume", None)
            positions_list.append(
                {
                    "id": o.id,
                    "symbol": o.symbol,
                    "direction": o.direction,
                    "volume": vol,
                    "lots": vol,
                    "entry_price": getattr(o, "requested_price", None),
                    "is_pending": True,
                }
            )
        return positions_list

    async def get_account_equity_and_balance(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> Tuple[float, float]:
        """Return (equity, balance) in USD."""
        return await self._run_read(session, lambda s: self._query_account_equity_and_balance(s, is_paper))

    async def _query_account_equity_and_balance(
        self,
        session: AsyncSession,
        is_paper: bool,
    ) -> Tuple[float, float]:
        if is_paper:
            trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
            paper_cfg = (
                trading_cfg.get("paper_trading", {})
                or (self.settings.get("paper_trading", {}) if isinstance(self.settings, dict) else {})
                or {}
            )
            paper_initial = float(paper_cfg.get("initial_balance", 10000.0))
            stmt = select(func.sum(PaperTradeRecord.pnl_pct)).where(PaperTradeRecord.status == "closed")
            res = await session.execute(stmt)
            total_pnl_pct = float(res.scalar() or 0.0)
            balance = paper_initial * (1.0 + total_pnl_pct / 100.0)
            return balance, balance

        stmt = select(EquityDrawdownSnapshot).order_by(desc(EquityDrawdownSnapshot.timestamp)).limit(1)
        res = await session.execute(stmt)
        acc = res.scalar_one_or_none()
        if acc:
            return float(acc.equity or 0.0), float(acc.balance or 0.0)

        return 0.0, 0.0

    async def get_daily_trades_count(
        self,
        symbol: Optional[str] = None,
        is_paper: bool = False,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> int:
        """Return count of filled/executed trades within the current NY trading day."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_trades_count(s, symbol, is_paper, as_of=as_of),
        )

    async def _query_daily_trades_count(
        self,
        session: AsyncSession,
        symbol: Optional[str],
        is_paper: bool,
        as_of: Optional[datetime] = None,
    ) -> int:
        now = as_of or clock.now()
        today_start = get_trading_day_start(self.settings, now)
        today_end = today_start + timedelta(days=1)

        if is_paper:
            stmt = (
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.opened_at >= today_start)
                .where(PaperTradeRecord.opened_at < today_end)
                .where(PaperTradeRecord.is_pending_fill.is_(False))
            )
            if symbol:
                stmt = stmt.where(PaperTradeRecord.symbol == symbol.upper().strip())
        else:
            stmt = (
                select(func.count(Order.id)).where(Order.created_at >= today_start).where(Order.created_at < today_end)
            )
            if hasattr(Order, "is_paper"):
                stmt = stmt.where(Order.is_paper.is_(False))
            if symbol:
                stmt = stmt.where(Order.symbol == symbol.upper().strip())

        res = await session.execute(stmt)
        return int(res.scalar() or 0)

    async def count_daily_positions_and_paper_trades(
        self,
        today_start: datetime,
        today_end: datetime,
        session: Optional[Any] = None,
    ) -> Tuple[int, int]:
        """Return (live_positions_today, filled_paper_trades_today) for trading day window."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_positions_and_paper(s, today_start, today_end),
        )

    async def _query_daily_positions_and_paper(
        self,
        session: AsyncSession,
        today_start: datetime,
        today_end: datetime,
    ) -> Tuple[int, int]:
        live_today = (
            await session.execute(
                select(func.count(Position.id))
                .where(Position.opened_at >= today_start)
                .where(Position.opened_at < today_end)
                .where(Position.is_paper.is_(False))
            )
        ).scalar_one_or_none() or 0
        paper_today = (
            await session.execute(
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.opened_at >= today_start)
                .where(PaperTradeRecord.opened_at < today_end)
                .where(PaperTradeRecord.is_pending_fill.is_(False))
            )
        ).scalar_one_or_none() or 0
        return int(live_today), int(paper_today)

    async def get_recent_drawdown(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> float:
        """Calculate intraday drawdown percentage relative to peak equity."""
        equity, balance = await self.get_account_equity_and_balance(is_paper=is_paper, session=session)
        if balance <= 0.0:
            return 0.0
        if equity >= balance:
            return 0.0
        return (balance - equity) / balance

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

    async def get_system_config_value(
        self,
        key: str,
        default: Any = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Retrieve configuration parameter from SystemConfig."""
        return await self._run_read(session, lambda s: self._query_sys_config(s, key, default))

    async def _query_sys_config(self, session: AsyncSession, key: str, default: Any) -> Any:
        stmt = select(SystemConfig).where(SystemConfig.key == key)
        res = await session.execute(stmt)
        cfg = res.scalar_one_or_none()
        if cfg and cfg.value is not None:
            return cfg.value
        return default

    async def get_user_preference(
        self,
        key: str,
        default: Any = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Retrieve user preference from UserPreference table."""
        return await self._run_read(session, lambda s: self._query_user_preference(s, key, default))

    async def _query_user_preference(self, session: AsyncSession, key: str, default: Any) -> Any:
        stmt = select(UserPreference).where(UserPreference.key == key)
        res = await session.execute(stmt)
        pref = res.scalar_one_or_none()
        if pref and pref.value_json is not None:
            return pref.value_json
        return default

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

    async def get_loss_streak(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
        symbol: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        """Calculate consecutive realized loss streak respecting as_of, symbol, and strategy slot."""
        return await self._run_read(
            session,
            lambda s: self._query_loss_streak(
                s,
                is_paper=is_paper,
                as_of=as_of,
                symbol=symbol,
                source_strategy_id=source_strategy_id,
            ),
        )

    async def _query_loss_streak(
        self,
        session: AsyncSession,
        is_paper: bool,
        as_of: Optional[datetime] = None,
        symbol: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        if is_paper:
            stmt = select(PaperTradeRecord.pnl_pct, PaperTradeRecord.exit_reason).where(
                PaperTradeRecord.status == "closed"
            )
            if symbol:
                stmt = stmt.where(PaperTradeRecord.symbol == symbol.upper().strip())
            if as_of is not None:
                stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
            if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
                if source_strategy_id == AI_DISCRETIONARY_SLOT:
                    stmt = stmt.where(
                        or_(
                            PaperTradeRecord.source_strategy_id == AI_DISCRETIONARY_SLOT,
                            PaperTradeRecord.source_strategy_id.is_(None),
                        )
                    )
                else:
                    stmt = stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
            stmt = stmt.order_by(desc(PaperTradeRecord.closed_at)).limit(20)
            rows = (await session.execute(stmt)).all()
            streak = 0
            for pnl, exit_reason in rows:
                if (pnl is not None and float(pnl) < 0.0) or exit_reason == "sl_hit":
                    streak += 1
                else:
                    break
            return streak

        stmt = select(TradeOutcome.pnl_usd, TradeOutcome.exit_reason)
        if symbol:
            stmt = stmt.where(TradeOutcome.symbol == symbol.upper().strip())
        if as_of is not None:
            stmt = stmt.where(TradeOutcome.closed_at <= as_of)
        if source_strategy_id and hasattr(TradeOutcome, "source_strategy_id"):
            stmt = stmt.where(TradeOutcome.source_strategy_id == source_strategy_id)
        stmt = stmt.order_by(desc(TradeOutcome.closed_at)).limit(20)
        rows = (await session.execute(stmt)).all()
        streak = 0
        for pnl, exit_reason in rows:
            if (pnl is not None and float(pnl) < 0.0) or exit_reason == "sl_hit":
                streak += 1
            else:
                break
        return streak

    async def count_recent_closed_losses(
        self,
        symbol: str,
        cutoff: datetime,
        max_consecutive: int,
        source_strategy_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> int:
        """Count leading consecutive realized losses or sl_hit outcomes since cutoff."""
        return await self._run_read(
            session,
            lambda s: self._query_recent_closed_losses(
                s,
                symbol=symbol,
                cutoff=cutoff,
                max_consecutive=max_consecutive,
                source_strategy_id=source_strategy_id,
                as_of=as_of,
            ),
        )

    async def _query_recent_closed_losses(
        self,
        session: AsyncSession,
        symbol: str,
        cutoff: datetime,
        max_consecutive: int,
        source_strategy_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> int:
        stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.symbol == symbol)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.closed_at >= cutoff)
        )
        if as_of is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
        if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
            if source_strategy_id == AI_DISCRETIONARY_SLOT:
                stmt = stmt.where(
                    or_(
                        PaperTradeRecord.source_strategy_id == AI_DISCRETIONARY_SLOT,
                        PaperTradeRecord.source_strategy_id.is_(None),
                    )
                )
            else:
                stmt = stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
        recent = (
            (await session.execute(stmt.order_by(PaperTradeRecord.closed_at.desc()).limit(max_consecutive + 1)))
            .scalars()
            .all()
        )
        consecutive = 0
        for trade in recent:
            if (trade.pnl_pct is not None and trade.pnl_pct < 0) or trade.exit_reason == "sl_hit":
                consecutive += 1
            else:
                break
        return consecutive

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
            .where(TimesFMForecast.generated_at >= cutoff)
        )
        if as_of is not None:
            stmt = stmt.where(TimesFMForecast.generated_at <= as_of)
        stmt = stmt.order_by(desc(TimesFMForecast.generated_at)).limit(1)
        res = await session.execute(stmt)
        rec = res.scalar_one_or_none()
        if rec and rec.quantiles_json:
            try:
                return json.loads(rec.quantiles_json)
            except ValueError:
                return None
        return None

    async def get_latest_risk_state(
        self,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve latest recorded RiskState row as a dictionary."""
        return await self._run_read(session, self._query_risk_state)

    async def _query_risk_state(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
        res = await session.execute(stmt)
        st = res.scalar_one_or_none()
        if not st:
            return None
        return {
            "id": getattr(st, "id", None),
            "date": getattr(st, "date", None),
            "daily_pnl": float(getattr(st, "daily_pnl", 0.0) or 0.0),
            "current_drawdown": float(getattr(st, "current_drawdown", 0.0) or 0.0),
            "starting_equity": getattr(st, "starting_equity", None),
            "trading_paused": getattr(st, "trading_paused", False),
            "daily_drawdown_pct": getattr(st, "daily_drawdown_pct", None),
            "reason": getattr(st, "reason", None),
            "unpause_at": getattr(st, "unpause_at", None),
        }

    async def record_risk_state(
        self,
        payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        """Persist or update current daily RiskState metrics."""
        await self._run_write(session, lambda s: self._insert_or_update_risk_state(s, payload))

    async def _insert_or_update_risk_state(
        self,
        session: AsyncSession,
        payload: Dict[str, Any],
    ) -> None:
        now_date = payload.get("date") or clock.now()
        stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
        res = await session.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing:
            for k, v in payload.items():
                if hasattr(existing, k) and k != "id":
                    setattr(existing, k, v)
        else:
            state = RiskState(
                date=now_date,
                **{k: v for k, v in payload.items() if hasattr(RiskState, k) and k not in ("id", "date")},
            )
            session.add(state)
        await session.flush()

    async def set_system_config_value(
        self,
        key: str,
        value: Any,
        session: Optional[Any] = None,
    ) -> None:
        """Update or insert a dynamic configuration value."""
        await self._run_write(session, lambda s: self._set_sys_config(s, key, value))

    async def _set_sys_config(self, session: AsyncSession, key: str, value: Any) -> None:
        await SystemConfig.upsert(
            session,
            key=key,
            value=str(value) if value is not None else None,
        )
        await session.flush()

    async def get_conflicting_order(
        self,
        symbol: str,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve any pending or submitted order for symbol to prevent double submission."""
        return await self._run_read(session, lambda s: self._query_conflicting_order(s, symbol, is_paper))

    async def _query_conflicting_order(
        self,
        session: AsyncSession,
        symbol: str,
        is_paper: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        stmt = (
            select(Order).where(Order.symbol == symbol.upper().strip()).where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        )
        if is_paper is not None and hasattr(Order, "is_paper"):
            stmt = stmt.where(Order.is_paper == is_paper)
        res = await session.execute(stmt.limit(1))
        ord_row = res.scalar_one_or_none()
        if not ord_row:
            return None
        return {
            "id": ord_row.id,
            "symbol": ord_row.symbol,
            "status": ord_row.status.value if hasattr(ord_row.status, "value") else str(ord_row.status),
            "direction": ord_row.direction,
            "volume": float(ord_row.requested_volume),
            "source_strategy_id": getattr(ord_row, "source_strategy_id", None),
            "decision_source": getattr(ord_row, "decision_source", None),
        }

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
            if close_val is not None:
                grouped.setdefault(orig_key, []).append(float(close_val))
        return grouped

    async def get_pause_and_kill_status(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return SystemConfig pause/kill flags and latest RiskState row since today_start."""
        return await self._run_read(session, lambda s: self._query_pause_and_kill_status(s, today_start))

    async def _query_pause_and_kill_status(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        cfgs = (
            (
                await session.execute(
                    select(SystemConfig).where(
                        SystemConfig.key.in_(
                            ["manual_trading_paused", "system_paused", "kill_switch", "system_kill_switch"]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        pause_configs = [{"key": c.key, "value": c.value} for c in cfgs if c is not None]
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(desc(RiskState.date)).limit(1)
            )
        ).scalar_one_or_none()
        state_dict = None
        if state is not None:
            state_dict = {
                "id": getattr(state, "id", None),
                "trading_paused": bool(getattr(state, "trading_paused", False)),
                "unpause_at": getattr(state, "unpause_at", None),
                "reason": getattr(state, "reason", None),
            }
        return {"pause_configs": pause_configs, "risk_state": state_dict}

    async def record_auto_unpause(
        self,
        risk_state_id: Optional[int] = None,
        clear_manual_pause_cfg: bool = False,
        clear_trading_paused_cfg: bool = False,
        session: Optional[Any] = None,
    ) -> None:
        """Persist expiration cleanup for timed trading pauses outside RiskGate.evaluate()."""
        await self._run_write(
            session,
            lambda s: self._write_auto_unpause(
                s,
                risk_state_id=risk_state_id,
                clear_manual_pause_cfg=clear_manual_pause_cfg,
                clear_trading_paused_cfg=clear_trading_paused_cfg,
            ),
        )

    async def _write_auto_unpause(
        self,
        session: AsyncSession,
        risk_state_id: Optional[int],
        clear_manual_pause_cfg: bool,
        clear_trading_paused_cfg: bool,
    ) -> None:
        if risk_state_id is not None:
            state = (await session.execute(select(RiskState).where(RiskState.id == risk_state_id))).scalar_one_or_none()
            if state is not None:
                state.trading_paused = False
                state.unpause_at = None
                state.reason = None
        keys_to_clear: List[str] = []
        if clear_manual_pause_cfg:
            keys_to_clear.append("manual_trading_paused")
        if clear_trading_paused_cfg:
            keys_to_clear.append("trading_paused")
        if keys_to_clear:
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(keys_to_clear)))).scalars().all()
            )
            for cfg in cfgs:
                cfg.value = "false"
        await session.flush()

    async def set_trading_paused(
        self,
        paused: bool,
        reason: Optional[str] = None,
        duration_hours: Optional[float] = None,
        today_start: Optional[datetime] = None,
        clear_keys: tuple[str, ...] = (),
        session: Optional[Any] = None,
    ) -> None:
        """Persist manual pause or resume state across RiskState and SystemConfig."""
        await self._run_write(
            session,
            lambda s: self._write_trading_paused(
                s,
                paused=paused,
                reason=reason,
                duration_hours=duration_hours,
                today_start=today_start,
                clear_keys=clear_keys,
            ),
        )

    async def _write_trading_paused(
        self,
        session: AsyncSession,
        paused: bool,
        reason: Optional[str],
        duration_hours: Optional[float],
        today_start: Optional[datetime],
        clear_keys: tuple[str, ...],
    ) -> None:
        eff_today = today_start or get_trading_day_start(self.settings)
        state = (
            await session.execute(select(RiskState).where(RiskState.date >= eff_today).limit(1))
        ).scalar_one_or_none()
        now = clock.now()
        if paused:
            unpause_at = (now + timedelta(hours=duration_hours)) if duration_hours and duration_hours > 0 else None
            if state is None:
                state = RiskState(date=now, daily_pnl=0, current_drawdown=0)
                session.add(state)
            state.trading_paused = True
            state.reason = reason
            state.unpause_at = unpause_at
            cfg_val = f"true:{reason or ''}"
            if unpause_at is not None:
                cfg_val += f"|unpause_at:{unpause_at.isoformat()}"
            await self._set_sys_config(session, "manual_trading_paused", cfg_val)
        else:
            if state is not None:
                state.trading_paused = False
                state.reason = None
                state.unpause_at = None
            target_keys = clear_keys or ("manual_trading_paused", "trading_paused", "system_paused")
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(target_keys)))).scalars().all()
            )
            for cfg in cfgs:
                if cfg and cfg.value:
                    cfg.value = "false"
        await session.flush()

    async def get_active_exposure_snapshot(
        self,
        symbol: str,
        is_paper: Optional[bool] = None,
        pair_group_id: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return counts and row metadata for active pending orders, open paper trades, and open positions."""
        return await self._run_read(
            session,
            lambda s: self._query_active_exposure_snapshot(s, symbol, is_paper, pair_group_id),
        )

    async def _query_active_exposure_snapshot(
        self,
        session: AsyncSession,
        symbol: str,
        is_paper: Optional[bool],
        pair_group_id: Optional[str],
    ) -> Dict[str, Any]:
        if is_paper is True:
            open_count_stmt = select(func.count(PaperTradeRecord.id)).where(PaperTradeRecord.status == "open")
        elif is_paper is False:
            open_count_stmt = select(func.count(Position.id)).where(
                Position.status == "open",
                Position.is_paper.is_(False),
            )
        else:
            open_count_stmt = select(func.count(Position.id)).where(Position.status == "open")
        open_count = int((await session.execute(open_count_stmt)).scalar_one_or_none() or 0)

        order_count_stmt = select(func.count(Order.id)).where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        if is_paper is not None and hasattr(Order, "is_paper"):
            order_count_stmt = order_count_stmt.where(Order.is_paper == is_paper)
        pending_count = int((await session.execute(order_count_stmt)).scalar_one_or_none() or 0)

        pending_stmt = (
            select(Order.id, Order.source_strategy_id, Order.direction, Order.decision_source)
            .where(Order.symbol == symbol)
            .where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        )
        if is_paper is not None and hasattr(Order, "is_paper"):
            pending_stmt = pending_stmt.where(Order.is_paper == is_paper)
        pending_rows = [tuple(r) for r in (await session.execute(pending_stmt)).all()]

        paper_rows: List[Tuple[Any, ...]] = []
        if is_paper and not pair_group_id:
            p_res = await session.execute(
                select(
                    PaperTradeRecord.id,
                    PaperTradeRecord.source_strategy_id,
                    PaperTradeRecord.direction,
                    PaperTradeRecord.decision_source,
                )
                .where(PaperTradeRecord.symbol == symbol)
                .where(PaperTradeRecord.status == "open")
            )
            paper_rows = [tuple(r) for r in p_res.all()]

        outside_pair_conflict_id: Optional[Any] = None
        pair_group_count = 0
        if pair_group_id:
            conflict_stmt = (
                select(Position.id)
                .where(Position.symbol == symbol)
                .where(Position.status == "open")
                .where((Position.pair_group_id != pair_group_id) | (Position.pair_group_id.is_(None)))
            )
            if is_paper is not None:
                conflict_stmt = conflict_stmt.where(Position.is_paper == is_paper)
            outside_pair_conflict_id = (await session.execute(conflict_stmt.limit(1))).scalar_one_or_none()

            group_stmt = (
                select(func.count(Position.id))
                .where(Position.symbol == symbol)
                .where(Position.status == "open")
                .where(Position.pair_group_id == pair_group_id)
            )
            if is_paper is not None:
                group_stmt = group_stmt.where(Position.is_paper == is_paper)
            pair_group_count = int((await session.execute(group_stmt)).scalar_one_or_none() or 0)

        existing_stmt = (
            select(Position.id, Position.source_strategy_id, Position.direction, Position.decision_source)
            .where(Position.symbol == symbol)
            .where(Position.status == "open")
        )
        if is_paper is not None:
            existing_stmt = existing_stmt.where(Position.is_paper == is_paper)
        existing_rows = [tuple(r) for r in (await session.execute(existing_stmt)).all()]

        return {
            "open_count": open_count,
            "pending_count": pending_count,
            "pending_rows": pending_rows,
            "paper_rows": paper_rows,
            "outside_pair_conflict_id": outside_pair_conflict_id,
            "pair_group_count": pair_group_count,
            "existing_rows": existing_rows,
        }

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
            if v is not None:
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
        latest_calendar_fetch: Optional[datetime] = None
        try:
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
                    select(func.max(EconomicCalendar.fetched_at)).where(EconomicCalendar.fetched_at <= now)
                )
            ).scalar_one_or_none()
            if max_fetched is not None:
                latest_calendar_fetch = _as_utc(max_fetched)

        total_events = int(
            (
                await session.execute(select(func.count(EconomicCalendar.id)).where(EconomicCalendar.fetched_at <= now))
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
                .limit(1)
            )
        ).scalar_one_or_none()

        blacklisted_terms: List[str] = []
        blacklist_events: List[Dict[str, Any]] = []
        try:
            blacklists = (
                (
                    await session.execute(
                        select(UserPreference).where(
                            UserPreference.is_active.is_(True),
                            (UserPreference.category == "event_blacklist") | (UserPreference.key == "event_blacklist"),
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

    async def get_paper_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return closed weekly/daily paper trade records and open paper positions with latest prices/anchors."""
        return await self._run_read(
            session,
            lambda s: self._query_paper_drawdown_snapshot(s, week_start, today_start, now),
        )

    async def _query_paper_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        weekly_closed_rows = (
            (
                await session.execute(
                    select(PaperTradeRecord).where(
                        PaperTradeRecord.closed_at >= week_start,
                        PaperTradeRecord.closed_at <= now,
                        PaperTradeRecord.status == "closed",
                    )
                )
            )
            .scalars()
            .all()
        )
        today_closed_rows = (
            (
                await session.execute(
                    select(PaperTradeRecord).where(
                        PaperTradeRecord.status == "closed",
                        PaperTradeRecord.closed_at >= today_start,
                        PaperTradeRecord.closed_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
        open_papers = (
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.status == "open")
                    .where(PaperTradeRecord.is_pending_fill.is_(False))
                    .where(PaperTradeRecord.opened_at <= now)
                )
            )
            .scalars()
            .all()
        )

        def _serialize_closed(t: PaperTradeRecord) -> Dict[str, Any]:
            return {
                "id": t.id,
                "symbol": t.symbol,
                "pnl_pct": t.pnl_pct,
                "accounting_status": t.accounting_status,
            }

        open_symbols = {p.symbol for p in open_papers if getattr(p, "symbol", None)}
        latest_prices_by_sym: Dict[str, float] = {}
        if open_symbols:
            latest_ts_subq = (
                select(
                    PriceOHLCV.symbol.label("sym"),
                    PriceOHLCV.timeframe.label("tf"),
                    func.max(PriceOHLCV.timestamp).label("max_ts"),
                )
                .where(
                    PriceOHLCV.symbol.in_(open_symbols),
                    PriceOHLCV.timeframe.in_(("M15", "H1", "H4", "D1")),
                    PriceOHLCV.timestamp <= now,
                )
                .group_by(PriceOHLCV.symbol, PriceOHLCV.timeframe)
                .subquery()
            )
            price_rows = (
                await session.execute(
                    select(PriceOHLCV.symbol, PriceOHLCV.timeframe, PriceOHLCV.close).join(
                        latest_ts_subq,
                        (PriceOHLCV.symbol == latest_ts_subq.c.sym)
                        & (PriceOHLCV.timeframe == latest_ts_subq.c.tf)
                        & (PriceOHLCV.timestamp == latest_ts_subq.c.max_ts),
                    )
                )
            ).all()
            sym_tf_map: Dict[Tuple[str, str], float] = {}
            for row in price_rows:
                try:
                    sym, tf, close_val = row
                except TypeError, ValueError:
                    continue
                if isinstance(sym, str) and isinstance(tf, str) and close_val is not None:
                    sym_tf_map[(sym, tf)] = float(close_val)
            for sym in open_symbols:
                for tf_cand in ("M15", "H1", "H4", "D1"):
                    if (sym, tf_cand) in sym_tf_map:
                        latest_prices_by_sym[sym] = sym_tf_map[(sym, tf_cand)]
                        break

        missing_aids = {
            int(p.analysis_id) for p in open_papers if p.initial_stop_loss is None and p.analysis_id is not None
        }
        analysis_sl_by_id: Dict[int, float] = {}
        if missing_aids:
            sl_rows = (
                await session.execute(
                    select(AssetAnalysis.id, AssetAnalysis.stop_loss).where(AssetAnalysis.id.in_(missing_aids))
                )
            ).all()
            for row in sl_rows:
                try:
                    aid, sl_val = row
                except TypeError, ValueError:
                    continue
                if isinstance(aid, int) and sl_val is not None:
                    analysis_sl_by_id[aid] = float(sl_val)

        open_serialized: List[Dict[str, Any]] = []
        for paper in open_papers:
            last_price = latest_prices_by_sym.get(paper.symbol)
            anchor = paper.initial_stop_loss
            if anchor is None and paper.analysis_id is not None:
                anchor = analysis_sl_by_id.get(int(paper.analysis_id))

            open_serialized.append(
                {
                    "id": paper.id,
                    "symbol": paper.symbol,
                    "direction": paper.direction,
                    "entry_price": paper.entry_price,
                    "initial_stop_loss": anchor,
                    "initial_risk_pct": paper.initial_risk_pct,
                    "risk_pct": paper.risk_pct,
                    "last_db_price": last_price,
                }
            )

        return {
            "weekly_closed": [_serialize_closed(t) for t in weekly_closed_rows],
            "today_closed": [_serialize_closed(t) for t in today_closed_rows],
            "open_papers": open_serialized,
        }

    async def get_live_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return closed weekly live TradeOutcomes and current trading-day RiskState."""
        return await self._run_read(
            session,
            lambda s: self._query_live_drawdown_snapshot(s, week_start, today_start, now),
        )

    async def _query_live_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        outcomes = (
            (
                await session.execute(
                    select(TradeOutcome).where(TradeOutcome.closed_at >= week_start, TradeOutcome.closed_at <= now)
                )
            )
            .scalars()
            .all()
        )
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        return {
            "weekly_live_pnl_usd": [float(o.pnl_usd or 0.0) for o in outcomes],
            "today_realized_pnl": float(state.daily_pnl) if state is not None else 0.0,
        }

    async def get_analysis_factor_slot(
        self,
        analysis_id: int,
        session: Optional[Any] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Return (source_strategy_id, decision_source) for an AssetAnalysis row."""
        return await self._run_read(session, lambda s: self._query_analysis_factor_slot(s, analysis_id))

    async def _query_analysis_factor_slot(
        self,
        session: AsyncSession,
        analysis_id: int,
    ) -> Tuple[Optional[str], Optional[str]]:
        ana_row = await session.get(AssetAnalysis, analysis_id)
        if ana_row is None:
            return None, None
        return getattr(ana_row, "source_strategy_id", None), getattr(ana_row, "decision_source", None)

    async def get_open_positions_detailed(
        self,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return detailed open Position/PaperTradeRecord dicts for portfolio heat & factor checks."""
        return await self._run_read(session, lambda s: self._query_open_positions_detailed(s, is_paper))

    async def _query_open_positions_detailed(
        self,
        session: AsyncSession,
        is_paper: Optional[bool],
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        if is_paper is True:
            paper_recs = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                .scalars()
                .all()
            )
            for p in paper_recs:
                rows.append(
                    {
                        "id": p.id,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "entry_price": p.entry_price,
                        "sl": p.stop_loss,
                        "stop_loss": p.stop_loss,
                        "tp": p.take_profit,
                        "take_profit": p.take_profit,
                        "lots": p.requested_lot,
                        "volume": p.requested_lot,
                        "requested_lot": p.requested_lot,
                        "risk_pct": p.initial_risk_pct if p.initial_risk_pct is not None else p.risk_pct,
                        "initial_risk_pct": p.initial_risk_pct,
                        "analysis_id": p.analysis_id,
                        "source_strategy_id": getattr(p, "source_strategy_id", None),
                        "decision_source": getattr(p, "decision_source", None),
                        "is_paper": True,
                    }
                )
            return rows

        stmt = select(Position).where(Position.status == "open")
        if is_paper is False:
            stmt = stmt.where(Position.is_paper.is_(False))
        pos_recs = (await session.execute(stmt)).scalars().all()
        for pos in pos_recs:
            rows.append(
                {
                    "id": pos.id,
                    "symbol": pos.symbol,
                    "direction": pos.direction,
                    "entry_price": pos.entry_price,
                    "sl": pos.sl,
                    "stop_loss": pos.sl,
                    "tp": pos.tp,
                    "take_profit": pos.tp,
                    "lots": pos.volume,
                    "volume": pos.volume,
                    "analysis_id": getattr(pos, "analysis_id", None),
                    "source_strategy_id": getattr(pos, "source_strategy_id", None),
                    "decision_source": getattr(pos, "decision_source", None),
                    "pair_group_id": getattr(pos, "pair_group_id", None),
                    "is_paper": bool(getattr(pos, "is_paper", False)),
                }
            )
        return rows

    async def get_active_other_symbols(
        self,
        exclude_symbol: str,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> List[str]:
        """Return distinct open Position symbols excluding exclude_symbol."""
        return await self._run_read(
            session,
            lambda s: self._query_active_other_symbols(s, exclude_symbol, is_paper),
        )

    async def _query_active_other_symbols(
        self,
        session: AsyncSession,
        exclude_symbol: str,
        is_paper: Optional[bool],
    ) -> List[str]:
        stmt = select(Position.symbol).where(Position.symbol != exclude_symbol).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == is_paper)
        return [str(sym) for sym in (await session.execute(stmt.distinct())).scalars().all() if sym]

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

    async def get_risk_gate_read_snapshot(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return latest RiskState and open position count for status queries."""
        return await self._run_read(session, lambda s: self._query_risk_gate_read_snapshot(s, today_start))

    async def _query_risk_gate_read_snapshot(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if state is None:
            state = (
                await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(1))
            ).scalar_one_or_none()

        pos_count = int(
            (await session.execute(select(func.count(Position.id)).where(Position.status == "open"))).scalar() or 0
        )
        state_payload = None
        if state is not None:
            state_payload = {
                "date": getattr(state, "date", None),
                "daily_pnl": float(getattr(state, "daily_pnl", 0.0) or 0.0),
                "current_drawdown": float(getattr(state, "current_drawdown", 0.0) or 0.0),
                "trading_paused": bool(getattr(state, "trading_paused", False)),
                "reason": getattr(state, "reason", None),
            }
        return {"state": state_payload, "open_positions_count": pos_count}

    async def record_risk_verdict_log(
        self,
        order_log_payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        """Persist a RiskGate decision audit entry to OrderLog."""
        await self._run_write(session, lambda s: self._write_risk_verdict_log(s, order_log_payload))

    async def _write_risk_verdict_log(self, session: AsyncSession, payload: Dict[str, Any]) -> None:
        record = OrderLog(**payload)
        session.add(record)
        await session.flush()

    async def apply_risk_state_pnl_delta(
        self,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Update daily RiskState PnL/drawdown and return updated metrics plus auto-pause status."""
        return await self._run_write(
            session,
            lambda s: self._write_risk_state_pnl_delta(s, pnl_delta, equity, max_daily_drawdown_pct, today_start),
        )

    async def _write_risk_state_pnl_delta(
        self,
        session: AsyncSession,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
    ) -> Dict[str, Any]:
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if state is None:
            state = RiskState(
                date=clock.now(),
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
            session.add(state)

        state.daily_pnl = float(state.daily_pnl or 0.0) + pnl_delta
        if state.daily_pnl < float(state.current_drawdown or 0.0):
            state.current_drawdown = state.daily_pnl

        newly_paused = False
        drawdown_pct: Optional[float]
        if equity is None or not math.isfinite(equity) or equity <= 0:
            drawdown_pct = None
            if not state.trading_paused:
                state.trading_paused = True
                state.reason = "Auto-paused: missing/non-positive equity (fail-closed)"
                newly_paused = True
        else:
            if getattr(state, "starting_equity", None) is None:
                state.starting_equity = float(equity)
            drawdown_pct = (
                (abs(float(state.current_drawdown)) / float(equity) * 100.0) if state.current_drawdown < 0 else 0.0
            )
            if drawdown_pct >= max_daily_drawdown_pct and not state.trading_paused:
                state.trading_paused = True
                state.reason = f"Auto-paused: daily drawdown {drawdown_pct:.2f}% >= limit {max_daily_drawdown_pct}%"
                newly_paused = True

        await session.flush()
        return {
            "daily_pnl": float(state.daily_pnl),
            "current_drawdown": float(state.current_drawdown),
            "drawdown_pct": drawdown_pct,
            "newly_paused": newly_paused,
            "reason": state.reason,
        }

    async def get_and_clear_risk_override(
        self,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Consume and delete one-shot risk_override from SystemConfig if present."""
        return await self._run_write(session, self._write_consume_risk_override)

    async def _write_consume_risk_override(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "risk_override"))
        ).scalar_one_or_none()
        if not cfg or not cfg.value:
            return None
        try:
            payload = json.loads(cfg.value)
        except ValueError:
            payload = None
        await session.delete(cfg)
        await session.flush()
        return payload if isinstance(payload, dict) else None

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

    async def count_open_positions(
        self,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> int:
        """Count currently open Position rows optionally scoped by is_paper."""
        return await self._run_read(session, lambda s: self._query_count_open_positions(s, is_paper))

    async def _query_count_open_positions(self, session: AsyncSession, is_paper: Optional[bool]) -> int:
        stmt = select(func.count(Position.id)).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == is_paper)
        return int((await session.execute(stmt)).scalar_one_or_none() or 0)
