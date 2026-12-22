# ==============================================================================
# File: infrastructure/database/repositories/execution_order_store_repository.py
# ==============================================================================

"""Concrete SQLAlchemy implementation of `ExecutionOrderStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from datetime import datetime
from typing import Any, AsyncContextManager, Iterator, Mapping, Optional, Sequence

from sqlalchemy import func, select, union_all

from monika.core.risk.quant_scorecard import find_conflicting_exposure_row
from monika.domain.ports.execution_store_port import (
    BriefTimestampSummary,
    CalendarEventSummary,
    ExecutionOrderStorePort,
    OrderRecordView,
    PaperTradeCounts,
)
from monika.infrastructure.brokers.audit_logger import TradeAuditLogger
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EconomicCalendar,
    FundamentalBrief,
    Order,
    OrderLog,
    OrderStatus,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradePlan,
    TradePlanLeg,
    VIXData,
)
from monika.infrastructure.database.repositories import PositionRepository, TradeProposalRepository
from monika.infrastructure.database.safe_ops import safe_commit


class SqlAlchemyExecutionOrderStoreRepository(ExecutionOrderStorePort):
    """Concrete SQLAlchemy repository backing ExecutionOrderStorePort."""

    def open_transaction(self) -> AsyncContextManager[object]:
        return db_mod.get_session()

    @contextmanager
    def emergency_lock_scope(self, busy_timeout_ms: int = 5) -> Iterator[None]:
        """Clamp SQLite lock wait timeout during emergency kill-switch persistence."""
        with db_mod.sqlite_fast_busy_timeout(busy_timeout_ms):
            yield

    def acquire_advisory_lock(
        self,
        key: str,
        *,
        tx: Optional[object] = None,
        wait_timeout: float = 0.0,
        upgrade_sqlite_write: bool = False,
    ) -> AsyncContextManager[bool]:
        session: Any = tx
        return db_mod.transactional_advisory_lock(
            session,
            lock_key=key,
            wait_timeout=wait_timeout,
            upgrade_sqlite_write=upgrade_sqlite_write,
        )

    async def refresh_tx_for_write(
        self,
        *,
        tx: Optional[object] = None,
        immediate_write: bool = False,
    ) -> bool:
        """Release any stale read snapshot on a clean file-backed SQLite AsyncSession."""
        return await db_mod.refresh_sqlite_session_for_write(tx, immediate_write=immediate_write)

    async def commit_sqlite_intent_if_durable(self, *, tx: Optional[object] = None) -> bool:
        """Commit Order(SUBMITTED) pre-dispatch on file-backed SQLite so broker RPC holds no DB write lock."""
        from sqlalchemy.ext.asyncio import AsyncSession

        session: Any = tx
        if not isinstance(session, AsyncSession):
            return False
        bind_fn = getattr(session, "get_bind", None)
        if not callable(bind_fn):
            return False
        bind = bind_fn()
        if getattr(getattr(bind, "dialect", None), "name", "") != "sqlite":
            return False
        from monika.infrastructure.database._sqlite_concurrency import is_sqlite_memory_url

        if is_sqlite_memory_url(getattr(bind, "url", None)):
            return False
        if session.in_nested_transaction():
            return False
        await session.commit()
        return True

    def add_record(self, record: object, *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None:
            session.add(record)

    async def flush_tx(self, *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None:
            await session.flush()

    async def commit_tx(self, *, tx: Optional[object] = None, label: Optional[str] = None) -> None:
        session: Any = tx
        if session is None:
            return
        if label:
            await safe_commit(session, label=label)
        else:
            await session.commit()

    async def rollback_tx(self, *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None:
            await session.rollback()

    async def find_open_symbol_conflict(
        self,
        *,
        symbol: str,
        req_slot: Optional[str],
        direction: Optional[str],
        is_paper: bool,
        allow_hedging: bool,
        tx: Optional[object] = None,
    ) -> Optional[object]:
        session: Any = tx
        if session is None:
            return None
        pos_stmt = select(
            Position.id,
            Position.source_strategy_id,
            Position.direction,
            Position.decision_source,
        ).where(
            Position.symbol == symbol,
            Position.status == "open",
            Position.is_paper == is_paper,
        )
        stmt = (
            union_all(
                pos_stmt,
                select(
                    PaperTradeRecord.id,
                    PaperTradeRecord.source_strategy_id,
                    PaperTradeRecord.direction,
                    PaperTradeRecord.decision_source,
                ).where(
                    PaperTradeRecord.symbol == symbol,
                    PaperTradeRecord.status.in_(["open", "pending"]),
                ),
            )
            if is_paper
            else pos_stmt
        )
        res = await session.execute(stmt)
        return find_conflicting_exposure_row(
            res,
            req_slot=req_slot,
            req_direction=direction,
            allow_hedging=allow_hedging,
        )

    async def count_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        is_paper: Optional[bool] = None,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        stmt = select(func.count(Position.id)).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == bool(is_paper))
        if symbol:
            stmt = stmt.where(Position.symbol == symbol)
        result = await session.execute(stmt)
        count = (
            result.scalar_one_or_none()
            if hasattr(result, "scalar_one_or_none")
            else getattr(result, "scalar", lambda: 0)()
        )
        if asyncio.iscoroutine(count):
            count = await count
        return int(count or 0)

    async def get_latest_m15_close(
        self,
        symbol: str,
        *,
        as_of: datetime,
        tx: Optional[object] = None,
    ) -> Optional[tuple[float, datetime]]:
        session: Any = tx
        if session is None:
            return None
        bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == "M15")
                .where(PriceOHLCV.timestamp <= as_of)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if bar is None:
            return None
        return (float(bar.close), bar.timestamp)

    async def get_analysis_by_id(
        self, analysis_id: int, *, require_model: bool = False, tx: Optional[object] = None
    ) -> Optional[object]:
        session: Any = tx
        if session is None:
            return None
        obj = await session.get(AssetAnalysis, analysis_id)
        if obj is None:
            return None
        if require_model and not isinstance(obj, AssetAnalysis):
            return None
        return obj

    async def get_brief_summary(self, brief_id: int, *, tx: Optional[object] = None) -> Optional[BriefTimestampSummary]:
        session: Any = tx
        if session is None:
            return None
        brief = await session.get(FundamentalBrief, brief_id)
        if brief is None:
            return None
        return BriefTimestampSummary(
            brief_id=int(getattr(brief, "id", brief_id) or brief_id),
            generated_at=getattr(brief, "generated_at", None),
        )

    async def get_paper_trade_counts(
        self,
        *,
        strategy_ids: Optional[Sequence[str]] = None,
        tx: Optional[object] = None,
    ) -> PaperTradeCounts:
        session: Any = tx
        if session is None:
            return PaperTradeCounts(total=0, closed=0, wins=0)
        total_stmt = select(func.count(PaperTradeRecord.id))
        closed_stmt = select(func.count(PaperTradeRecord.id)).where(PaperTradeRecord.status == "closed")
        win_stmt = select(func.count(PaperTradeRecord.id)).where(
            PaperTradeRecord.status == "closed",
            PaperTradeRecord.pnl_pct > 0,
        )
        if strategy_ids:
            sid_tuple = tuple(strategy_ids)
            total_stmt = total_stmt.where(PaperTradeRecord.source_strategy_id.in_(sid_tuple))
            closed_stmt = closed_stmt.where(PaperTradeRecord.source_strategy_id.in_(sid_tuple))
            win_stmt = win_stmt.where(PaperTradeRecord.source_strategy_id.in_(sid_tuple))

        raw_count = (await session.execute(total_stmt)).scalar()
        try:
            total = int(raw_count) if raw_count is not None else 0
        except TypeError, ValueError:
            total = 0

        raw_closed = (await session.execute(closed_stmt)).scalar()
        try:
            closed = int(raw_closed) if raw_closed is not None else 0
        except TypeError, ValueError:
            closed = 0

        raw_win = (await session.execute(win_stmt)).scalar()
        try:
            wins = int(raw_win) if raw_win is not None else 0
        except TypeError, ValueError:
            wins = 0

        return PaperTradeCounts(total=total, closed=closed, wins=wins)

    async def has_position_for_analysis(
        self, analysis_id: int, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> bool:
        session: Any = tx
        if session is None:
            return False
        stmt = select(Position).where(Position.analysis_id == analysis_id)
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        existing = (await session.execute(stmt.limit(1))).scalar_one_or_none()
        return existing is not None

    async def find_high_impact_events(
        self,
        currencies: Sequence[str],
        *,
        start_time: datetime,
        end_time: datetime,
        strict_after: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[CalendarEventSummary]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(EconomicCalendar)
        if strict_after:
            stmt = stmt.where(EconomicCalendar.event_time > start_time)
        else:
            stmt = stmt.where(EconomicCalendar.event_time >= start_time)
        stmt = (
            stmt.where(EconomicCalendar.event_time <= end_time)
            .where(EconomicCalendar.impact.in_(["high", "High", "HIGH"]))
            .where(EconomicCalendar.currency.in_(list(currencies)))
        )
        if limit is not None:
            stmt = stmt.limit(limit)
            row = (await session.execute(stmt)).scalar_one_or_none()
            rows = [row] if row is not None else []
        else:
            rows = list((await session.execute(stmt)).scalars().all())
        return [
            CalendarEventSummary(
                event_name=str(getattr(ev, "event_name", "") or ""),
                event_time=getattr(ev, "event_time", end_time),
            )
            for ev in rows
        ]

    async def get_latest_vix_close(self, *, tx: Optional[object] = None) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        row = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        if row is None or row.close is None:
            return None
        return float(row.close)

    async def list_open_strategy_symbols(
        self,
        strategy_id: str,
        *,
        is_paper: bool,
        tx: Optional[object] = None,
    ) -> list[str]:
        session: Any = tx
        if session is None:
            return []
        if is_paper:
            rows = (
                (
                    await session.execute(
                        select(PaperTradeRecord.symbol).where(
                            PaperTradeRecord.status == "open",
                            PaperTradeRecord.source_strategy_id == strategy_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
        else:
            rows = (
                (
                    await session.execute(
                        select(Position.symbol).where(
                            Position.status == "open",
                            Position.is_paper.is_(False),
                            Position.source_strategy_id == strategy_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
        return [str(s or "") for s in rows]

    async def get_config_value(self, key: str, *, tx: Optional[object] = None) -> Optional[str]:
        session: Any = tx
        if session is None:
            return None
        row = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if row is None or not getattr(row, "value", None):
            return None
        return str(row.value)

    async def upsert_config_value(self, key: str, value: str, *, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is None:
            return
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None:
            cfg.value = value
        else:
            session.add(SystemConfig(key=key, value=value))

    async def count_active_exposure(
        self,
        *,
        is_paper: bool,
        use_paper_records: bool = False,
        exclude_order_id: Optional[object] = None,
        tx: Optional[object] = None,
    ) -> tuple[int, int]:
        session: Any = tx
        if session is None:
            return (0, 0)
        if use_paper_records and is_paper:
            open_cnt = (
                await session.execute(
                    select(func.count()).select_from(PaperTradeRecord).where(PaperTradeRecord.status == "open")
                )
            ).scalar_one_or_none() or 0
        else:
            open_cnt = (
                await session.execute(
                    select(func.count())
                    .select_from(Position)
                    .where(Position.status == "open", Position.is_paper == is_paper)
                )
            ).scalar_one_or_none() or 0
        order_stmt = (
            select(func.count())
            .select_from(Order)
            .where(
                Order.is_paper == is_paper,
                Order.status.in_(
                    [
                        OrderStatus.SUBMITTED,
                        OrderStatus.INTENT_COMMITTED,
                        OrderStatus.ACCEPTED,
                        OrderStatus.PARTIALLY_FILLED,
                    ]
                ),
            )
        )
        if exclude_order_id is not None:
            order_stmt = order_stmt.where(Order.id != exclude_order_id)
        pending_cnt = (await session.execute(order_stmt)).scalar_one_or_none() or 0
        return (int(open_cnt), int(pending_cnt))

    async def mark_position_orphan_by_ticket(
        self, broker_ticket: int, *, is_paper: Optional[bool] = None, tx: Optional[object] = None
    ) -> bool:
        session: Any = tx
        if session is None:
            return False
        stmt = select(Position).where(Position.mt5_ticket == broker_ticket)
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        pos = (await session.execute(stmt)).scalar_one_or_none()
        if pos is None:
            return False
        pos.status = "orphan_pending_close"
        return True

    async def create_position_record(
        self, fields: Mapping[str, object], *, tx: Optional[object] = None
    ) -> Optional[int]:
        session: Any = tx
        if session is None:
            return None
        pos = Position(**dict(fields))
        session.add(pos)
        await session.flush()
        return int(pos.id) if pos.id is not None else None

    async def get_latest_h1_atr(self, symbol: str, *, tx: Optional[object] = None) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        atr_row = (
            await session.execute(
                select(TechnicalIndicator)
                .where(
                    TechnicalIndicator.symbol == symbol,
                    TechnicalIndicator.timeframe == "H1",
                    TechnicalIndicator.indicator_name == "ATR_14",
                )
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if atr_row is None or not atr_row.value_json:
            return None
        try:
            return float(json.loads(atr_row.value_json))
        except TypeError, ValueError:
            return None

    async def create_trade_plan_with_legs(
        self,
        plan_fields: Mapping[str, object],
        legs_fields: Sequence[Mapping[str, object]],
        *,
        tx: Optional[object] = None,
    ) -> Optional[int]:
        session: Any = tx
        if session is None:
            return None
        plan = TradePlan(**dict(plan_fields))
        session.add(plan)
        await session.flush()
        legs = [TradePlanLeg(plan_id=plan.id, **dict(lf)) for lf in legs_fields]
        session.add_all(legs)
        await session.commit()
        return int(plan.id) if plan.id is not None else None

    async def save_executed_position(
        self,
        *,
        analysis: object,
        sizing: object,
        broker_result: Mapping[str, object],
        dry_run: bool,
        pair_group_id: Optional[str] = None,
        auto_commit: bool = True,
        order_id: Optional[str] = None,
        trailing_override_json: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> Optional[int]:
        session: Any = tx
        an: Any = analysis
        sz: Any = sizing
        return await TradeAuditLogger.save_position(
            session=session,
            analysis=an,
            sizing=sz,
            mt5_result=dict(broker_result),
            dry_run=dry_run,
            pair_group_id=pair_group_id,
            auto_commit=auto_commit,
            order_id=order_id,
            trailing_override_json=trailing_override_json,
        )

    async def log_execution_result(
        self,
        *,
        summary_text: str,
        analysis_id: Optional[int],
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        await TradeAuditLogger.log_result(
            session=session,
            summary_text=summary_text,
            analysis_id=analysis_id,
        )

    async def emit_order_event(
        self,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: object,
        actor: str,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        await TradingEventStore.emit(
            session=session,
            event_type=event_type,
            payload=dict(payload),
            correlation_id=str(correlation_id) if correlation_id is not None else "system",
            actor=actor,
        )

    async def record_slave_order_log(
        self,
        *,
        symbol: str,
        params_json: str,
        approved_by: str,
        result_json: str,
    ) -> None:
        if db_mod._session_factory is None:
            return
        async with db_mod.get_session() as db_sess:
            db_sess.add(
                OrderLog(
                    action="slave_copy",
                    symbol=symbol,
                    params_json=params_json,
                    requested_by="multi_account_adapter",
                    approved_by=approved_by,
                    result=result_json,
                )
            )
            await db_sess.commit()

    async def get_order_by_id(self, order_id: object, *, tx: Optional[object] = None) -> Optional[OrderRecordView]:
        session: Any = tx
        if session is None or order_id is None:
            return None
        return await session.get(Order, order_id)

    async def get_recent_executed_analysis_ids(self, *, limit: int = 500, tx: Optional[object] = None) -> list[int]:
        session: Any = tx
        if session is None:
            return []
        pos_repo = PositionRepository(session)
        trade_repo = TradeProposalRepository(session)
        ids: list[int] = []
        ids.extend(await pos_repo.get_recent_executed_analysis_ids(limit=limit))
        ids.extend(await trade_repo.get_recent_executed_analysis_ids(limit=limit))
        ids.extend(await pos_repo.get_recent_order_executed_analysis_ids(limit=limit))
        return ids


__all__ = ["SqlAlchemyExecutionOrderStoreRepository"]
