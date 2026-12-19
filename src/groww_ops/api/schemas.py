"""Pydantic API request and response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from groww_ops.domain.models import (
    ActionType,
    QuestionRoute,
    RetrievalMode,
    SourceCategory,
    TrendLabel,
)
from groww_ops.domain.states import (
    ApprovalActionStatus,
    DraftStatus,
    ExplainerStatus,
    QuestionStatus,
    WeeklyRunStatus,
)


class SourceItemResponse(BaseModel):
    """Single official source entry returned by GET /api/sources."""

    id: str
    url: str
    title: str
    category: SourceCategory
    scheme_id: str | None = None
    topics: list[str] = Field(default_factory=list)
    required: bool = False
    last_checked_at: datetime | None = None
    content_hash: str | None = None
    chunk_count: int = 0


class SourcesListResponse(BaseModel):
    """Registry list payload for the Sources Panel."""

    total: int
    sources: list[SourceItemResponse]


class ClaimEvidenceResponse(BaseModel):
    """Single claim-level evidence chunk resolved to an official URL."""

    chunk_id: str
    source_id: str
    source_title: str
    section_heading: str
    snippet: str
    url: str
    category: SourceCategory
    last_checked_at: datetime | None = None


class ClaimProvenanceResponse(BaseModel):
    """Response payload for GET /api/sources/claims/{draft_id}."""

    draft_id: str
    question_id: str
    draft_text: str
    source_id: str | None = None
    source_title: str | None = None
    citation_url: str | None = None
    category: SourceCategory | None = None
    last_checked_at: datetime | None = None
    retrieval_mode: RetrievalMode
    attempted_docs: list[str] = Field(default_factory=list)
    evidence: list[ClaimEvidenceResponse] = Field(default_factory=list)


class IngestQuestionRequest(BaseModel):
    """Payload for POST /api/queue/ingest."""

    model_config = ConfigDict(extra="forbid")

    question_text: str = Field(min_length=1, max_length=2000)
    question_id: str | None = Field(default=None, max_length=64)


class EditDraftRequest(BaseModel):
    """Payload for PATCH /api/queue/{id}/draft."""

    model_config = ConfigDict(extra="forbid")

    draft_text: str = Field(min_length=1, max_length=4000)
    expected_version: int | None = Field(default=None, ge=1)


class ApproveDraftRequest(BaseModel):
    """Payload for POST /api/queue/{id}/approve."""

    model_config = ConfigDict(extra="forbid")

    override: bool = False


class DraftVersionResponse(BaseModel):
    """Single historical version of a ReplyDraft."""

    id: str
    draft_id: str
    version: int
    text: str
    edited_by: str
    edited_at: datetime


class ReplyDraftResponse(BaseModel):
    """ReplyDraft fields exposed in Queue API responses."""

    id: str
    question_id: str
    status: DraftStatus
    version: int
    draft_text: str
    source_id: str | None = None
    citation_url: str | None = None
    footer: str
    routing_note: str
    compliance_verdict: str
    reviewer_flags: list[str] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    attempted_docs: list[str] = Field(default_factory=list)
    retrieval_mode: RetrievalMode
    canonical_explainer_id: str | None = None


class QueueItemResponse(BaseModel):
    """Combined question + draft + versions item returned by Queue endpoints."""

    id: str
    question_id: str
    sanitized_text: str
    cluster_key: str | None = None
    route: QuestionRoute | None = None
    status: QuestionStatus
    created_at: datetime
    draft: ReplyDraftResponse
    versions: list[DraftVersionResponse] = Field(default_factory=list)


class QueueListResponse(BaseModel):
    """List payload for GET /api/queue."""

    total: int
    items: list[QueueItemResponse]


# --- Phase 4: Weekly Loop & Review Trace Schemas ---


class WeeklyRunTriggerRequest(BaseModel):
    """Optional payload for POST /api/weekly/run."""

    model_config = ConfigDict(extra="forbid")

    week_label: str | None = Field(default=None, max_length=16)
    seed: int = Field(default=42, ge=0, le=1_000_000)


class WeeklyRunTriggerResponse(BaseModel):
    """202 Accepted response for POST /api/weekly/run."""

    run_id: str
    week_label: str
    status: WeeklyRunStatus


class WeeklyRunResponse(BaseModel):
    """WeeklyRun metadata."""

    id: str
    week_label: str
    status: WeeklyRunStatus
    triggered_at: datetime
    completed_at: datetime | None = None
    error: str | None = None


class WeeklyBatchStatsResponse(BaseModel):
    """Text-free aggregate batch counts for a weekly run."""

    week_label: str
    total_reviews: int = 0
    clusterable_reviews: int = 0
    short_excluded_count: int = 0
    redacted_count: int = 0


class WeeklyThemeResponse(BaseModel):
    """Ranked theme entry returned in WeeklyRunDetailResponse."""

    id: str
    run_id: str
    theme_name: str
    rank: int
    review_count: int
    review_ids: list[str] = Field(default_factory=list)
    confusion_summary: str = ""


class ThemeTrendResponse(BaseModel):
    """Week-over-week theme count & label."""

    run_id: str
    theme_name: str
    prev_count: int = 0
    count: int = 0
    delta: int = 0
    label: TrendLabel


class WeeklyPulseResponse(BaseModel):
    """Validated WeeklyPulse (<=250 words, 3 verbatim quotes, 3 actions)."""

    id: str
    run_id: str
    markdown: str
    word_count: int
    quotes: list[dict[str, str]] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    surfaced_questions: list[dict[str, object]] = Field(default_factory=list)


class ExplainerEvidenceResponse(BaseModel):
    """Evidence snippet backing a CanonicalExplainer."""

    chunk_id: str
    source_id: str
    snippet: str
    url: str | None = None


class CanonicalExplainerResponse(BaseModel):
    """CanonicalExplainer candidate/active payload."""

    id: str
    run_id: str
    topic: str
    origin_theme: str = ""
    week_label: str | None = None
    entities: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    evidence: list[ExplainerEvidenceResponse] = Field(default_factory=list)
    status: ExplainerStatus
    approved_at: datetime | None = None
    reuse_count: int = 0


class ExplainersListResponse(BaseModel):
    """List payload for GET /api/explainers."""

    total: int
    active_count: int = 0
    explainers: list[CanonicalExplainerResponse] = Field(default_factory=list)


class QuestionFrequencyItemResponse(BaseModel):
    """Rolling-window frequency row for a factual question cluster_key."""

    cluster_key: str
    count: int
    meets_threshold: bool
    latest_occurred_at: datetime | None = None


class QuestionFrequencyResponse(BaseModel):
    """Response payload for GET /api/questions/frequency."""

    window_days: int
    threshold: int
    as_of: datetime
    counts: list[QuestionFrequencyItemResponse] = Field(default_factory=list)
    threshold_hits: list[QuestionFrequencyItemResponse] = Field(default_factory=list)


class WeeklyRunDetailResponse(BaseModel):
    """Full run details for GET /api/weekly/runs/{id} and GET /api/weekly/latest."""

    run: WeeklyRunResponse
    batch_stats: WeeklyBatchStatsResponse | None = None
    themes: list[WeeklyThemeResponse] = Field(default_factory=list)
    trends: list[ThemeTrendResponse] = Field(default_factory=list)
    pulse: WeeklyPulseResponse | None = None
    explainer: CanonicalExplainerResponse | None = None


class WeeklyRunsListResponse(BaseModel):
    """List of weekly runs plus available CSV weeks (W01-W12)."""

    total: int
    available_weeks: list[str] = Field(default_factory=list)
    runs: list[WeeklyRunResponse] = Field(default_factory=list)


class ReviewTraceResponse(BaseModel):
    """Quote traceability response for GET /api/reviews/{review_id}."""

    review_id: str
    batch_id: str
    week_label: str | None = None
    rating: int
    sanitized_text: str
    review_date: str
    quote_eligible: bool


# --- Phase 6: Approval Gate & MCP Schemas ---


class ApprovalActionResponse(BaseModel):
    """Single isolated ApprovalAction record exposed by /api/approvals."""

    id: str
    run_id: str
    action_type: ActionType
    entity_id: str
    target_label: str
    payload_preview: str
    payload_hash: str
    idempotency_key: str
    status: ApprovalActionStatus
    error: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    executed_at: datetime | None = None


class ApprovalsListResponse(BaseModel):
    """Overview payload for GET /api/approvals and the Approval Screen."""

    mcp_mode: Literal["dryrun", "live"]
    google_doc_id_configured: bool = False
    latest_run_id: str | None = None
    latest_run_week: str | None = None
    latest_run_status: WeeklyRunStatus | None = None
    total: int = 0
    pending_count: int = 0
    actions: list[ApprovalActionResponse] = Field(default_factory=list)


# --- Phase 7: Auth, RBAC, Admin & Tracing Schemas ---


class LoginRequest(BaseModel):
    """Payload for POST /api/auth/login."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class AdminLoginRequest(BaseModel):
    """Payload for POST /api/auth/admin-login."""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=128)


class AuthUserResponse(BaseModel):
    """Authenticated user principal."""

    username: str
    role: Literal["reviewer", "admin"]
    demo_mode: bool = False


class LoginResponse(BaseModel):
    """Response payload for POST /api/auth/login."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthUserResponse


class CorpusRefreshRequest(BaseModel):
    """Optional payload for POST /api/admin/corpus/refresh."""

    model_config = ConfigDict(extra="forbid")

    source_ids: list[str] | None = None


class RefreshAlertResponse(BaseModel):
    """Single source refresh failure alert."""

    source_id: str
    url: str
    reason: str


class CorpusRefreshResponse(BaseModel):
    """Response payload for POST /api/admin/corpus/refresh."""

    checked_count: int = 0
    unchanged_count: int = 0
    updated_count: int = 0
    failed_count: int = 0
    stale_explainer_ids: list[str] = Field(default_factory=list)
    alerts: list[RefreshAlertResponse] = Field(default_factory=list)


class TraceEventResponse(BaseModel):
    """ID-and-count-only trace event exported by GET /api/admin/traces."""

    trace_id: str
    event_name: str
    occurred_at: datetime
    status: str | None = None
    actor_role: str | None = None
    ids: dict[str, str] = Field(default_factory=dict)
    counts: dict[str, int] = Field(default_factory=dict)


class TraceExportResponse(BaseModel):
    """Sanitized trace export payload containing zero user or review text."""

    total: int
    events: list[TraceEventResponse] = Field(default_factory=list)


class TimeoutRecoveryResponse(BaseModel):
    """Response payload for POST /api/admin/queue/recover-timeouts."""

    recovered_count: int
    recovered_question_ids: list[str] = Field(default_factory=list)
    timeout_seconds: int
