# ==============================================================================
# File: infrastructure/database/domain_models/agents.py
# ==============================================================================

"""
ORM Models for Hierarchical Sub-Agent Rooms, Task Reports, Per-Agent Memories,
and Dynamic Skill Consumer Bindings (Fase 2).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class AgentGroupMessage(Base):
    """Persistent message log for Orchestration and 7 Lead-Subagent group rooms."""

    __tablename__ = "agent_group_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sender_role: Mapped[str] = mapped_column(String(64), nullable=False)
    sender_type: Mapped[str] = mapped_column(String(32), nullable=False, default="agent")
    target_role: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    message_type: Mapped[str] = mapped_column(String(32), nullable=False, default="chat")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cycle_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_agm_group_created", "group_id", "created_at"),
        Index("idx_agm_sender_role", "sender_role"),
        Index("idx_agm_cycle_id", "cycle_id"),
    )


class AgentTaskReport(Base):
    """Structured task completion reports emitted by scheduled Lead Agent pipelines."""

    __tablename__ = "agent_task_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_role: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    symbol: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    cycle_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_atr_group_created", "group_id", "created_at"),
        Index("idx_atr_role_created", "agent_role", "created_at"),
    )


class AgentMemory(Base):
    """Isolated per-agent durable memory entries (Monika orchestrator + 47 canonical roles)."""

    __tablename__ = "agent_memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="general")
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("agent_id", "category", "key", name="uq_agent_memories_agent_cat_key"),
        Index("idx_agent_mem_agent_active", "agent_id", "is_active"),
    )


class SkillConsumerBinding(Base):
    """Explicit mapping of which agent roles consume each dynamic/static skill."""

    __tablename__ = "skill_consumer_bindings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    skill_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_role: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("skill_slug", "agent_role", name="uq_skill_consumer_slug_role"),
        Index("idx_scb_role_enabled", "agent_role", "enabled"),
    )


__all__ = [
    "AgentGroupMessage",
    "AgentMemory",
    "AgentTaskReport",
    "SkillConsumerBinding",
]
