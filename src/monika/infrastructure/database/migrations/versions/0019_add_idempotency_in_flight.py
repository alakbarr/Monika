"""add idempotency_in_flight table

Revision ID: 0019_add_idempotency_in_flight
Revises: 0018_add_technical_indicators_unique_constraint
Create Date: 2026-11-13 06:46:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019_add_idempotency_in_flight"
down_revision: Union[str, Sequence[str], None] = "0018_add_technical_indicators_unique_constraint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create idempotency_in_flight table and expiration index if absent."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "idempotency_in_flight" not in existing_tables:
        op.create_table(
            "idempotency_in_flight",
            sa.Column("idempotency_key", sa.String(length=128), primary_key=True, nullable=False),
            sa.Column("symbol", sa.String(length=32), nullable=False),
            sa.Column("action", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("ticket", sa.BigInteger(), nullable=True),
            sa.Column("payload_hash", sa.String(length=64), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_idempotency_in_flight_expires",
            "idempotency_in_flight",
            ["expires_at"],
            unique=False,
        )
    else:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("idempotency_in_flight")}
        if "ix_idempotency_in_flight_expires" not in existing_indexes:
            op.create_index(
                "ix_idempotency_in_flight_expires",
                "idempotency_in_flight",
                ["expires_at"],
                unique=False,
            )


def downgrade() -> None:
    """Drop idempotency_in_flight table and index if present."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "idempotency_in_flight" in existing_tables:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("idempotency_in_flight")}
        if "ix_idempotency_in_flight_expires" in existing_indexes:
            op.drop_index("ix_idempotency_in_flight_expires", table_name="idempotency_in_flight")
        op.drop_table("idempotency_in_flight")
