"""Core Pydantic domain entities and value objects."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from groww_ops.domain.states import (
    ApprovalActionStatus,
    DraftStatus,
    ExplainerStatus,
    QuestionStatus,
    WeeklyRunStatus,
)


class QuestionRoute(StrEnum):
    FACTUAL = "FACTUAL"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    ACCOUNT_HANDOFF = "ACCOUNT_HANDOFF"
    OFF_TOPIC = "OFF_TOPIC"


class ScopeCategory(StrEnum):
    ADVICE = "ADVICE"
    COMPARISON = "COMPARISON"
    RETURN_CALC = "RETURN_CALC"
    ACCOUNT_SPECIFIC = "ACCOUNT_SPECIFIC"
    OFF_TOPIC = "OFF_TOPIC"
    FACTUAL = "FACTUAL"


class RetrievalMode(StrEnum):
    TIER_2 = "TIER_2"
    CANONICAL_REUSE = "CANONICAL_REUSE"
    NONE = "NONE"


class TrendLabel(StrEnum):
    UP = "UP"
    DOWN = "DOWN"
    NEW = "NEW"
    FLAT = "FLAT"


class ActionType(StrEnum):
    DOC_APPEND_PULSE = "DOC_APPEND_PULSE"
    DOC_APPEND_EXPLAINER = "DOC_APPEND_EXPLAINER"
    GMAIL_DRAFT_PULSE = "GMAIL_DRAFT_PULSE"
    GMAIL_DRAFT_EXPLAINER = "GMAIL_DRAFT_EXPLAINER"
    EXPLAINER_ACTIVATE = "EXPLAINER_ACTIVATE"


class SourceCategory(StrEnum):
    AMC = "AMC"
    AMFI = "AMFI"
    SEBI = "SEBI"
    GROWW = "GROWW"


class OfficialSource(BaseModel):
    id: str
    url: str
    title: str
    category: SourceCategory
    scheme_id: str | None = None
    topics: list[str] = Field(default_factory=list)
    required: bool = False
    last_checked_at: datetime | None = None
    content_hash: str | None = None


class CorpusChunk(BaseModel):
    id: str
    source_id: str
    section_heading: str
    text: str
    content_hash: str
    embedding: list[float] = Field(default_factory=list)
    bm25_tokens: list[str] = Field(default_factory=list)
    chunk_index: int = 0


class EvidenceRef(BaseModel):
    chunk_id: str
    source_id: str
    snippet: str
    url: str | None = None


class InvestorQuestion(BaseModel):
    id: str
    sanitized_text: str
    cluster_key: str | None = None
    route: QuestionRoute | None = None
    status: QuestionStatus = QuestionStatus.QUEUED
    created_at: datetime
    processing_started_at: datetime | None = None
    claimed_by: str | None = None


class ReplyDraft(BaseModel):
    id: str
    question_id: str
    status: DraftStatus = DraftStatus.DRAFT_READY
    version: int = 1
    draft_text: str
    source_id: str | None = None
    citation_url: str | None = None
    footer: str
    routing_note: str
    compliance_verdict: str = "PASS"
    reviewer_flags: list[str] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    attempted_docs: list[str] = Field(default_factory=list)
    retrieval_mode: RetrievalMode = RetrievalMode.TIER_2
    canonical_explainer_id: str | None = None


class Review(BaseModel):
    review_id: str
    batch_id: str
    rating: int = Field(ge=1, le=5)
    sanitized_text: str
    review_date: date
    quote_eligible: bool = True


class ReviewBatch(BaseModel):
    """Metadata for an ingested weekly Play Store review CSV batch."""

    id: str
    week_label: str
    file_hash: str
    loaded_at: datetime
    row_count: int = Field(ge=0)


class Theme(BaseModel):
    id: str
    run_id: str
    theme_name: str
    rank: int = Field(ge=1, le=5)
    review_count: int = Field(ge=0)
    review_ids: list[str] = Field(default_factory=list)
    confusion_summary: str = ""


class ThemeTrend(BaseModel):
    run_id: str
    theme_name: str
    prev_count: int = 0
    count: int = 0
    delta: int = 0
    label: TrendLabel


class WeeklyPulse(BaseModel):
    id: str
    run_id: str
    markdown: str
    word_count: int = Field(ge=0)
    quotes: list[dict[str, str]] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    surfaced_questions: list[dict[str, object]] = Field(default_factory=list)


class CanonicalExplainer(BaseModel):
    id: str
    run_id: str
    topic: str
    entities: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    status: ExplainerStatus = ExplainerStatus.STAGED
    approved_at: datetime | None = None
    reuse_count: int = Field(default=0, ge=0)


class ApprovalAction(BaseModel):
    id: str
    run_id: str
    action_type: ActionType
    entity_id: str
    target_label: str
    payload_preview: str
    payload_hash: str
    idempotency_key: str
    status: ApprovalActionStatus = ApprovalActionStatus.PENDING
    error: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    executed_at: datetime | None = None


class WeeklyRun(BaseModel):
    id: str
    week_label: str
    status: WeeklyRunStatus = WeeklyRunStatus.PENDING
    triggered_at: datetime
    completed_at: datetime | None = None
    error: str | None = None


class PIIRefusalEvent(BaseModel):
    """Content-free audit record for PII refusals (D1)."""

    id: str
    loop: str
    category: str
    occurred_at: datetime


class QuestionEvent(BaseModel):
    """Frequency tracker event recorded for FACTUAL questions only."""

    id: str
    cluster_key: str
    occurred_at: datetime


class DraftVersion(BaseModel):
    """Immutable edit/creation version history entry for a ReplyDraft."""

    id: str
    draft_id: str
    version: int = Field(ge=1)
    text: str
    edited_by: str
    edited_at: datetime
