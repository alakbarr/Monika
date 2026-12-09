"""Add paired_devices, pairing_challenges, account_execution_leases, and onboarding_state tables.

Revision ID: 0010_paired_devices_and_node_leases
Revises: 0009_widen_model_provider_columns
Create Date: 2026-12-09 11:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_paired_devices_and_node_leases"
down_revision: Union[str, None] = "0009_widen_model_provider_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE_ORDER: tuple[str, ...] = (
    "paired_devices",
    "pairing_challenges",
    "account_execution_leases",
    "onboarding_state",
)

_TABLE_INDEXES: dict[str, tuple[tuple[str, list[str], bool], ...]] = {
    "paired_devices": (
        ("idx_paired_devices_token_hash", ["token_hash"], True),
        ("idx_paired_devices_revoked_at", ["revoked_at"], False),
    ),
    "pairing_challenges": (("idx_pairing_challenges_expires", ["expires_at"], False),),
    "account_execution_leases": (("idx_account_leases_expires", ["expires_at"], False),),
    "onboarding_state": (),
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
    if table_name == "paired_devices":
        op.create_table(
            "paired_devices",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("device_name", sa.String(120), nullable=False),
            sa.Column("platform", sa.String(24), nullable=False),
            sa.Column("token_salt", sa.String(64), nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False),
            sa.Column("public_key_b64", sa.String(128), nullable=True),
            sa.Column("push_token", sa.String(512), nullable=True),
            sa.Column("last_ip", sa.String(64), nullable=True),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
    elif table_name == "pairing_challenges":
        op.create_table(
            "pairing_challenges",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("otp_salt", sa.String(64), nullable=False),
            sa.Column("otp_hash", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    elif table_name == "account_execution_leases":
        op.create_table(
            "account_execution_leases",
            sa.Column("account_key", sa.String(160), primary_key=True),
            sa.Column("holder_node_id", sa.String(64), nullable=False),
            sa.Column("holder_node_tag", sa.String(8), nullable=False),
            sa.Column("holder_label", sa.String(120), nullable=False),
            sa.Column("holder_mode", sa.String(16), nullable=False),
            sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
    else:
        op.create_table(
            "onboarding_state",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("installation_tier", sa.String(16), nullable=False),
            sa.Column("deployment_mode", sa.String(24), nullable=False),
            sa.Column("steps_json", sa.JSON(), nullable=False),
            sa.Column("tour_completed", sa.Boolean(), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def upgrade() -> None:
    """Create remote device pairing, execution lease, and onboarding state tables idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in _TABLE_ORDER:
        if offline or tbl not in tables:
            _create_table_by_name(tbl)
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, cols, is_unique in _TABLE_INDEXES[tbl]:
            if offline or idx_name not in tbl_indexes:
                op.create_index(idx_name, tbl, cols, unique=is_unique)


def downgrade() -> None:
    """Drop remote device pairing, execution lease, and onboarding state tables idempotently."""
    tables, indexes, offline = _inspect_state()

    for tbl in reversed(_TABLE_ORDER):
        tbl_indexes = indexes.get(tbl, set())
        for idx_name, _cols, _is_unique in reversed(_TABLE_INDEXES[tbl]):
            if offline or idx_name in tbl_indexes:
                op.drop_index(idx_name, table_name=tbl)
        if offline or tbl in tables:
            op.drop_table(tbl)
