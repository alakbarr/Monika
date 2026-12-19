# ==============================================================================
# File: infrastructure/database/repositories/scheduler_trigger_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for SchedulerTriggerStorePort
(PR R3.3 Wave B3 — Cluster S4a).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncContextManager, AsyncIterator, Collection, Mapping, Optional, Sequence

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from monika.domain.ports.scheduler_trigger_store_port import SchedulerTriggerStorePort
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TradeTrigger,
)
from monika.infrastructure.database.safe_ops import safe_commit


class SqlAlchemySchedulerTriggerRepository(SchedulerTriggerStorePort):
    """Concrete SQLAlchemy store for TriggerChecker."""

    def open_tx(self, *, read_only: bool = False) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            if read_only:
                async with db_mod.get_session(read_only=True) as session:
                    yield session
            else:
                async with db_mod.get_session(immediate_write=True) as session:
                    yield session

        return _scope()

    async def commit_tx(self, tx: object, *, label: str = "") -> None:
        session: Any = tx
        await safe_commit(session, label=label)

    async def update_trigger_status(
        self,
        *,
        trigger_id: int,
        status: str,
        fired_at: Optional[datetime] = None,
        tx: object,
    ) -> None:
        session: Any = tx
        vals: dict[str, Any] = {"status": status}
        if fired_at is not None:
            vals["fired_at"] = fired_at
        await session.execute(
            update(TradeTrigger)
            .where(TradeTrigger.id == trigger_id)
            .values(**vals)
            .execution_options(synchronize_session=False)
        )

    async def claim_trigger_for_execution(
        self,
        *,
        trigger_id: int,
        allowed_statuses: Sequence[str] = ("pending",),
        new_status: str = "fired",
        fired_at: Optional[datetime] = None,
        tx: object,
    ) -> bool:
        """Atomically transition TradeTrigger from allowed_statuses -> new_status (rowcount == 1)."""
        session: Any = tx
        vals: dict[str, Any] = {"status": new_status}
        if fired_at is not None:
            vals["fired_at"] = fired_at
        res = await session.execute(
            update(TradeTrigger)
            .where(TradeTrigger.id == int(trigger_id), TradeTrigger.status.in_(tuple(allowed_statuses)))
            .values(**vals)
            .execution_options(synchronize_session=False)
        )
        return int(getattr(res, "rowcount", 0) or 0) == 1

    async def update_trigger_condition(
        self,
        *,
        trigger_id: int,
        condition_json: str,
        tx: object,
    ) -> None:
        session: Any = tx
        await session.execute(
            update(TradeTrigger).where(TradeTrigger.id == trigger_id).values(condition_json=condition_json)
        )

    async def expire_stale_triggers(
        self,
        *,
        cutoff_time: datetime,
        trigger_types: Sequence[str],
        tx: object,
    ) -> int:
        session: Any = tx
        result = await session.execute(
            update(TradeTrigger)
            .where(TradeTrigger.status == "pending")
            .where(TradeTrigger.trigger_type.in_(list(trigger_types)))
            .where(TradeTrigger.created_at < cutoff_time)
            .values(status="expired")
        )
        expired_count = int(getattr(result, "rowcount", 0) or 0)
        if expired_count > 0:
            await session.commit()
        return expired_count

    async def list_pending_triggers_with_analysis(self, *, tx: object) -> list[object]:
        session: Any = tx
        result = await session.execute(
            select(TradeTrigger).options(selectinload(TradeTrigger.analysis)).where(TradeTrigger.status == "pending")
        )
        return list(result.scalars().all())

    async def get_asset_analysis_by_id(self, *, analysis_id: int, tx: object) -> Optional[object]:
        session: Any = tx
        return await session.get(AssetAnalysis, analysis_id)

    async def get_latest_price_bar(
        self,
        *,
        symbols: Collection[str],
        timeframes: Optional[Sequence[str]] = None,
        before_or_at: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        sym_list = list(symbols)
        if len(sym_list) == 1:
            stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == sym_list[0])
        else:
            stmt = select(PriceOHLCV).where(PriceOHLCV.symbol.in_(sym_list))
        if timeframes:
            tf_list = list(timeframes)
            if len(tf_list) == 1:
                stmt = stmt.where(PriceOHLCV.timeframe == tf_list[0])
            else:
                stmt = stmt.where(PriceOHLCV.timeframe.in_(tf_list))
        if before_or_at is not None:
            stmt = stmt.where(PriceOHLCV.timestamp <= before_or_at)
        stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_latest_indicator_row(
        self,
        *,
        symbols: Collection[str],
        timeframe: str,
        indicator_name: str,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(
                select(TechnicalIndicator)
                .where(TechnicalIndicator.symbol.in_(list(symbols)))
                .where(TechnicalIndicator.timeframe == timeframe)
                .where(TechnicalIndicator.indicator_name == indicator_name)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_open_positions(
        self,
        *,
        is_paper: Optional[bool] = None,
        analysis_id: Optional[int] = None,
        status: str = "open",
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(Position).where(Position.status == status)
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper.is_(bool(is_paper)))
        if analysis_id is not None:
            stmt = stmt.where(Position.analysis_id == analysis_id)
        return list((await session.execute(stmt)).scalars().all())

    async def list_paper_trades_for_analysis(
        self,
        *,
        analysis_id: int,
        status: str,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        return list(
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.analysis_id == analysis_id)
                    .where(PaperTradeRecord.status == status)
                )
            )
            .scalars()
            .all()
        )

    async def get_latest_actionable_analysis_before(
        self,
        *,
        symbol: str,
        opened_at: Optional[datetime],
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(AssetAnalysis).where(AssetAnalysis.symbol == symbol)
        if opened_at is not None:
            stmt = stmt.where(AssetAnalysis.generated_at <= opened_at)
        stmt = (
            stmt.where(AssetAnalysis.decision.in_(["buy", "sell"])).order_by(AssetAnalysis.generated_at.desc()).limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        session: Any = tx
        row = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if row is not None and row.value is not None:
            return str(row.value)
        return None

    async def upsert_system_config(
        self,
        *,
        key: str,
        value: str,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        row = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if row is not None:
            row.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await session.commit()

    async def log_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        tx: object,
    ) -> None:
        session: Any = tx
        session.add(
            ActivityLog(
                category=category,
                description=description,
                related_id=related_id,
                actor=actor,
            )
        )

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


__all__ = ["SqlAlchemySchedulerTriggerRepository"]
