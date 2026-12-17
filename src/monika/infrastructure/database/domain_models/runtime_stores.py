# ==============================================================================
# File: infrastructure/database/domain_models/runtime_stores.py
# ==============================================================================

"""Canonical ORM models unifying formerly isolated SQLite runtime stores (Wave 4 SSOT).

Defines the 10 new tables added in Alembic revision 0011_unify_runtime_stores:
- turn_journals
- shared_tasks
- task_history
- missions
- mission_events
- cron_deliveries
- session_wal_entries
- session_wal_blobs
- subagent_runs
- webhook_nonces
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import (
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from monika.infrastructure.database.domain_models.base import Base


class TurnJournalEntry(Base):
    """Append-only durable turn journal and crash-recovery broker reconciliation lock store."""

    __tablename__ = "turn_journals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    turn_id: Mapped[str] = mapped_column(String(128), nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sequence_num: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    lock_active: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lock_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index("idx_turn_journals_session_event", "session_id", "event_type"),
        Index("idx_turn_journals_turn_seq", "turn_id", "sequence_num"),
    )


class SharedTask(Base):
    """Multi-agent shared DAG task board with optimistic CAS revision locking."""

    __tablename__ = "shared_tasks"

    session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    team_id: Mapped[str] = mapped_column(String(128), nullable=False)
    task_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="todo")
    owner_agent_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    dependencies: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    write_scope_paths: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    lease_expires_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    result_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("session_id", "team_id", "task_id", name="pk_shared_tasks"),
        Index("idx_shared_tasks_scope", "session_id", "team_id", "status"),
    )


class TaskHistory(Base):
    """Immutable audit log of SharedTask state transitions."""

    __tablename__ = "task_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default")
    team_id: Mapped[str] = mapped_column(String(128), nullable=False, default="default")
    task_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_agent_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    from_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    action_details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (Index("idx_task_history_task_ts", "task_id", "timestamp"),)


class Mission(Base):
    """Durable multi-wave autonomous mission record."""

    __tablename__ = "missions"

    mission_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    goal_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    archetype: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    origin_channel: Mapped[str] = mapped_column(String(64), nullable=False)
    origin_chat_id: Mapped[str] = mapped_column(String(128), nullable=False)
    criteria_json: Mapped[str] = mapped_column(Text, nullable=False)
    budget_json: Mapped[str] = mapped_column(Text, nullable=False)
    current_wave: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    no_improvement_waves: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_exploration_trials: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    holdout_audit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    best_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    paid_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    free_tier_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    winning_profile_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    deliverable_paths_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    summary_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        Index("idx_missions_goal_hash", "goal_hash"),
        Index("idx_missions_status", "status"),
    )


class MissionEvent(Base):
    """Normalized child records (wave, experiment, steering, approval) belonging to a Mission."""

    __tablename__ = "mission_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mission_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("missions.mission_id", ondelete="CASCADE"), nullable=False
    )
    event_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    event_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    wave_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    stage: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    consumed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_gate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    drawdown_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        UniqueConstraint("mission_id", "event_kind", "event_key", name="uq_mission_events_kind_key"),
        Index("idx_mission_events_kind_stage", "mission_id", "event_kind", "stage"),
        Index("idx_mission_events_pending", "mission_id", "event_kind", "consumed"),
    )


class CronDelivery(Base):
    """Queued cron job delivery records drained by active agent sessions."""

    __tablename__ = "cron_deliveries"

    delivery_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    delivered_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    __table_args__ = (Index("idx_cron_deliveries_session", "target_session_id", "status", "created_at"),)


class SessionWalEntry(Base):
    """Unified session metadata, message history, and tool execution log for SessionDbWal."""

    __tablename__ = "session_wal_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    turn_ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sequence_order: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    role: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    tool_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    carrier_marker: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_error: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    has_side_effects: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("idx_wal_entries_lookup", "entry_kind", "session_id", "turn_ordinal"),
        Index("idx_wal_entries_sess_seq", "session_id", "sequence_order"),
    )


class SessionWalBlob(Base):
    """Durable LangGraph checkpoint and write blobs."""

    __tablename__ = "session_wal_blobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False)
    checkpoint_ns: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_checkpoint_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    task_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    idx: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    channel: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    data_type: Mapped[str] = mapped_column(String(64), nullable=False)
    data_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    metadata_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    metadata_blob: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "record_kind",
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
            "task_id",
            "idx",
            name="uq_session_wal_blobs_key",
        ),
        Index("idx_session_wal_blobs_thread", "record_kind", "thread_id", "checkpoint_ns"),
    )


class SubagentRun(Base):
    """Execution lifecycle tracking for spawned subagents."""

    __tablename__ = "subagent_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    parent_session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    role_name: Mapped[str] = mapped_column(String(128), nullable=False)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)
    result_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("idx_subagent_runs_parent", "parent_session_id", "created_at"),)


class WebhookNonce(Base):
    """Durable anti-replay webhook nonce ledger."""

    __tablename__ = "webhook_nonces"

    nonce: Mapped[str] = mapped_column(String(256), primary_key=True)
    seen_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (Index("idx_webhook_nonces_seen_at", "seen_at"),)


__all__ = [
    "CronDelivery",
    "Mission",
    "MissionEvent",
    "SessionWalBlob",
    "SessionWalEntry",
    "SharedTask",
    "SubagentRun",
    "TaskHistory",
    "TurnJournalEntry",
    "WebhookNonce",
]
