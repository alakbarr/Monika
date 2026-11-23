# ==============================================================================
# File: infrastructure/database/repositories/service_dashboard_trading_repository.py
# ==============================================================================

"""SQLAlchemy implementation of `ServiceDashboardTradingStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncIterator, Optional

from sqlalchemy import select

from monika.infrastructure.database.db import AsyncSessionLocal
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    PaperTradeRecord,
    RiskState,
    TradeTrigger,
    UserMarketIntel,
)
from monika.infrastructure.database.repositories import PositionRepository


@asynccontextmanager
async def _open_tx(*, tx: Optional[object] = None, tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    if tx is not None:
        yield tx
        return
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session
        return
    async with AsyncSessionLocal() as session:
        yield session


class SqlAlchemyServiceDashboardTradingRepository:
    """SQLAlchemy adapter backing `ServiceDashboardTradingStorePort`."""

    async def list_recent_positions(
        self,
        *,
        limit: int = 50,
        status: str = "open",
        tx_opener: Optional[object] = None,
    ) -> list[object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            return list(await PositionRepository(session).get_recent_positions(limit=limit, status=status))

    async def get_position_by_id(
        self,
        position_id: int,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return await PositionRepository(session).get_by_id(position_id)

    async def get_position_by_ticket(
        self,
        ticket: int,
        *,
        open_only: bool = False,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return await PositionRepository(session).get_by_ticket(ticket, open_only=open_only)

    async def list_open_positions(
        self,
        *,
        symbol: Optional[str] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        return list(await PositionRepository(session).get_open_positions(symbol=symbol))

    async def fetch_risk_overview_records(
        self,
        *,
        today_start: datetime,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            recent_closed = (
                await session.execute(
                    select(PaperTradeRecord.exit_reason, PaperTradeRecord.pnl_pct)
                    .where(PaperTradeRecord.status == "closed")
                    .order_by(PaperTradeRecord.closed_at.desc())
                    .limit(10)
                )
            ).all()
            open_positions = list(await PositionRepository(session).get_open_positions())
            return {
                "risk": risk,
                "recent_closed": [(row.exit_reason, row.pnl_pct) for row in recent_closed],
                "open_positions": open_positions,
            }

    async def record_tactical_directive(
        self,
        *,
        title: str,
        summary: str,
        target_cycle: str,
        affected_symbols: str,
        created_at: datetime,
        activity_category: Optional[str] = None,
        activity_description: Optional[str] = None,
        activity_actor: str = "operator",
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            session.add(
                UserMarketIntel(
                    telegram_user_id="operator_dashboard",
                    intel_type="tactical_directive",
                    title=title,
                    summary=summary,
                    directive="neutral",
                    target_cycle=target_cycle,
                    affected_symbols=affected_symbols,
                    is_active=True,
                    created_at=created_at,
                )
            )
            if activity_category and activity_description:
                session.add(
                    ActivityLog(category=activity_category, description=activity_description, actor=activity_actor)
                )
            await session.commit()

    async def get_trade_trigger_by_id(
        self,
        trade_id: int,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (await session.execute(select(TradeTrigger).where(TradeTrigger.id == trade_id))).scalar_one_or_none()

    async def get_asset_analysis_by_id(
        self,
        trade_id: int,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        return (await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == trade_id))).scalar_one_or_none()

    async def finalize_trigger_approval(
        self,
        *,
        trigger: object,
        new_status: str,
        fired_at: datetime,
        trade_id: int,
        tx: object,
    ) -> None:
        session: Any = tx
        trig: Any = trigger
        trig.status = new_status
        trig.fired_at = fired_at
        session.add(
            ActivityLog(
                category="trading",
                description=f"TradeTrigger #{trade_id} {new_status} via Dashboard",
                actor="dashboard",
                related_id=trade_id,
            )
        )
        await session.commit()


__all__ = ["SqlAlchemyServiceDashboardTradingRepository"]
