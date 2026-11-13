"""add session_stream_index table

Revision ID: 0020_add_session_stream_index
Revises: 0019_add_idempotency_in_flight
Create Date: 2026-11-13 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020_add_session_stream_index"
down_revision: Union[str, Sequence[str], None] = "0019_add_idempotency_in_flight"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create session_stream_index table and indexes if absent."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "session_stream_index" not in existing_tables:
        op.create_table(
            "session_stream_index",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("session_id", sa.String(length=64), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("turn_id", sa.String(length=64), nullable=False),
            sa.Column("byte_offset", sa.BigInteger(), nullable=False),
            sa.Column("epoch", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("session_id", "seq", "epoch", name="uq_session_stream_idx_seq"),
        )
        op.create_index("ix_session_stream_index_session_id", "session_stream_index", ["session_id"], unique=False)
        op.create_index("idx_session_stream_idx_sess_seq", "session_stream_index", ["session_id", "seq"], unique=False)
    else:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("session_stream_index")}
        if "idx_session_stream_idx_sess_seq" not in existing_indexes:
            op.create_index(
                "idx_session_stream_idx_sess_seq", "session_stream_index", ["session_id", "seq"], unique=False
            )


def downgrade() -> None:
    """Drop session_stream_index table and indexes if present."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "session_stream_index" in existing_tables:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("session_stream_index")}
        if "idx_session_stream_idx_sess_seq" in existing_indexes:
            op.drop_index("idx_session_stream_idx_sess_seq", table_name="session_stream_index")
        if "ix_session_stream_index_session_id" in existing_indexes:
            op.drop_index("ix_session_stream_index_session_id", table_name="session_stream_index")
        op.drop_table("session_stream_index")
