"""Initial baseline schema placeholder (Phase 0).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-15
"""
from __future__ import annotations

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Phase 0 baseline revision; domain tables are added in Phases 2-6."""


def downgrade() -> None:
    """Revert Phase 0 baseline revision."""
