"""add harness_experience_records table

Revision ID: 0021_add_harness_experience_records
Revises: 0020_add_session_stream_index
Create Date: 2026-11-14 17:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021_add_harness_experience_records"
down_revision: Union[str, Sequence[str], None] = "0020_add_session_stream_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create harness_experience_records table and indexes if absent."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "harness_experience_records" not in existing_tables:
        op.create_table(
            "harness_experience_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("domain_slug", sa.String(length=128), nullable=False),
            sa.Column("run_id", sa.String(length=128), nullable=False),
            sa.Column("cue", sa.Text(), nullable=False),
            sa.Column("lesson", sa.Text(), nullable=False),
            sa.Column("evidence_json", sa.JSON(), nullable=False),
            sa.Column("tree_snapshot", sa.JSON(), nullable=False),
            sa.Column("composite_score", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("domain_slug", "run_id", name="uq_harness_exp_domain_run"),
        )
        op.create_index(
            "ix_harness_experience_records_domain_slug",
            "harness_experience_records",
            ["domain_slug"],
            unique=False,
        )
        op.create_index(
            "idx_harness_exp_domain_created",
            "harness_experience_records",
            ["domain_slug", "created_at"],
            unique=False,
        )
    else:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("harness_experience_records")}
        if "ix_harness_experience_records_domain_slug" not in existing_indexes:
            op.create_index(
                "ix_harness_experience_records_domain_slug",
                "harness_experience_records",
                ["domain_slug"],
                unique=False,
            )
        if "idx_harness_exp_domain_created" not in existing_indexes:
            op.create_index(
                "idx_harness_exp_domain_created",
                "harness_experience_records",
                ["domain_slug", "created_at"],
                unique=False,
            )


def downgrade() -> None:
    """Drop harness_experience_records table and indexes if present."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "harness_experience_records" in existing_tables:
        existing_indexes = {idx.get("name") for idx in insp.get_indexes("harness_experience_records")}
        if "idx_harness_exp_domain_created" in existing_indexes:
            op.drop_index("idx_harness_exp_domain_created", table_name="harness_experience_records")
        if "ix_harness_experience_records_domain_slug" in existing_indexes:
            op.drop_index("ix_harness_experience_records_domain_slug", table_name="harness_experience_records")
        op.drop_table("harness_experience_records")
