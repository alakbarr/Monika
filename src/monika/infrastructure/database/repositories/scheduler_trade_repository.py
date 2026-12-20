# ==============================================================================
# File: infrastructure/database/repositories/scheduler_trade_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for SchedulerTradeStorePort
(PR R3.3 Wave B3 — Cluster S2b).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
from typing import Any, AsyncContextManager, AsyncIterator, Collection, Mapping, Optional, Sequence

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from monika.domain.entities.order_status import OrderStatus
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort, TrackedPositionView
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    EconomicCalendar,
    Order,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeOutcome,
    TradePlan,
)


class SqlAlchemySchedulerTradeRepository(SchedulerTradeStorePort):
    """Concrete SQLAlchemy store for order reconciliation, position guardian, and trailing stop manager."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            if read_only:
                async with db_mod.get_session(read_only=True) as session:
                    yield session
            else:
                async with db_mod.get_session() as session:
                    yield session

        return _scope()

    def advisory_lock_on_tx(self, tx: object, key: str) -> AsyncContextManager[bool]:
        @asynccontextmanager
        async def _lock() -> AsyncIterator[bool]:
            session: Any = tx
            async with db_mod.transactional_advisory_lock(session, key) as acquired:
                yield bool(acquired)

        return _lock()

    async def list_inflight_live_orders(self, *, tx: object) -> list[object]:
        session: Any = tx
        stmt = (
            select(Order)
            .where(
                Order.status.in_(
                    [
                        OrderStatus.SUBMITTED,
                        OrderStatus.ACCEPTED,
                        OrderStatus.PARTIALLY_FILLED,
                    ]
                ),
                Order.is_paper.is_not(True),
            )
            .order_by(Order.created_at.asc())
        )
        return list((await session.execute(stmt)).scalars().all())

    async def find_position_by_order_or_tickets(
        self,
        *,
        order_id: object,
        tickets: Sequence[int],
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        pos_conds: list[Any] = [Position.order_id == order_id]
        seen: set[int] = set()
        for t in tickets:
            if t not in seen:
                seen.add(t)
                pos_conds.append(Position.mt5_ticket == t)
        return (await session.execute(select(Position).where(or_(*pos_conds)))).scalar_one_or_none()

    async def find_position_by_ticket(self, *, broker_ticket: int, tx: object) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(select(Position).where(Position.mt5_ticket == broker_ticket))
        ).scalar_one_or_none()

    async def create_position_record(
        self,
        *,
        order_id: Optional[object],
        analysis_id: Optional[int],
        broker_ticket: Optional[int],
        symbol: str,
        direction: str,
        volume: float,
        entry_price: float,
        sl: Optional[float],
        tp: Optional[float],
        opened_at: datetime,
        status: str,
        is_paper: bool,
        closed_at: Optional[datetime] = None,
        pnl: Optional[float] = None,
        source_strategy_id: Optional[str] = None,
        decision_source: Optional[str] = None,
        tx: object,
        flush: bool = False,
    ) -> object:
        session: Any = tx
        pos = Position(
            order_id=order_id,
            analysis_id=analysis_id,
            mt5_ticket=broker_ticket,
            symbol=symbol,
            direction=direction,
            volume=volume,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            opened_at=opened_at,
            closed_at=closed_at,
            status=status,
            pnl=pnl,
            is_paper=is_paper,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )
        session.add(pos)
        if flush:
            await session.flush()
        return pos

    async def get_latest_trade_plan_with_legs(
        self,
        *,
        analysis_id: Optional[int] = None,
        symbol: Optional[str] = None,
        statuses: Optional[Sequence[str]] = None,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        filters: list[Any] = []
        if symbol is not None:
            filters.append(TradePlan.symbol == symbol)
        if statuses:
            filters.append(TradePlan.status.in_(list(statuses)))
        if analysis_id is not None:
            filters.append(TradePlan.analysis_id == analysis_id)
        stmt = (
            select(TradePlan)
            .options(selectinload(TradePlan.legs))
            .where(*filters)
            .order_by(TradePlan.created_at.desc())
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def has_trade_outcome_for_position(self, *, position_id: int, tx: object) -> bool:
        session: Any = tx
        row = (
            await session.execute(select(TradeOutcome).where(TradeOutcome.position_id == position_id))
        ).scalar_one_or_none()
        return row is not None

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
        ).scalar_one_or_none()

    async def add_trade_outcome(
        self,
        *,
        analysis_id: Optional[int],
        position_id: Optional[int],
        symbol: str,
        direction: str,
        entry_price: float,
        exit_price: Optional[float],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        pnl_usd: Optional[float],
        opened_at: Optional[datetime],
        closed_at: Optional[datetime],
        holding_hours: Optional[float],
        was_profitable: Optional[bool],
        exit_reason: str,
        source_strategy_id: Optional[str] = None,
        confluence_score: Optional[int] = None,
        priced_in_score: Optional[int] = None,
        analysis_confidence: Optional[float] = None,
        was_debate_modified: bool = False,
        decision_source: Optional[str] = None,
        tx: object,
    ) -> None:
        session: Any = tx
        kwargs: dict[str, Any] = {
            "analysis_id": analysis_id,
            "position_id": position_id,
            "symbol": symbol,
            "direction": direction,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "pnl_usd": pnl_usd,
            "opened_at": opened_at,
            "closed_at": closed_at,
            "holding_hours": holding_hours,
            "was_profitable": was_profitable,
            "exit_reason": exit_reason,
            "was_debate_modified": was_debate_modified,
        }
        if source_strategy_id is not None:
            kwargs["source_strategy_id"] = source_strategy_id
        if confluence_score is not None:
            kwargs["confluence_score"] = confluence_score
        if priced_in_score is not None:
            kwargs["priced_in_score"] = priced_in_score
        if analysis_confidence is not None:
            kwargs["analysis_confidence"] = analysis_confidence
        if decision_source is not None:
            kwargs["decision_source"] = decision_source
        session.add(TradeOutcome(**kwargs))

    async def list_positions_by_status(
        self,
        *,
        statuses: Sequence[str],
        is_paper: Optional[bool] = None,
        symbols: Optional[Collection[str]] = None,
        pair_group_id: Optional[str] = None,
        tx: object,
    ) -> list[TrackedPositionView]:
        session: Any = tx
        if len(statuses) == 1:
            stmt = select(Position).where(Position.status == statuses[0])
        else:
            stmt = select(Position).where(Position.status.in_(list(statuses)))
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        if symbols is not None:
            stmt = stmt.where(Position.symbol.in_(list(symbols)))
        if pair_group_id is not None:
            stmt = stmt.where(Position.pair_group_id == pair_group_id)
        return list((await session.execute(stmt)).scalars().all())

    async def list_kill_switch_values(self, *, tx: object) -> list[str]:
        session: Any = tx
        res = await session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))
        rows: list[Any] = []
        if hasattr(res, "scalars"):
            sc = res.scalars()
            if hasattr(sc, "all"):
                raw = sc.all()
                if isinstance(raw, (list, tuple)):
                    rows = list(raw)
        if not rows and hasattr(res, "scalar_one_or_none"):
            one = res.scalar_one_or_none()
            if one is not None:
                rows = [one]
        out: list[str] = []
        for cfg in rows:
            val = getattr(cfg, "value", None)
            if val is not None:
                out.append(str(val))
        return out

    async def list_upcoming_calendar_events(
        self,
        *,
        impacts: Sequence[str],
        window_start: datetime,
        window_end: datetime,
        currencies: Optional[Sequence[str]] = None,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(EconomicCalendar)
            .where(EconomicCalendar.impact.in_(list(impacts)))
            .where(EconomicCalendar.event_time >= window_start)
            .where(EconomicCalendar.event_time <= window_end)
        )
        if currencies is not None:
            stmt = stmt.where(EconomicCalendar.currency.in_(list(currencies)))
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await session.execute(stmt)
        if limit == 1 and hasattr(res, "scalar_one_or_none"):
            one = res.scalar_one_or_none()
            return [one] if one is not None else []
        return list(res.scalars().all())

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        tx: object,
        commit: bool = False,
    ) -> None:
        session: Any = tx
        session.add(ActivityLog(category=category, description=description, actor=actor))
        if commit:
            await session.commit()

    async def emit_trading_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str,
        actor: str,
        tx: object,
    ) -> None:
        session: Any = tx
        await TradingEventStore.emit(
            session=session,
            event_type=event_type,
            payload=dict(payload),
            correlation_id=correlation_id,
            actor=actor,
        )

    async def get_latest_atr_indicator(
        self,
        *,
        symbols: Collection[str],
        timeframes: Sequence[str],
        tx: object,
    ) -> Optional[float]:
        session: Any = tx
        sym_list = list(symbols)
        for tf in timeframes:
            if len(sym_list) == 1:
                stmt = (
                    select(TechnicalIndicator)
                    .where(TechnicalIndicator.symbol == sym_list[0])
                    .where(TechnicalIndicator.timeframe == tf)
                    .where(TechnicalIndicator.indicator_name == "ATR_14")
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            else:
                stmt = (
                    select(TechnicalIndicator)
                    .where(TechnicalIndicator.symbol.in_(sym_list))
                    .where(TechnicalIndicator.timeframe == tf)
                    .where(TechnicalIndicator.indicator_name == "ATR_14")
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            atr_row = (await session.execute(stmt)).scalar_one_or_none()
            if atr_row is not None:
                try:
                    return float(json.loads(atr_row.value_json))
                except Exception:
                    return None
        return None

    async def get_latest_close_price(
        self,
        *,
        symbols: Collection[str],
        timeframes: Sequence[str],
        tx: object,
    ) -> Optional[float]:
        session: Any = tx
        sym_list = list(symbols)
        for tf in timeframes:
            bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol.in_(sym_list))
                    .where(PriceOHLCV.timeframe == tf)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if bar is not None and getattr(bar, "close", None) is not None:
                return float(bar.close)
        return None

    async def list_recent_ohlcv_bars(
        self,
        *,
        symbols: Collection[str],
        timeframe: str,
        before_or_at: datetime,
        inclusive: bool = True,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol.in_(list(symbols))).where(PriceOHLCV.timeframe == timeframe)
        if inclusive:
            stmt = stmt.where(PriceOHLCV.timestamp <= before_or_at)
        else:
            stmt = stmt.where(PriceOHLCV.timestamp < before_or_at)
        stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def get_open_paper_trade_by_analysis(self, *, analysis_id: int, tx: object) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(
                select(PaperTradeRecord)
                .where(PaperTradeRecord.analysis_id == analysis_id)
                .where(PaperTradeRecord.status == "open")
                .limit(1)
            )
        ).scalar_one_or_none()

    async def update_position_trailing_override(
        self,
        *,
        position_id: int,
        trailing_override_json: str,
        tx: object,
    ) -> bool:
        session: Any = tx
        row = await session.get(Position, int(position_id))
        if row is None:
            return False
        row.trailing_override_json = str(trailing_override_json)
        return True

    async def get_initial_stop_for_analysis(self, *, analysis_id: int, tx: object) -> Optional[float]:
        session: Any = tx
        pt_sl = (
            await session.execute(
                select(PaperTradeRecord.initial_stop_loss).where(PaperTradeRecord.analysis_id == analysis_id).limit(1)
            )
        ).scalar_one_or_none()
        if isinstance(pt_sl, (int, float)) and not isinstance(pt_sl, bool) and float(pt_sl) > 0:
            return float(pt_sl)
        ana_sl = (
            await session.execute(select(AssetAnalysis.stop_loss).where(AssetAnalysis.id == analysis_id))
        ).scalar_one_or_none()
        if isinstance(ana_sl, (int, float)) and not isinstance(ana_sl, bool) and float(ana_sl) > 0:
            return float(ana_sl)
        return None

    async def get_timesfm_volatility_forecast(
        self,
        *,
        symbol: str,
        settings: Mapping[str, object],
        tx: object,
        timeframe: str = "H1",
        max_age_hours: float = 8.0,
    ) -> Optional[dict[str, object]]:
        from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

        session: Any = tx
        engine = TimesFMEngine(dict(settings))
        raw = await engine.get_latest_forecast(session, symbol, timeframe=timeframe, max_age_hours=max_age_hours)
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items()}
        return None


__all__ = ["SqlAlchemySchedulerTradeRepository"]
