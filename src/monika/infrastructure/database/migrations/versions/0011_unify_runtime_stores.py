"""Unify runtime SQLite stores onto canonical ORM schema tables.

Revision ID: 0011_unify_runtime_stores
Revises: 0010_paired_devices_and_node_leases
Create Date: 2026-12-17 09:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_unify_runtime_stores"
down_revision: Union[str, None] = "0010_paired_devices_and_node_leases"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_ORDER: tuple[str, ...] = (
    "turn_journals",
    "shared_tasks",
    "task_history",
    "missions",
    "mission_events",
    "cron_deliveries",
    "session_wal_entries",
    "session_wal_blobs",
    "subagent_runs",
    "webhook_nonces",
)

_TABLE_INDEXES: dict[str, tuple[tuple[str, list[str], bool], ...]] = {
    "turn_journals": (
        ("idx_turn_journals_session_event", ["session_id", "event_type"], False),
        ("idx_turn_journals_turn_seq", ["turn_id", "sequence_num"], False),
    ),
    "shared_tasks": (("idx_shared_tasks_scope", ["session_id", "team_id", "status"], False),),
    "task_history": (("idx_task_history_task_ts", ["task_id", "timestamp"], False),),
    "missions": (
        ("idx_missions_goal_hash", ["goal_hash"], False),
        ("idx_missions_status", ["status"], False),
    ),
    "mission_events": (
        ("idx_mission_events_kind_stage", ["mission_id", "event_kind", "stage"], False),
        ("idx_mission_events_pending", ["mission_id", "event_kind", "consumed"], False),
    ),
    "cron_deliveries": (("idx_cron_deliveries_session", ["target_session_id", "status", "created_at"], False),),
    "session_wal_entries": (
        ("idx_wal_entries_lookup", ["entry_kind", "session_id", "turn_ordinal"], False),
        ("idx_wal_entries_sess_seq", ["session_id", "sequence_order"], False),
    ),
    "session_wal_blobs": (("idx_session_wal_blobs_thread", ["record_kind", "thread_id", "checkpoint_ns"], False),),
    "subagent_runs": (("idx_subagent_runs_parent", ["parent_session_id", "created_at"], False),),
    "webhook_nonces": (("idx_webhook_nonces_seen_at", ["seen_at"], False),),
}


def _list_indexes_raw(bind: Any, table_name: str) -> set[str]:
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name == "sqlite":
        rows = bind.execute(
            sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :tbl"),
            {"tbl": table_name},
        ).fetchall()
    else:
        rows = bind.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE tablename = :tbl"),
            {"tbl": table_name},
        ).fetchall()
    return {str(r[0]) for r in rows if r and r[0]}


def _inspect_state() -> tuple[set[str], dict[str, set[str]], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return set(), {}, True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    indexes = {tbl: (_list_indexes_raw(bind, tbl) if tbl in tables else set()) for tbl in _TABLE_ORDER}
    return tables, indexes, False


def _create_table_by_name(table_name: str) -> None:
    if table_name == "turn_journals":
        op.create_table(
            "turn_journals",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("turn_id", sa.String(128), nullable=False),
            sa.Column("session_id", sa.String(128), nullable=False),
            sa.Column("sequence_num", sa.Integer(), nullable=False),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("lock_active", sa.Integer(), nullable=True),
            sa.Column("lock_reason", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
        )
    elif table_name == "shared_tasks":
        op.create_table(
            "shared_tasks",
            sa.Column("session_id", sa.String(128), nullable=False),
            sa.Column("team_id", sa.String(128), nullable=False),
            sa.Column("task_id", sa.String(128), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("owner_agent_id", sa.String(128), nullable=True),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("dependencies", sa.Text(), nullable=False),
            sa.Column("write_scope_paths", sa.Text(), nullable=False),
            sa.Column("lease_expires_at", sa.Float(), nullable=True),
            sa.Column("result_summary", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.Column("updated_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("session_id", "team_id", "task_id", name="pk_shared_tasks"),
        )
    elif table_name == "task_history":
        op.create_table(
            "task_history",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("session_id", sa.String(128), nullable=False),
            sa.Column("team_id", sa.String(128), nullable=False),
            sa.Column("task_id", sa.String(128), nullable=False),
            sa.Column("actor_agent_id", sa.String(128), nullable=True),
            sa.Column("from_status", sa.String(32), nullable=True),
            sa.Column("to_status", sa.String(32), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("action_details", sa.Text(), nullable=True),
            sa.Column("timestamp", sa.Float(), nullable=False),
        )
    elif table_name == "missions":
        op.create_table(
            "missions",
            sa.Column("mission_id", sa.String(64), primary_key=True),
            sa.Column("goal", sa.Text(), nullable=False),
            sa.Column("goal_hash", sa.String(64), nullable=False),
            sa.Column("archetype", sa.String(64), nullable=False),
            sa.Column("status", sa.String(40), nullable=False),
            sa.Column("origin_channel", sa.String(64), nullable=False),
            sa.Column("origin_chat_id", sa.String(128), nullable=False),
            sa.Column("criteria_json", sa.Text(), nullable=False),
            sa.Column("budget_json", sa.Text(), nullable=False),
            sa.Column("current_wave", sa.Integer(), nullable=False),
            sa.Column("no_improvement_waves", sa.Integer(), nullable=False),
            sa.Column("total_exploration_trials", sa.Integer(), nullable=False),
            sa.Column("holdout_audit_count", sa.Integer(), nullable=False),
            sa.Column("best_score", sa.Float(), nullable=False),
            sa.Column("paid_cost_usd", sa.Float(), nullable=False),
            sa.Column("free_tier_tokens", sa.Integer(), nullable=False),
            sa.Column("winning_profile_id", sa.String(128), nullable=True),
            sa.Column("deliverable_paths_json", sa.Text(), nullable=False),
            sa.Column("summary_text", sa.Text(), nullable=False),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.Column("updated_at", sa.String(64), nullable=False),
        )
    elif table_name == "mission_events":
        op.create_table(
            "mission_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "mission_id",
                sa.String(64),
                sa.ForeignKey("missions.mission_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_kind", sa.String(24), nullable=False),
            sa.Column("event_key", sa.String(128), nullable=True),
            sa.Column("wave_number", sa.Integer(), nullable=True),
            sa.Column("stage", sa.String(32), nullable=True),
            sa.Column("status", sa.String(32), nullable=True),
            sa.Column("consumed", sa.Integer(), nullable=False),
            sa.Column("passed_gate", sa.Integer(), nullable=False),
            sa.Column("sort_score", sa.Float(), nullable=True),
            sa.Column("drawdown_pct", sa.Float(), nullable=True),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.UniqueConstraint("mission_id", "event_kind", "event_key", name="uq_mission_events_kind_key"),
        )
    elif table_name == "cron_deliveries":
        op.create_table(
            "cron_deliveries",
            sa.Column("delivery_id", sa.String(64), primary_key=True),
            sa.Column("job_id", sa.String(64), nullable=False),
            sa.Column("target_session_id", sa.String(128), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.Column("delivered_at", sa.String(64), nullable=True),
        )
    elif table_name == "session_wal_entries":
        op.create_table(
            "session_wal_entries",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("entry_kind", sa.String(24), nullable=False),
            sa.Column("session_id", sa.String(128), nullable=False),
            sa.Column("turn_ordinal", sa.Integer(), nullable=False),
            sa.Column("sequence_order", sa.Float(), nullable=False),
            sa.Column("role", sa.String(32), nullable=True),
            sa.Column("tool_name", sa.String(128), nullable=True),
            sa.Column("content", sa.Text(), nullable=True),
            sa.Column("carrier_marker", sa.String(255), nullable=True),
            sa.Column("active", sa.Integer(), nullable=False),
            sa.Column("is_error", sa.Integer(), nullable=False),
            sa.Column("has_side_effects", sa.Integer(), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.Column("updated_at", sa.Float(), nullable=True),
        )
    elif table_name == "session_wal_blobs":
        op.create_table(
            "session_wal_blobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("record_kind", sa.String(16), nullable=False),
            sa.Column("thread_id", sa.String(128), nullable=False),
            sa.Column("checkpoint_ns", sa.String(128), nullable=False),
            sa.Column("checkpoint_id", sa.String(128), nullable=False),
            sa.Column("parent_checkpoint_id", sa.String(128), nullable=True),
            sa.Column("task_id", sa.String(128), nullable=False),
            sa.Column("idx", sa.Integer(), nullable=False),
            sa.Column("channel", sa.String(128), nullable=True),
            sa.Column("data_type", sa.String(64), nullable=False),
            sa.Column("data_blob", sa.LargeBinary(), nullable=False),
            sa.Column("metadata_type", sa.String(64), nullable=True),
            sa.Column("metadata_blob", sa.LargeBinary(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.UniqueConstraint(
                "record_kind",
                "thread_id",
                "checkpoint_ns",
                "checkpoint_id",
                "task_id",
                "idx",
                name="uq_session_wal_blobs_key",
            ),
        )
    elif table_name == "subagent_runs":
        op.create_table(
            "subagent_runs",
            sa.Column("run_id", sa.String(128), primary_key=True),
            sa.Column("parent_session_id", sa.String(128), nullable=False),
            sa.Column("role_name", sa.String(128), nullable=False),
            sa.Column("depth", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.Column("updated_at", sa.String(64), nullable=False),
            sa.Column("result_summary", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
    else:
        op.create_table(
            "webhook_nonces",
            sa.Column("nonce", sa.String(256), primary_key=True),
            sa.Column("seen_at", sa.Float(), nullable=False),
        )


def upgrade() -> None:
    """Create unified runtime store tables and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in _TABLE_ORDER:
        if offline or tbl not in tables:
            _create_table_by_name(tbl)
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, cols, is_unique in _TABLE_INDEXES[tbl]:
            if offline or idx_name not in tbl_indexes:
                op.create_index(idx_name, tbl, cols, unique=is_unique)


def downgrade() -> None:
    """Drop unified runtime store tables and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in reversed(_TABLE_ORDER):
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, _cols, _is_unique in reversed(_TABLE_INDEXES[tbl]):
            if offline or idx_name in tbl_indexes:
                op.drop_index(idx_name, table_name=tbl)
        if offline or tbl in tables:
            op.drop_table(tbl)
