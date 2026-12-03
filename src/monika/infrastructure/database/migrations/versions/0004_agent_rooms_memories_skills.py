"""Add agent_group_messages, agent_task_reports, agent_memories, and skill_consumer_bindings tables.

Revision ID: 0004_agent_rooms_memories_skills
Revises: 0003_position_exit_columns
Create Date: 2026-12-04 03:45:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_agent_rooms_memories_skills"
down_revision: Union[str, None] = "0003_position_exit_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _inspect_schema() -> tuple[set[str], dict[str, set[str]], bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return set(), {}, True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    indexes: dict[str, set[str]] = {}
    for tbl in (
        "agent_group_messages",
        "agent_task_reports",
        "agent_memories",
        "skill_consumer_bindings",
    ):
        if tbl in tables:
            indexes[tbl] = {str(idx.get("name")) for idx in insp.get_indexes(tbl) if idx.get("name")}
        else:
            indexes[tbl] = set()
    return tables, indexes, False


def _ensure_index(
    name: str,
    table_name: str,
    columns: list[str],
    existing_indexes: dict[str, set[str]],
    offline: bool,
) -> None:
    if offline or name not in existing_indexes.get(table_name, set()):
        op.create_index(name, table_name, columns, unique=False)


def _drop_index_if_exists(
    name: str,
    table_name: str,
    existing_indexes: dict[str, set[str]],
    offline: bool,
) -> None:
    if offline or name in existing_indexes.get(table_name, set()):
        op.drop_index(name, table_name=table_name)


def upgrade() -> None:
    tables, indexes, offline = _inspect_schema()

    if offline or "agent_group_messages" not in tables:
        op.create_table(
            "agent_group_messages",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("group_id", sa.String(length=64), nullable=False),
            sa.Column("sender_role", sa.String(length=64), nullable=False),
            sa.Column("sender_type", sa.String(length=32), nullable=False, server_default="agent"),
            sa.Column("target_role", sa.String(length=64), nullable=True),
            sa.Column("message_type", sa.String(length=32), nullable=False, server_default="chat"),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("cycle_id", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    _ensure_index("idx_agm_group_created", "agent_group_messages", ["group_id", "created_at"], indexes, offline)
    _ensure_index("idx_agm_sender_role", "agent_group_messages", ["sender_role"], indexes, offline)
    _ensure_index("idx_agm_cycle_id", "agent_group_messages", ["cycle_id"], indexes, offline)

    if offline or "agent_task_reports" not in tables:
        op.create_table(
            "agent_task_reports",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("group_id", sa.String(length=64), nullable=False),
            sa.Column("agent_role", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="completed"),
            sa.Column("symbol", sa.String(length=32), nullable=True),
            sa.Column("cycle_id", sa.String(length=64), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    _ensure_index("idx_atr_group_created", "agent_task_reports", ["group_id", "created_at"], indexes, offline)
    _ensure_index("idx_atr_role_created", "agent_task_reports", ["agent_role", "created_at"], indexes, offline)

    if offline or "agent_memories" not in tables:
        op.create_table(
            "agent_memories",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("agent_id", sa.String(length=64), nullable=False),
            sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
            sa.Column("key", sa.String(length=128), nullable=False),
            sa.Column("value", sa.Text(), nullable=False),
            sa.Column("source", sa.String(length=32), nullable=False, server_default="user"),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("agent_id", "category", "key", name="uq_agent_memories_agent_cat_key"),
        )
    _ensure_index("idx_agent_mem_agent_active", "agent_memories", ["agent_id", "is_active"], indexes, offline)

    if offline or "skill_consumer_bindings" not in tables:
        op.create_table(
            "skill_consumer_bindings",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("skill_slug", sa.String(length=128), nullable=False),
            sa.Column("agent_role", sa.String(length=64), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("updated_by", sa.String(length=64), nullable=False, server_default="admin"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("skill_slug", "agent_role", name="uq_skill_consumer_slug_role"),
        )
    _ensure_index("idx_scb_role_enabled", "skill_consumer_bindings", ["agent_role", "enabled"], indexes, offline)


def downgrade() -> None:
    tables, indexes, offline = _inspect_schema()

    if offline or "skill_consumer_bindings" in tables:
        _drop_index_if_exists("idx_scb_role_enabled", "skill_consumer_bindings", indexes, offline)
        op.drop_table("skill_consumer_bindings")

    if offline or "agent_memories" in tables:
        _drop_index_if_exists("idx_agent_mem_agent_active", "agent_memories", indexes, offline)
        op.drop_table("agent_memories")

    if offline or "agent_task_reports" in tables:
        _drop_index_if_exists("idx_atr_role_created", "agent_task_reports", indexes, offline)
        _drop_index_if_exists("idx_atr_group_created", "agent_task_reports", indexes, offline)
        op.drop_table("agent_task_reports")

    if offline or "agent_group_messages" in tables:
        _drop_index_if_exists("idx_agm_cycle_id", "agent_group_messages", indexes, offline)
        _drop_index_if_exists("idx_agm_sender_role", "agent_group_messages", indexes, offline)
        _drop_index_if_exists("idx_agm_group_created", "agent_group_messages", indexes, offline)
        op.drop_table("agent_group_messages")
