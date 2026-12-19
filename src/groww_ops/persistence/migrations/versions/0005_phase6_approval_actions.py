"""Add Phase 6 approval_actions table for isolated MCP/activation gating.

Revision ID: 0005_phase6_approval_actions
Revises: 0004_phase4_weekly_tables
Create Date: 2026-12-18
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_phase6_approval_actions"
down_revision = "0004_phase4_weekly_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approval_actions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("target_label", sa.String(length=256), nullable=False),
        sa.Column("payload_preview", sa.Text(), nullable=False),
        sa.Column("payload_hash", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_approval_actions_run_id", "approval_actions", ["run_id"])
    op.create_index("ix_approval_actions_action_type", "approval_actions", ["action_type"])
    op.create_index("ix_approval_actions_entity_id", "approval_actions", ["entity_id"])
    op.create_index(
        "ix_approval_actions_idempotency_key", "approval_actions", ["idempotency_key"]
    )
    op.create_index("ix_approval_actions_status", "approval_actions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_approval_actions_status", table_name="approval_actions")
    op.drop_index("ix_approval_actions_idempotency_key", table_name="approval_actions")
    op.drop_index("ix_approval_actions_entity_id", table_name="approval_actions")
    op.drop_index("ix_approval_actions_action_type", table_name="approval_actions")
    op.drop_index("ix_approval_actions_run_id", table_name="approval_actions")
    op.drop_table("approval_actions")
