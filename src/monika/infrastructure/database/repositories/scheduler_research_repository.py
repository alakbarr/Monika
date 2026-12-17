# ==============================================================================
# File: infrastructure/database/repositories/scheduler_research_repository.py
# ==============================================================================

"""
SQLAlchemy + SQLite WAL Concrete Repository for SchedulerResearchStorePort
(PR R3.3 Wave B3 — Cluster S3).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, AsyncContextManager, AsyncIterator, Optional

from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.ports.scheduler_research_store_port import (
    CronDeliveryRecord,
    SchedulerResearchStorePort,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    ActivityLog,
    CronDelivery,
    DecisionReflection,
    NewsDigestSlice,
    PaperTradeRecord,
    PriceOHLCV,
    SystemConfig,
)
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)


class SqlAlchemySchedulerResearchRepository(SchedulerResearchStorePort):
    """Concrete persistence adapter for digest, playbook, alpha discovery, synthesis, and cron schedulers."""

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

    async def commit_tx(self, tx: object) -> None:
        session: Any = tx
        await session.commit()

    async def count_recent_digest_slices(self, *, since: datetime, tx: object) -> int:
        session: Any = tx
        cnt = (
            await session.execute(select(func.count(NewsDigestSlice.id)).where(NewsDigestSlice.generated_at >= since))
        ).scalar_one_or_none() or 0
        return int(cnt)

    async def has_recent_digest_slice(self, *, since: datetime, tx: object) -> bool:
        session: Any = tx
        recent = (
            await session.execute(select(NewsDigestSlice).where(NewsDigestSlice.generated_at >= since).limit(1))
        ).scalar_one_or_none()
        return recent is not None

    async def fetch_closed_paper_trade_pnls(
        self,
        *,
        symbol: str,
        since: datetime,
        limit: int = 50,
        tx: object,
    ) -> list[float]:
        session: Any = tx
        trades = (
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.symbol == symbol)
                    .where(PaperTradeRecord.status == "closed")
                    .where(PaperTradeRecord.closed_at >= since)
                    .order_by(desc(PaperTradeRecord.closed_at))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [float(t.pnl_pct or 0.0) for t in trades]

    async def fetch_profitable_reflection_lessons(
        self,
        *,
        symbol: str,
        limit: int = 30,
        tx: object,
    ) -> list[str]:
        session: Any = tx
        reflections = (
            (
                await session.execute(
                    select(DecisionReflection)
                    .where(DecisionReflection.symbol == symbol)
                    .where(DecisionReflection.status == "resolved")
                    .where(DecisionReflection.was_profitable.is_(True))
                    .order_by(desc(DecisionReflection.resolved_at))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        lessons: list[str] = []
        for r in reflections:
            txt = (
                getattr(r, "specific_lesson", None)
                or getattr(r, "alpha_lesson", None)
                or getattr(r, "reflection_text", "")
            )
            if txt:
                lessons.append(str(txt))
        return lessons

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        session: Any = tx
        row = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if row is not None and row.value is not None:
            return str(row.value)
        return None

    async def upsert_system_config(self, *, key: str, value: str, tx: object) -> None:
        session: Any = tx
        existing = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if existing:
            await session.execute(update(SystemConfig).where(SystemConfig.key == key).values(value=value))
        else:
            session.add(SystemConfig(key=key, value=value))

    async def add_activity_log(
        self,
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[str] = None,
        tx: object,
    ) -> None:
        session: Any = tx
        session.add(
            ActivityLog(
                category=category,
                description=description,
                actor=actor,
                related_id=related_id,
            )
        )

    def get_sandbox_query_symbols(self) -> dict[str, object]:
        return {
            "AsyncSession": AsyncSession,
            "select": select,
        }

    def build_canary_candles(
        self,
        symbol: str,
        *,
        timeframe: str = "H1",
        count: int = 120,
    ) -> list[object]:
        now_dt = datetime.now(timezone.utc)
        return [
            PriceOHLCV(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=now_dt - timedelta(hours=j),
                open=1.0,
                high=1.05,
                low=0.95,
                close=1.02,
                volume=100.0,
            )
            for j in range(count, 0, -1)
        ]

    def enqueue_cron_delivery(
        self,
        *,
        delivery_id: str,
        job_id: str,
        target_session_id: str,
        payload_text: str,
        created_at: str,
        db_path: Optional[Path] = None,
    ) -> None:
        eng = get_sync_engine(db_path, isolated=db_path is not None)
        ensure_tables_sync(eng, ("cron_deliveries",))
        factory = create_sync_session_factory(eng)
        try:
            with factory() as sess:
                sess.add(
                    CronDelivery(
                        delivery_id=delivery_id,
                        job_id=job_id,
                        target_session_id=target_session_id or "default",
                        payload_json=json.dumps({"text": payload_text}),
                        status="pending",
                        created_at=created_at,
                        delivered_at=None,
                    )
                )
                sess.commit()
        finally:
            if db_path is not None:
                eng.dispose()

    def drain_pending_cron_deliveries(
        self,
        *,
        target_session_id: str,
        delivered_at: str,
        db_path: Optional[Path] = None,
    ) -> list[CronDeliveryRecord]:
        eng = get_sync_engine(db_path, isolated=db_path is not None)
        ensure_tables_sync(eng, ("cron_deliveries",))
        factory = create_sync_session_factory(eng)
        drained: list[CronDeliveryRecord] = []
        try:
            with factory() as sess:
                rows = (
                    sess.execute(
                        select(CronDelivery)
                        .where(
                            CronDelivery.target_session_id == (target_session_id or "default"),
                            CronDelivery.status == "pending",
                        )
                        .order_by(CronDelivery.created_at.asc())
                    )
                    .scalars()
                    .all()
                )
                for row in rows:
                    payload = json.loads(row.payload_json)
                    drained.append(
                        CronDeliveryRecord(
                            delivery_id=str(row.delivery_id),
                            job_id=str(row.job_id),
                            text=str(payload.get("text", "")),
                            created_at=str(row.created_at),
                        )
                    )
                    row.status = "delivered"
                    row.delivered_at = delivered_at
                sess.commit()
        finally:
            if db_path is not None:
                eng.dispose()
        return drained


__all__ = ["SqlAlchemySchedulerResearchRepository"]
