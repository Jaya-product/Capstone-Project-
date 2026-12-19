"""Port interfaces (Protocols) decoupling domain/agents from infrastructure."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from groww_ops.domain.models import (
    ApprovalAction,
    CanonicalExplainer,
    CorpusChunk,
    InvestorQuestion,
    OfficialSource,
    PIIRefusalEvent,
    ReplyDraft,
    Review,
    WeeklyRun,
)

TModel = TypeVar("TModel", bound=BaseModel)


class LLMPort(Protocol):
    """Interface for text and structured generation."""

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> str: ...

    def generate_structured(
        self,
        prompt: str,
        schema: type[TModel],
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> TModel: ...


class EmbedderPort(Protocol):
    """Interface for dense vector embeddings."""

    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class MCPPort(Protocol):
    """Interface for Google Docs and Gmail MCP actions."""

    def append_google_doc(
        self,
        *,
        doc_id: str,
        title: str,
        content: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def create_gmail_draft(
        self,
        *,
        subject: str,
        body: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...


class ClockPort(Protocol):
    """Injectable clock for deterministic time-based rules (D16)."""

    def now(self) -> datetime: ...


class SourceRepositoryPort(Protocol):
    def upsert(self, source: OfficialSource) -> None: ...
    def get(self, source_id: str) -> OfficialSource | None: ...
    def list_all(self) -> list[OfficialSource]: ...


class CorpusRepositoryPort(Protocol):
    def replace_chunks(self, source_id: str, chunks: list[CorpusChunk]) -> None: ...
    def list_chunks(self, source_id: str | None = None) -> list[CorpusChunk]: ...


class QuestionRepositoryPort(Protocol):
    def save(self, question: InvestorQuestion) -> None: ...
    def get(self, question_id: str) -> InvestorQuestion | None: ...
    def list_all(self) -> list[InvestorQuestion]: ...


class DraftRepositoryPort(Protocol):
    def save(self, draft: ReplyDraft) -> None: ...
    def get_by_question(self, question_id: str) -> ReplyDraft | None: ...


class ReviewRepositoryPort(Protocol):
    def save_batch(self, week_label: str, file_hash: str, reviews: list[Review]) -> bool: ...
    def get(self, review_id: str) -> Review | None: ...


class WeeklyRunRepositoryPort(Protocol):
    def save(self, run: WeeklyRun) -> None: ...
    def get(self, run_id: str) -> WeeklyRun | None: ...


class ExplainerRepositoryPort(Protocol):
    def save(self, explainer: CanonicalExplainer) -> None: ...
    def list_active(self) -> list[CanonicalExplainer]: ...


class ApprovalRepositoryPort(Protocol):
    def save(self, action: ApprovalAction) -> None: ...
    def get(self, action_id: str) -> ApprovalAction | None: ...
    def list_by_run(self, run_id: str) -> list[ApprovalAction]: ...


class AuditRepositoryPort(Protocol):
    def record_pii_refusal(self, event: PIIRefusalEvent) -> None: ...


class FrequencyRepositoryPort(Protocol):
    def record_event(self, cluster_key: str, occurred_at: datetime) -> None: ...
    def count_since(self, cluster_key: str, since: datetime) -> int: ...
    def keys_at_threshold(self, since: datetime, threshold: int) -> list[tuple[str, int]]: ...
