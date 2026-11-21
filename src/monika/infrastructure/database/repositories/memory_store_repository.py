"""SQLAlchemy 2.0 adapter implementing domain.ports.memory_store_port.MemoryStorePort."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import DecisionReflection, MarketChronicle, PlaybookRuleAttribution


class SqlAlchemyMemoryStoreRepository:
    """Concrete SQLAlchemy 2.0 implementation of MemoryStorePort."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_recent_reflections(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(DecisionReflection)
        if symbol:
            stmt = stmt.where(DecisionReflection.symbol == symbol)
        if status:
            stmt = stmt.where(DecisionReflection.status == status)
        if as_of is not None:
            stmt = stmt.where(DecisionReflection.created_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(DecisionReflection.id)).limit(limit))).scalars().all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "decision": r.decision,
                "status": r.status,
                "outcome_pnl_usd": r.outcome_pnl_usd,
                "was_profitable": r.was_profitable,
                "lesson": getattr(r, "lesson", None),
            }
            for r in rows
        ]

    async def get_market_chronicles(
        self,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(MarketChronicle)
        if as_of is not None:
            stmt = stmt.where(MarketChronicle.event_date <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(MarketChronicle.event_date)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": r.id,
                "event_date": r.event_date,
                "headline": r.headline,
                "category": getattr(r, "category", ""),
            }
            for r in rows
        ]

    async def get_playbook_rule_attributions(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(PlaybookRuleAttribution)
        if symbol:
            stmt = stmt.where(PlaybookRuleAttribution.symbol == symbol)
        if as_of is not None:
            stmt = stmt.where(PlaybookRuleAttribution.promoted_at <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(PlaybookRuleAttribution.id)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "rule_text": r.rule_text,
                "win_count": r.wins_count,
                "loss_count": r.losses_count,
                "status": r.status,
            }
            for r in rows
        ]

    async def upsert_playbook_rule_attribution(self, payload: Dict[str, Any]) -> None:
        rule_hash = str(payload.get("rule_hash", ""))
        row = (
            await self._session.execute(
                select(PlaybookRuleAttribution).where(PlaybookRuleAttribution.rule_hash == rule_hash)
            )
        ).scalar_one_or_none()
        if row is not None:
            for k, v in payload.items():
                if hasattr(row, k):
                    setattr(row, k, v)
        else:
            self._session.add(PlaybookRuleAttribution(**payload))
        await self._session.flush()
