"""Add Phase 7 queue locking & timeout recovery fields on investor_questions.

Revision ID: 0006_phase7_queue_locking_fields
Revises: 0005_phase6_approval_actions
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_phase7_queue_locking_fields"
down_revision = "0005_phase6_approval_actions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("investor_questions") as batch_op:
        batch_op.add_column(
            sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("claimed_by", sa.String(length=128), nullable=True))
    op.create_index(
        "ix_investor_questions_processing_started_at",
        "investor_questions",
        ["processing_started_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_investor_questions_processing_started_at",
        table_name="investor_questions",
    )
    with op.batch_alter_table("investor_questions") as batch_op:
        batch_op.drop_column("claimed_by")
        batch_op.drop_column("processing_started_at")
