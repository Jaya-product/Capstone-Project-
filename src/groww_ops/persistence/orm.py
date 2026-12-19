"""SQLAlchemy ORM models for Phase 1-4 persistence."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from groww_ops.persistence.db import Base


class PIIRefusalEventORM(Base):
    """Content-free audit event recorded when PII is refused (D1)."""

    __tablename__ = "pii_refusal_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    loop: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OfficialSourceORM(Base):
    """Registered official fact source (AMC/AMFI/SEBI/Groww)."""

    __tablename__ = "official_sources"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    url: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    scheme_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    topics_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    content_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)

    chunks: Mapped[list[CorpusChunkORM]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class CorpusChunkORM(Base):
    """Section-aware chunk extracted from an official source."""

    __tablename__ = "corpus_chunks"

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    source_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("official_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    section_heading: Mapped[str] = mapped_column(String(256), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    embedding_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    bm25_tokens_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    source: Mapped[OfficialSourceORM] = relationship(back_populates="chunks")


class InvestorQuestionORM(Base):
    """Sanitized retail investor question entering the Response Loop."""

    __tablename__ = "investor_questions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sanitized_text: Mapped[str] = mapped_column(Text, nullable=False)
    cluster_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    route: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    claimed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    draft: Mapped[ReplyDraftORM | None] = relationship(
        back_populates="question", uselist=False, cascade="all, delete-orphan"
    )


class QuestionEventORM(Base):
    """Rolling-window frequency event for FACTUAL questions only."""

    __tablename__ = "question_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cluster_key: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class ReplyDraftORM(Base):
    """Compliance-checked reply draft for an investor question."""

    __tablename__ = "reply_drafts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    question_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("investor_questions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    draft_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    citation_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    footer: Mapped[str] = mapped_column(String(256), nullable=False)
    routing_note: Mapped[str] = mapped_column(Text, nullable=False)
    compliance_verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="PASS")
    reviewer_flags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_chunk_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    attempted_docs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    retrieval_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="TIER_2")
    canonical_explainer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    question: Mapped[InvestorQuestionORM] = relationship(back_populates="draft")
    versions: Mapped[list[DraftVersionORM]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="DraftVersionORM.version.asc()",
    )


class DraftVersionORM(Base):
    """Audit trail of every reply draft version."""

    __tablename__ = "draft_versions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    draft_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("reply_drafts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    edited_by: Mapped[str] = mapped_column(String(128), nullable=False)
    edited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    draft: Mapped[ReplyDraftORM] = relationship(back_populates="versions")


class ReviewBatchORM(Base):
    """Ingested weekly Play Store review batch deduplicated by (week_label, file_hash)."""

    __tablename__ = "review_batches"
    __table_args__ = (
        UniqueConstraint("week_label", "file_hash", name="uq_review_batches_week_hash"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    week_label: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    file_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    reviews: Mapped[list[PlayStoreReviewORM]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class PlayStoreReviewORM(Base):
    """Sanitized Play Store review row (never admitted into fact registry)."""

    __tablename__ = "play_store_reviews"

    review_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    batch_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("review_batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    sanitized_text: Mapped[str] = mapped_column(Text, nullable=False)
    review_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    quote_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    batch: Mapped[ReviewBatchORM] = relationship(back_populates="reviews")


class WeeklyRunORM(Base):
    """Execution record for a Weekly Loop run (W01-W12)."""

    __tablename__ = "weekly_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    week_label: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    themes: Mapped[list[WeeklyThemeORM]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="WeeklyThemeORM.rank.asc()",
    )
    trends: Mapped[list[ThemeTrendORM]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    pulse: Mapped[WeeklyPulseORM | None] = relationship(
        back_populates="run", uselist=False, cascade="all, delete-orphan"
    )
    explainers: Mapped[list[CanonicalExplainerORM]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    approval_actions: Mapped[list[ApprovalActionORM]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class WeeklyThemeORM(Base):
    """Anchored review theme produced by a WeeklyRun."""

    __tablename__ = "weekly_themes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    theme_name: Mapped[str] = mapped_column(String(64), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    review_count: Mapped[int] = mapped_column(Integer, nullable=False)
    review_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    confusion_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")

    run: Mapped[WeeklyRunORM] = relationship(back_populates="themes")


class ThemeTrendORM(Base):
    """Week-over-week theme count & share delta."""

    __tablename__ = "theme_trends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    theme_name: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    label: Mapped[str] = mapped_column(String(16), nullable=False)

    run: Mapped[WeeklyRunORM] = relationship(back_populates="trends")


class WeeklyPulseORM(Base):
    """One-page weekly product pulse (<=250 words, 3 quotes, 3 actions)."""

    __tablename__ = "weekly_pulses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    markdown: Mapped[str] = mapped_column(Text, nullable=False)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False)
    quotes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    actions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    surfaced_questions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    run: Mapped[WeeklyRunORM] = relationship(back_populates="pulse")


class CanonicalExplainerORM(Base):
    """Grounded canonical explainer candidate/active record built from >=2 official sources."""

    __tablename__ = "canonical_explainers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    topic: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entities_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    bullets_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    source_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="STAGED", index=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reuse_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    run: Mapped[WeeklyRunORM] = relationship(back_populates="explainers")


class ApprovalActionORM(Base):
    """Isolated human approval gate record for one Weekly Loop side effect."""

    __tablename__ = "approval_actions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("weekly_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_label: Mapped[str] = mapped_column(String(256), nullable=False)
    payload_preview: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    run: Mapped[WeeklyRunORM] = relationship(back_populates="approval_actions")
