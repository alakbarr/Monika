"""Add autonomous executive orchestration control plane tables.

Revision ID: 0012_autonomous_orchestration_control_plane
Revises: 0011_unify_runtime_stores
Create Date: 2026-12-18 07:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_autonomous_orchestration_control_plane"
down_revision: Union[str, None] = "0011_unify_runtime_stores"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_ORDER: tuple[str, ...] = (
    "orchestration_leases",
    "agent_directives",
    "autonomous_incidents",
    "proactive_proposals",
    "agent_feedback_records",
)

_TABLE_INDEXES: dict[str, tuple[tuple[str, list[str], bool], ...]] = {
    "orchestration_leases": (("idx_orch_lease_expires", ["expires_at"], False),),
    "agent_directives": (
        ("idx_agent_directives_group_status", ["group_id", "status", "created_at"], False),
        ("idx_agent_directives_status_prio", ["status", "priority", "created_at"], False),
    ),
    "autonomous_incidents": (("idx_auto_incidents_status_sev", ["status", "severity", "last_seen_at"], False),),
    "proactive_proposals": (("idx_proactive_proposals_status_prio", ["status", "priority", "created_at"], False),),
    "agent_feedback_records": (
        ("idx_agent_fb_group_created", ["group_id", "created_at"], False),
        ("idx_agent_fb_role_created", ["target_role", "created_at"], False),
    ),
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
    if table_name == "orchestration_leases":
        op.create_table(
            "orchestration_leases",
            sa.Column("lease_key", sa.String(64), primary_key=True),
            sa.Column("owner_id", sa.String(128), nullable=False),
            sa.Column("fencing_token", sa.Integer(), nullable=False),
            sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
        )
    elif table_name == "agent_directives":
        op.create_table(
            "agent_directives",
            sa.Column("directive_id", sa.String(64), primary_key=True),
            sa.Column("group_id", sa.String(64), nullable=False),
            sa.Column("target_role", sa.String(64), nullable=False),
            sa.Column("issuer_role", sa.String(64), nullable=False),
            sa.Column("objective", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("fencing_token", sa.Integer(), nullable=False),
            sa.Column("priority", sa.Integer(), nullable=False),
            sa.Column("hop_count", sa.Integer(), nullable=False),
            sa.Column("revision_count", sa.Integer(), nullable=False),
            sa.Column("parent_directive_id", sa.String(64), nullable=True),
            sa.Column("eval_mode", sa.String(32), nullable=False),
            sa.Column("result_summary", sa.Text(), nullable=True),
            sa.Column("error_text", sa.Text(), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("idempotency_key", name="uq_agent_directives_idempotency_key"),
        )
    elif table_name == "autonomous_incidents":
        op.create_table(
            "autonomous_incidents",
            sa.Column("incident_id", sa.String(64), primary_key=True),
            sa.Column("fingerprint", sa.String(160), nullable=False),
            sa.Column("severity", sa.String(8), nullable=False),
            sa.Column("tier", sa.Integer(), nullable=False),
            sa.Column("component", sa.String(128), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("occurrence_count", sa.Integer(), nullable=False),
            sa.Column("actions_taken_json", sa.Text(), nullable=True),
            sa.Column("resolution_notes", sa.Text(), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("fingerprint", name="uq_autonomous_incidents_fingerprint"),
        )
    elif table_name == "proactive_proposals":
        op.create_table(
            "proactive_proposals",
            sa.Column("proposal_id", sa.String(64), primary_key=True),
            sa.Column("group_id", sa.String(64), nullable=False),
            sa.Column("proposer_role", sa.String(64), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("rationale", sa.Text(), nullable=False),
            sa.Column("proposed_action_json", sa.Text(), nullable=True),
            sa.Column("priority", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("decided_by", sa.String(64), nullable=True),
            sa.Column("decision_notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        )
    else:
        op.create_table(
            "agent_feedback_records",
            sa.Column("feedback_id", sa.String(64), primary_key=True),
            sa.Column("group_id", sa.String(64), nullable=False),
            sa.Column("target_role", sa.String(64), nullable=False),
            sa.Column("verdict", sa.String(32), nullable=False),
            sa.Column("feedback_summary", sa.Text(), nullable=False),
            sa.Column("eval_source", sa.String(32), nullable=False),
            sa.Column("directive_id", sa.String(64), nullable=True),
            sa.Column("report_id", sa.Integer(), nullable=True),
            sa.Column("memory_key", sa.String(128), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )


def upgrade() -> None:
    """Create autonomous orchestration control plane tables and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in _TABLE_ORDER:
        if offline or tbl not in tables:
            _create_table_by_name(tbl)
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, cols, is_unique in _TABLE_INDEXES[tbl]:
            if offline or idx_name not in tbl_indexes:
                op.create_index(idx_name, tbl, cols, unique=is_unique)


def downgrade() -> None:
    """Drop autonomous orchestration control plane tables and indexes idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in reversed(_TABLE_ORDER):
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, _cols, _is_unique in reversed(_TABLE_INDEXES[tbl]):
            if offline or idx_name in tbl_indexes:
                op.drop_index(idx_name, table_name=tbl)
        if offline or tbl in tables:
            op.drop_table(tbl)
