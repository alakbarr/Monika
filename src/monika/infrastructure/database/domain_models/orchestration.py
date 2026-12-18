# ==============================================================================
# File: infrastructure/database/domain_models/orchestration.py
# ==============================================================================

"""ORM models for Autonomous Executive Orchestrator durable control plane (Alembic 0012)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base, _utcnow


class OrchestrationLease(Base):
    """Single-leader advisory lease with monotonic fencing token preventing split-brain daemons."""

    __tablename__ = "orchestration_leases"

    lease_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(128), nullable=False)
    fencing_token: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_orch_lease_expires", "expires_at"),)


class AgentDirective(Base):
    """Idempotent hierarchical directive dispatched from Monika to Lead Agents."""

    __tablename__ = "agent_directives"

    directive_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_role: Mapped[str] = mapped_column(String(64), nullable=False)
    issuer_role: Mapped[str] = mapped_column(String(64), nullable=False, default="monika")
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    fencing_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    hop_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    revision_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parent_directive_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    eval_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="async")
    result_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_agent_directives_idempotency_key"),
        Index("idx_agent_directives_group_status", "group_id", "status", "created_at"),
        Index("idx_agent_directives_status_prio", "status", "priority", "created_at"),
    )


class AutonomousIncident(Base):
    """Deduplicated system/trading/agent obstacle incident with MAPE-K tier tracking."""

    __tablename__ = "autonomous_incidents"

    incident_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(160), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False, default="P1")
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    component: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    actions_taken_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("fingerprint", name="uq_autonomous_incidents_fingerprint"),
        Index("idx_auto_incidents_status_sev", "status", "severity", "last_seen_at"),
    )


class ProactiveProposal(Base):
    """Proactive investigation or action proposal raised by Lead Agents for Monika/Owner decision."""

    __tablename__ = "proactive_proposals"

    proposal_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    proposer_role: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_action_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    decided_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    decision_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("idx_proactive_proposals_status_prio", "status", "priority", "created_at"),)


class AgentFeedbackRecord(Base):
    """Closed-loop audit trail of Monika evaluations, coaching rules, and revision directives."""

    __tablename__ = "agent_feedback_records"

    feedback_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_role: Mapped[str] = mapped_column(String(64), nullable=False)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="APPROVED")
    feedback_summary: Mapped[str] = mapped_column(Text, nullable=False)
    eval_source: Mapped[str] = mapped_column(String(32), nullable=False, default="deterministic")
    directive_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    report_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    memory_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_agent_fb_group_created", "group_id", "created_at"),
        Index("idx_agent_fb_role_created", "target_role", "created_at"),
    )


__all__ = [
    "AgentDirective",
    "AgentFeedbackRecord",
    "AutonomousIncident",
    "OrchestrationLease",
    "ProactiveProposal",
]
