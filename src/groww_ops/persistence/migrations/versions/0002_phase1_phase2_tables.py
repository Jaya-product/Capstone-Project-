"""Add Phase 1 (pii_refusal_events) and Phase 2 (official_sources, corpus_chunks) tables.

Revision ID: 0002_phase1_phase2_tables
Revises: 0001_baseline
Create Date: 2026-12-16
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_phase1_phase2_tables"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pii_refusal_events",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("loop", sa.String(length=32), nullable=False),
        sa.Column("category", sa.String(length=128), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "official_sources",
        sa.Column("id", sa.String(length=128), primary_key=True),
        sa.Column("url", sa.String(length=512), nullable=False, unique=True),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("scheme_id", sa.String(length=128), nullable=True),
        sa.Column("topics_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_hash", sa.String(length=128), nullable=True),
    )
    op.create_table(
        "corpus_chunks",
        sa.Column("id", sa.String(length=160), primary_key=True),
        sa.Column(
            "source_id",
            sa.String(length=128),
            sa.ForeignKey("official_sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("section_heading", sa.String(length=256), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=128), nullable=False),
        sa.Column("embedding_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("bm25_tokens_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("chunk_index", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_corpus_chunks_source_id", "corpus_chunks", ["source_id"])


def downgrade() -> None:
    op.drop_index("ix_corpus_chunks_source_id", table_name="corpus_chunks")
    op.drop_table("corpus_chunks")
    op.drop_table("official_sources")
    op.drop_table("pii_refusal_events")
