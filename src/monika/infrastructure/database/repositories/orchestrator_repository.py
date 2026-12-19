# ==============================================================================
# File: infrastructure/database/repositories/orchestrator_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for OrchestratorStorePort (PR R3.3 Wave B2 / F6-HIGH-06).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import logging
from typing import AsyncContextManager, AsyncIterator, Optional

from sqlalchemy import select

from monika.domain.ports.orchestrator_store_port import (
    OrchestratorStorePort,
    RecoveryCycleBriefTimestamps,
    ShutdownPositionSnapshot,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.event_store import TradingEventStore
from monika.infrastructure.database.models import CyclePerformance, FundamentalBrief, NewsDigest, Position
from monika.infrastructure.database.repair_ledger import RepairLedgerRunner
from monika.infrastructure.database.session_db_wal import SessionDbWal
from monika.infrastructure.database.telemetry_sinks import disable_batched_telemetry as _disable_batched_telemetry

logger = logging.getLogger(__name__)


class SqlAlchemyOrchestratorRepository(OrchestratorStorePort):
    """Concrete SQLAlchemy + runtime adapter backing TradingAgent orchestrator operations."""

    def open_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session() as session:
                yield session

        return _scope()

    async def list_open_positions_and_emit_shutdown_event(
        self,
        *,
        correlation_id: str,
        actor: str = "main",
    ) -> list[ShutdownPositionSnapshot]:
        async with db_mod.get_session() as session:
            open_positions = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
            try:
                await TradingEventStore.emit(
                    session=session,
                    event_type="system.shutdown",
                    payload={"open_positions": len(open_positions), "reason": "graceful_shutdown"},
                    correlation_id=correlation_id,
                    actor=actor,
                )
                await session.commit()
            except Exception as es_err:
                logger.debug(f"Event store emit system.shutdown error: {es_err}")

            return [
                ShutdownPositionSnapshot(
                    ticket=p.mt5_ticket,
                    symbol=str(p.symbol),
                    direction=str(p.direction),
                    volume=float(p.volume or 0.0),
                    entry_price=float(p.entry_price or 0.0),
                    sl=p.sl,
                    tp=p.tp,
                )
                for p in open_positions
            ]

    async def get_latest_cycle_and_brief_timestamps(self) -> RecoveryCycleBriefTimestamps:
        async with db_mod.get_session() as session:
            last_cycle = (
                await session.execute(select(CyclePerformance).order_by(CyclePerformance.cycle_at.desc()).limit(1))
            ).scalar_one_or_none()
            brief = (
                await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            return RecoveryCycleBriefTimestamps(
                last_cycle_at=last_cycle.cycle_at if last_cycle is not None else None,
                last_brief_generated_at=brief.generated_at if brief is not None else None,
            )

    async def get_latest_news_digest_timestamp(self) -> Optional[datetime]:
        async with db_mod.get_session() as session:
            last_digest = (
                await session.execute(select(NewsDigest).order_by(NewsDigest.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            return last_digest.generated_at if last_digest is not None else None

    def run_startup_repair_ledger(self) -> dict[str, object]:
        wal = SessionDbWal()
        try:
            result = RepairLedgerRunner(wal).run_all_repairs()
            return {str(k): v for k, v in result.items()} if isinstance(result, dict) else {}
        finally:
            wal.close()

    async def disable_batched_telemetry(self) -> None:
        await _disable_batched_telemetry()

    async def close_http_client_pools(self) -> None:
        import asyncio

        from monika.infrastructure.network.http_client_factory import HttpClientFactory
        from monika.infrastructure.providers.opencode.acp_worker import shutdown_shared_opencode_acp_worker

        await HttpClientFactory.get_instance().close_all()
        await asyncio.to_thread(shutdown_shared_opencode_acp_worker)


__all__ = ["SqlAlchemyOrchestratorRepository"]
