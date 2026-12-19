"""Add Phase 4 weekly loop tables (batches, reviews, runs, themes, trends, pulses, explainers).

Revision ID: 0004_phase4_weekly_tables
Revises: 0003_phase3_response_tables
Create Date: 2026-12-17
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_phase4_weekly_tables"
down_revision = "0003_phase3_response_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "review_batches",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("week_label", sa.String(length=16), nullable=False),
        sa.Column("file_hash", sa.String(length=128), nullable=False),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("week_label", "file_hash", name="uq_review_batches_week_hash"),
    )
    op.create_index("ix_review_batches_week_label", "review_batches", ["week_label"])
    op.create_index("ix_review_batches_file_hash", "review_batches", ["file_hash"])

    op.create_table(
        "play_store_reviews",
        sa.Column("review_id", sa.String(length=128), primary_key=True),
        sa.Column(
            "batch_id",
            sa.String(length=64),
            sa.ForeignKey("review_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("sanitized_text", sa.Text(), nullable=False),
        sa.Column("review_date", sa.Date(), nullable=False),
        sa.Column("quote_eligible", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_play_store_reviews_batch_id", "play_store_reviews", ["batch_id"])
    op.create_index("ix_play_store_reviews_review_date", "play_store_reviews", ["review_date"])

    op.create_table(
        "weekly_runs",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("week_label", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_weekly_runs_week_label", "weekly_runs", ["week_label"])
    op.create_index("ix_weekly_runs_status", "weekly_runs", ["status"])

    op.create_table(
        "weekly_themes",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("theme_name", sa.String(length=64), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("review_count", sa.Integer(), nullable=False),
        sa.Column("review_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("confusion_summary", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_weekly_themes_run_id", "weekly_themes", ["run_id"])

    op.create_table(
        "theme_trends",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("theme_name", sa.String(length=64), nullable=False),
        sa.Column("prev_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("delta", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("label", sa.String(length=16), nullable=False),
    )
    op.create_index("ix_theme_trends_run_id", "theme_trends", ["run_id"])

    op.create_table(
        "weekly_pulses",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("quotes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("actions_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("surfaced_questions_json", sa.Text(), nullable=False, server_default="[]"),
    )
    op.create_index("ix_weekly_pulses_run_id", "weekly_pulses", ["run_id"])

    op.create_table(
        "canonical_explainers",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=64),
            sa.ForeignKey("weekly_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("topic", sa.String(length=64), nullable=False),
        sa.Column("entities_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("bullets_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("source_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("evidence_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="STAGED"),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reuse_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_canonical_explainers_run_id", "canonical_explainers", ["run_id"])
    op.create_index("ix_canonical_explainers_topic", "canonical_explainers", ["topic"])
    op.create_index("ix_canonical_explainers_status", "canonical_explainers", ["status"])


def downgrade() -> None:
    op.drop_index("ix_canonical_explainers_status", table_name="canonical_explainers")
    op.drop_index("ix_canonical_explainers_topic", table_name="canonical_explainers")
    op.drop_index("ix_canonical_explainers_run_id", table_name="canonical_explainers")
    op.drop_table("canonical_explainers")
    op.drop_index("ix_weekly_pulses_run_id", table_name="weekly_pulses")
    op.drop_table("weekly_pulses")
    op.drop_index("ix_theme_trends_run_id", table_name="theme_trends")
    op.drop_table("theme_trends")
    op.drop_index("ix_weekly_themes_run_id", table_name="weekly_themes")
    op.drop_table("weekly_themes")
    op.drop_index("ix_weekly_runs_status", table_name="weekly_runs")
    op.drop_index("ix_weekly_runs_week_label", table_name="weekly_runs")
    op.drop_table("weekly_runs")
    op.drop_index("ix_play_store_reviews_review_date", table_name="play_store_reviews")
    op.drop_index("ix_play_store_reviews_batch_id", table_name="play_store_reviews")
    op.drop_table("play_store_reviews")
    op.drop_index("ix_review_batches_file_hash", table_name="review_batches")
    op.drop_index("ix_review_batches_week_label", table_name="review_batches")
    op.drop_table("review_batches")
