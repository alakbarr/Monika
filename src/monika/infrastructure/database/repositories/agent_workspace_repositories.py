# ==============================================================================
# File: infrastructure/database/repositories/agent_workspace_repositories.py
# ==============================================================================

"""
SQLAlchemy Repositories backing AgentRoomStorePort, AgentMemoryStorePort,
and SkillBindingStorePort (Fase 2).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional, Sequence

from sqlalchemy import delete, desc, select

from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.base import _utcnow
from monika.infrastructure.database.models import (
    AgentGroupMessage,
    AgentMemory,
    AgentTaskReport,
    MarketChronicle,
    SkillConsumerBinding,
)


@asynccontextmanager
async def _open_tx(tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session
        return
    async with db_mod.AsyncSessionLocal() as session:
        yield session


def _serialize_group_message(row: AgentGroupMessage) -> dict[str, object]:
    return {
        "id": row.id,
        "group_id": row.group_id,
        "sender_role": row.sender_role,
        "sender_type": row.sender_type,
        "target_role": row.target_role,
        "message_type": row.message_type,
        "content": row.content,
        "metadata_json": row.metadata_json,
        "cycle_id": row.cycle_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _serialize_task_report(row: AgentTaskReport) -> dict[str, object]:
    return {
        "id": row.id,
        "group_id": row.group_id,
        "agent_role": row.agent_role,
        "title": row.title,
        "summary": row.summary,
        "payload_json": row.payload_json,
        "status": row.status,
        "symbol": row.symbol,
        "cycle_id": row.cycle_id,
        "duration_ms": row.duration_ms,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _serialize_agent_memory(row: AgentMemory) -> dict[str, object]:
    return {
        "id": row.id,
        "agent_id": row.agent_id,
        "category": row.category,
        "key": row.key,
        "value": row.value,
        "source": row.source,
        "confidence": float(row.confidence),
        "is_active": bool(row.is_active),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _serialize_skill_binding(row: SkillConsumerBinding) -> dict[str, object]:
    return {
        "id": row.id,
        "skill_slug": row.skill_slug,
        "agent_role": row.agent_role,
        "enabled": bool(row.enabled),
        "updated_by": row.updated_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


class SqlAlchemyAgentRoomRepository:
    """SQLAlchemy implementation of `AgentRoomStorePort`."""

    async def append_group_message(
        self,
        *,
        group_id: str,
        sender_role: str,
        sender_type: str,
        content: str,
        target_role: Optional[str] = None,
        message_type: str = "chat",
        metadata_json: Optional[str] = None,
        cycle_id: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
            row = AgentGroupMessage(
                group_id=group_id,
                sender_role=sender_role,
                sender_type=sender_type,
                target_role=target_role,
                message_type=message_type,
                content=content,
                metadata_json=metadata_json,
                cycle_id=cycle_id,
                created_at=_utcnow(),
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_group_message(row)

    async def list_group_messages(
        self,
        *,
        group_id: str,
        limit: int = 100,
        before_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(AgentGroupMessage).where(AgentGroupMessage.group_id == group_id)
            if before_id is not None:
                stmt = stmt.where(AgentGroupMessage.id < before_id)
            stmt = stmt.order_by(desc(AgentGroupMessage.id)).limit(limit)
            rows = list((await session.execute(stmt)).scalars().all())
            rows.reverse()
            return [_serialize_group_message(row) for row in rows]

    async def create_task_report(
        self,
        *,
        group_id: str,
        agent_role: str,
        title: str,
        summary: str,
        payload_json: Optional[str] = None,
        status: str = "completed",
        symbol: Optional[str] = None,
        cycle_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
            row = AgentTaskReport(
                group_id=group_id,
                agent_role=agent_role,
                title=title,
                summary=summary,
                payload_json=payload_json,
                status=status,
                symbol=symbol,
                cycle_id=cycle_id,
                duration_ms=duration_ms,
                created_at=_utcnow(),
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_task_report(row)

    async def list_task_reports(
        self,
        *,
        group_id: Optional[str] = None,
        agent_role: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(AgentTaskReport)
            if group_id is not None:
                stmt = stmt.where(AgentTaskReport.group_id == group_id)
            if agent_role is not None:
                stmt = stmt.where(AgentTaskReport.agent_role == agent_role)
            stmt = stmt.order_by(desc(AgentTaskReport.created_at), desc(AgentTaskReport.id)).limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_task_report(row) for row in rows]


class SqlAlchemyAgentMemoryRepository:
    """SQLAlchemy implementation of `AgentMemoryStorePort`."""

    async def list_agent_memories(
        self,
        *,
        agent_id: str,
        include_inactive: bool = False,
        category: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(AgentMemory).where(AgentMemory.agent_id == agent_id)
            if not include_inactive:
                stmt = stmt.where(AgentMemory.is_active.is_(True))
            if category is not None:
                stmt = stmt.where(AgentMemory.category == category)
            stmt = stmt.order_by(desc(AgentMemory.updated_at), desc(AgentMemory.id))
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_agent_memory(row) for row in rows]

    async def list_all_active_memories(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = (
                select(AgentMemory)
                .where(AgentMemory.is_active.is_(True))
                .order_by(AgentMemory.agent_id.asc(), desc(AgentMemory.updated_at), desc(AgentMemory.id))
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_agent_memory(row) for row in rows]

    async def upsert_agent_memory(
        self,
        *,
        agent_id: str,
        category: str,
        key: str,
        value: str,
        source: str = "user",
        confidence: float = 1.0,
        is_active: bool = True,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            existing = (
                await session.execute(
                    select(AgentMemory).where(
                        AgentMemory.agent_id == agent_id,
                        AgentMemory.category == category,
                        AgentMemory.key == key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.value = value
                existing.source = source
                existing.confidence = float(confidence)
                existing.is_active = bool(is_active)
                existing.updated_at = now
                row = existing
            else:
                row = AgentMemory(
                    agent_id=agent_id,
                    category=category,
                    key=key,
                    value=value,
                    source=source,
                    confidence=float(confidence),
                    is_active=bool(is_active),
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_agent_memory(row)

    async def update_agent_memory(
        self,
        *,
        memory_id: int,
        agent_id: str,
        value: Optional[str] = None,
        category: Optional[str] = None,
        key: Optional[str] = None,
        confidence: Optional[float] = None,
        is_active: Optional[bool] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(
                    select(AgentMemory).where(
                        AgentMemory.id == memory_id,
                        AgentMemory.agent_id == agent_id,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            if value is not None:
                row.value = value
            if category is not None:
                row.category = category
            if key is not None:
                row.key = key
            if confidence is not None:
                row.confidence = float(confidence)
            if is_active is not None:
                row.is_active = bool(is_active)
            row.updated_at = _utcnow()
            await session.commit()
            await session.refresh(row)
            return _serialize_agent_memory(row)

    async def delete_agent_memory(
        self,
        *,
        memory_id: int,
        agent_id: str,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx_opener) as session:
            res = await session.execute(
                delete(AgentMemory).where(
                    AgentMemory.id == memory_id,
                    AgentMemory.agent_id == agent_id,
                )
            )
            await session.commit()
            return int(getattr(res, "rowcount", 0) or 0) > 0

    async def list_market_chronicles(
        self,
        *,
        limit: int = 30,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = (
                select(MarketChronicle)
                .order_by(desc(MarketChronicle.event_date), desc(MarketChronicle.id))
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": row.id,
                    "category": row.category,
                    "title": row.headline,
                    "summary": row.narrative or "",
                    "currencies_affected": row.currencies_affected,
                    "severity": row.severity,
                    "is_ongoing": bool(row.is_ongoing),
                    "created_at": row.event_date.isoformat() if row.event_date else None,
                }
                for row in rows
            ]


class SqlAlchemySkillBindingRepository:
    """SQLAlchemy implementation of `SkillBindingStorePort`."""

    async def list_skill_consumers(
        self,
        *,
        skill_slug: str,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = (
                select(SkillConsumerBinding)
                .where(SkillConsumerBinding.skill_slug == skill_slug)
                .order_by(SkillConsumerBinding.agent_role.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_skill_binding(row) for row in rows]

    async def list_all_skill_bindings(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(SkillConsumerBinding).order_by(
                SkillConsumerBinding.skill_slug.asc(),
                SkillConsumerBinding.agent_role.asc(),
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_skill_binding(row) for row in rows]

    async def replace_skill_consumers(
        self,
        *,
        skill_slug: str,
        agent_roles: Sequence[str],
        updated_by: str = "admin",
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        now = _utcnow()
        unique_roles = sorted({str(r).strip() for r in agent_roles if str(r).strip()})
        async with _open_tx(tx_opener) as session:
            await session.execute(delete(SkillConsumerBinding).where(SkillConsumerBinding.skill_slug == skill_slug))
            created: list[SkillConsumerBinding] = []
            for role in unique_roles:
                row = SkillConsumerBinding(
                    skill_slug=skill_slug,
                    agent_role=role,
                    enabled=True,
                    updated_by=updated_by,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                created.append(row)
            await session.commit()
            for row in created:
                await session.refresh(row)
            return [_serialize_skill_binding(row) for row in created]

    async def delete_skill_bindings(
        self,
        *,
        skill_slug: str,
        tx_opener: Optional[object] = None,
    ) -> int:
        async with _open_tx(tx_opener) as session:
            res = await session.execute(
                delete(SkillConsumerBinding).where(SkillConsumerBinding.skill_slug == skill_slug)
            )
            await session.commit()
            return int(getattr(res, "rowcount", 0) or 0)


__all__ = [
    "SqlAlchemyAgentMemoryRepository",
    "SqlAlchemyAgentRoomRepository",
    "SqlAlchemySkillBindingRepository",
]
