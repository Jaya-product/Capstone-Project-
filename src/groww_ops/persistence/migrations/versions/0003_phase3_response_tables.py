"""Add Phase 3 response loop tables (questions, events, reply_drafts, draft_versions).

Revision ID: 0003_phase3_response_tables
Revises: 0002_phase1_phase2_tables
Create Date: 2026-12-17
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_phase3_response_tables"
down_revision = "0002_phase1_phase2_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "investor_questions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("sanitized_text", sa.Text(), nullable=False),
        sa.Column("cluster_key", sa.String(length=160), nullable=True),
        sa.Column("route", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_investor_questions_cluster_key", "investor_questions", ["cluster_key"])
    op.create_index("ix_investor_questions_status", "investor_questions", ["status"])

    op.create_table(
        "question_events",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("cluster_key", sa.String(length=160), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_question_events_cluster_key", "question_events", ["cluster_key"])
    op.create_index("ix_question_events_occurred_at", "question_events", ["occurred_at"])

    op.create_table(
        "reply_drafts",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "question_id",
            sa.String(length=64),
            sa.ForeignKey("investor_questions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("draft_text", sa.Text(), nullable=False),
        sa.Column("source_id", sa.String(length=128), nullable=True),
        sa.Column("citation_url", sa.String(length=512), nullable=True),
        sa.Column("footer", sa.String(length=256), nullable=False),
        sa.Column("routing_note", sa.Text(), nullable=False),
        sa.Column(
            "compliance_verdict",
            sa.String(length=32),
            nullable=False,
            server_default="PASS",
        ),
        sa.Column("reviewer_flags_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("evidence_chunk_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("attempted_docs_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("retrieval_mode", sa.String(length=32), nullable=False, server_default="TIER_2"),
        sa.Column("canonical_explainer_id", sa.String(length=64), nullable=True),
    )
    op.create_index("ix_reply_drafts_question_id", "reply_drafts", ["question_id"])
    op.create_index("ix_reply_drafts_status", "reply_drafts", ["status"])

    op.create_table(
        "draft_versions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "draft_id",
            sa.String(length=64),
            sa.ForeignKey("reply_drafts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("edited_by", sa.String(length=128), nullable=False),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_draft_versions_draft_id", "draft_versions", ["draft_id"])


def downgrade() -> None:
    op.drop_index("ix_draft_versions_draft_id", table_name="draft_versions")
    op.drop_table("draft_versions")
    op.drop_index("ix_reply_drafts_status", table_name="reply_drafts")
    op.drop_index("ix_reply_drafts_question_id", table_name="reply_drafts")
    op.drop_table("reply_drafts")
    op.drop_index("ix_question_events_occurred_at", table_name="question_events")
    op.drop_index("ix_question_events_cluster_key", table_name="question_events")
    op.drop_table("question_events")
    op.drop_index("ix_investor_questions_status", table_name="investor_questions")
    op.drop_index("ix_investor_questions_cluster_key", table_name="investor_questions")
    op.drop_table("investor_questions")
