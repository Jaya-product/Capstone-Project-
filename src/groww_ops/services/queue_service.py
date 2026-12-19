"""Application service for the Response Loop queue, edits, and isolated approvals (Phase 3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from groww_ops.agents.llm import build_llm
from groww_ops.agents.orchestrator import OrchestratorAgent
from groww_ops.agents.planner import PlannerAgent
from groww_ops.agents.rag_agent import RAGAgent
from groww_ops.agents.reviewer import ReviewerAgent
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.bridge.frequency import FrequencyTracker
from groww_ops.config import Settings, get_settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.domain.errors import GrowwOpsError, PIIDetected, ValidationFailed
from groww_ops.domain.models import (
    DraftVersion,
    InvestorQuestion,
    QuestionRoute,
    ReplyDraft,
    RetrievalMode,
)
from groww_ops.domain.ports import ClockPort, EmbedderPort, LLMPort
from groww_ops.domain.states import (
    DraftStatus,
    QuestionStatus,
    validate_draft_transition,
    validate_question_transition,
)
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.scope import check_draft_scope
from groww_ops.guardrails.validators import (
    validate_fallback,
    validate_refusal,
    validate_reply_draft,
)
from groww_ops.observability.audit import record_pii_refusal
from groww_ops.persistence.repositories.audit_repo import AuditRepository
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.draft_repo import DraftRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.frequency_repo import FrequencyRepository
from groww_ops.persistence.repositories.question_repo import QuestionRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.pipelines.response_graph import ResponseGraph
from groww_ops.retrieval.canonical_store import CanonicalStore
from groww_ops.retrieval.hybrid import HybridRetriever
from groww_ops.services.sources_service import SourcesService


class ItemNotFoundError(GrowwOpsError):
    """Raised when a requested question or draft ID does not exist."""


class VersionConflictError(GrowwOpsError):
    """Raised when an optimistic edit version check fails."""


class OverrideRequiredError(GrowwOpsError):
    """Raised when approving a flagged draft without override=True."""


class QueueItem(BaseModel):
    """Combined queue aggregate returned by QueueService."""

    question: InvestorQuestion
    draft: ReplyDraft
    versions: list[DraftVersion] = Field(default_factory=list)


class QueueService:
    """Coordinates Response Loop execution, draft edits, and isolated approve/reject actions."""

    def __init__(
        self,
        session: Session,
        *,
        llm: LLMPort | None = None,
        embedder: EmbedderPort | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._clock = clock
        self._allowlist = allowlist or AllowlistRegistry.from_manifest()
        self._embedder = embedder or LocalHashingEmbedder()
        self._llm = llm or build_llm(self._settings)

        self._source_repo = SourceRepository(session)
        self._corpus_repo = CorpusRepository(session)
        self._question_repo = QuestionRepository(session)
        self._draft_repo = DraftRepository(session)
        self._explainer_repo = ExplainerRepository(session)
        self._frequency_repo = FrequencyRepository(session)
        self._audit_repo = AuditRepository(session)

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(UTC)

    def _build_graph(self) -> ResponseGraph:
        sources_service = SourcesService(
            self._source_repo,
            self._corpus_repo,
            embedder=self._embedder,
            allowlist=self._allowlist,
            clock=self._clock,
        )
        sources_service.ensure_indexed()

        sources = self._source_repo.list_all()
        chunks = self._corpus_repo.list_chunks()
        sources_by_id = {s.id: s for s in sources}

        retriever = HybridRetriever(chunks, sources, allowlist=self._allowlist)
        canonical_store = CanonicalStore(
            self._explainer_repo.list_active(),
            embedder=self._embedder,
            allowlist=self._allowlist,
            known_scheme_ids={s.scheme_id for s in sources if s.scheme_id},
        )
        freq_tracker = FrequencyTracker(self._frequency_repo, clock=self._clock)
        planner = PlannerAgent(llm=self._llm)
        orchestrator = OrchestratorAgent(
            allowlist=self._allowlist,
            llm=self._llm,
            planner=planner,
            clock=self._clock,
            frequency_recorder=freq_tracker.record,
        )
        rag_agent = RAGAgent(
            retriever=retriever,
            sources=sources,
            embedder=self._embedder,
            allowlist=self._allowlist,
            llm=self._llm,
            clock=self._clock,
            all_chunks=chunks,
            canonical_store=canonical_store,
            canonical_reuse_enabled=self._settings.CANONICAL_REUSE_ENABLED,
        )
        reviewer = ReviewerAgent(allowlist=self._allowlist, llm=self._llm)
        return ResponseGraph(
            orchestrator=orchestrator,
            rag_agent=rag_agent,
            reviewer=reviewer,
            sources_by_id=sources_by_id,
            clock=self._clock,
        )

    def _resolve_pair(self, item_id: str) -> tuple[InvestorQuestion, ReplyDraft]:
        question = self._question_repo.get(item_id)
        if question is not None:
            draft = self._draft_repo.get_by_question(question.id)
            if draft is None:
                raise ItemNotFoundError(f"Draft not found for question '{item_id}'")
            return question, draft

        draft = self._draft_repo.get(item_id)
        if draft is not None:
            question = self._question_repo.get(draft.question_id)
            if question is None:
                raise ItemNotFoundError(f"Question not found for draft '{item_id}'")
            return question, draft

        raise ItemNotFoundError(f"Queue item '{item_id}' not found")

    def ingest_question(
        self,
        question_text: str,
        *,
        question_id: str | None = None,
        record_frequency: bool = True,
    ) -> QueueItem:
        """Run PII gate + ResponseGraph and persist question, draft, and initial version."""
        verdict = detect_pii(question_text)
        if verdict.has_pii:
            record_pii_refusal(
                self._audit_repo,
                loop="response",
                categories=verdict.categories,
                clock=self._clock,
            )
            raise PIIDetected(categories=verdict.categories, loop="response")

        graph = self._build_graph()
        result = graph.run(
            question_text,
            question_id=question_id,
            record_frequency=record_frequency,
        )

        initial_version = DraftVersion(
            id=generate_safe_id("DV"),
            draft_id=result.draft.id,
            version=1,
            text=result.draft.draft_text,
            edited_by="system",
            edited_at=result.question.created_at,
        )
        self._question_repo.save(result.question, commit=False)
        self._draft_repo.save(result.draft, commit=False)
        self._draft_repo.add_version(initial_version, commit=False)
        if (
            result.question.status == QuestionStatus.DRAFT_READY
            and result.draft.retrieval_mode == RetrievalMode.CANONICAL_REUSE
            and result.draft.canonical_explainer_id
        ):
            CanonicalService(
                self._explainer_repo,
                allowlist=self._allowlist,
                clock=self._clock,
            ).increment_reuse(result.draft.canonical_explainer_id, commit=False)
        self._session.commit()

        return QueueItem(
            question=result.question,
            draft=result.draft,
            versions=[initial_version],
        )

    def list_queue(
        self,
        *,
        status: QuestionStatus | None = None,
        route: QuestionRoute | None = None,
        flagged_only: bool = False,
    ) -> list[QueueItem]:
        """Return queue items ordered newest first with optional status/route/flag filters."""
        questions = self._question_repo.list_all()
        drafts_by_q = {d.question_id: d for d in self._draft_repo.list_all()}
        items: list[QueueItem] = []
        for q in questions:
            if status is not None and q.status != status:
                continue
            if route is not None and q.route != route:
                continue
            draft = drafts_by_q.get(q.id)
            if draft is None:
                continue
            if flagged_only and not draft.reviewer_flags and draft.compliance_verdict != "FLAGGED":
                continue
            versions = self._draft_repo.list_versions(draft.id)
            items.append(QueueItem(question=q, draft=draft, versions=versions))
        return items

    def get_item(self, item_id: str) -> QueueItem:
        """Fetch a single queue item by question_id or draft_id."""
        question, draft = self._resolve_pair(item_id)
        versions = self._draft_repo.list_versions(draft.id)
        return QueueItem(question=question, draft=draft, versions=versions)

    def edit_draft(
        self,
        item_id: str,
        new_draft_text: str,
        *,
        edited_by: str = "reviewer",
        expected_version: int | None = None,
    ) -> QueueItem:
        """Re-validate PII/scope/caps/grounding and atomically update only this draft."""
        question, draft = self._resolve_pair(item_id)

        if expected_version is not None and expected_version != draft.version:
            raise VersionConflictError(
                f"Expected draft version {expected_version}, found {draft.version}"
            )

        # Validate state transitions upfront
        next_q_status = validate_question_transition(question.status, QuestionStatus.EDITED)
        next_d_status = validate_draft_transition(draft.status, DraftStatus.EDITED)

        # 1. Zero-PII check (P3-06)
        pii = detect_pii(new_draft_text)
        if pii.has_pii:
            record_pii_refusal(
                self._audit_repo,
                loop="response_edit",
                categories=pii.categories,
                clock=self._clock,
            )
            raise PIIDetected(categories=pii.categories, loop="response_edit")

        # 2. Post-generation scope check
        scope_ok, scope_flags = check_draft_scope(new_draft_text)
        if not scope_ok:
            raise ValidationFailed(scope_flags)

        # 3. Structural validator matching item route & coverage
        cleaned_text = new_draft_text.strip()
        if question.route in {
            QuestionRoute.OUT_OF_SCOPE,
            QuestionRoute.OFF_TOPIC,
            QuestionRoute.ACCOUNT_HANDOFF,
        }:
            val = validate_refusal(
                cleaned_text,
                allowlist=self._allowlist,
                citation_url=draft.citation_url,
            )
        elif question.status == QuestionStatus.NOT_COVERED or not draft.citation_url:
            val = validate_fallback(
                cleaned_text,
                attempted_docs=draft.attempted_docs,
            )
        else:
            val = validate_reply_draft(
                cleaned_text,
                allowlist=self._allowlist,
                footer=draft.footer,
                routing_note=draft.routing_note,
                citation_url=draft.citation_url,
            )
        if not val.valid:
            raise ValidationFailed(val.reasons)

        # 4. Deterministic grounding check when evidence chunks exist
        if question.route == QuestionRoute.FACTUAL and draft.evidence_chunk_ids:
            chunks = self._corpus_repo.get_chunks_by_ids(draft.evidence_chunk_ids)
            grounding = verify_grounding(
                cleaned_text,
                [c.text for c in chunks],
                footer_text=draft.footer,
            )
            if not grounding.grounded:
                raise ValidationFailed(
                    [
                        "Ungrounded numeric/date tokens in edit: "
                        + ", ".join(grounding.missing_tokens)
                    ]
                )

        # 5. Atomic update of ONLY this question, draft, and draft_versions
        next_version = draft.version + 1
        updated_question = question.model_copy(update={"status": next_q_status})
        updated_draft = draft.model_copy(
            update={
                "status": next_d_status,
                "version": next_version,
                "draft_text": cleaned_text,
            }
        )
        version_entry = DraftVersion(
            id=generate_safe_id("DV"),
            draft_id=draft.id,
            version=next_version,
            text=cleaned_text,
            edited_by=edited_by,
            edited_at=self._now(),
        )
        self._question_repo.save(updated_question, commit=False)
        self._draft_repo.save(updated_draft, commit=False)
        self._draft_repo.add_version(version_entry, commit=False)
        self._session.commit()

        versions = self._draft_repo.list_versions(draft.id)
        return QueueItem(question=updated_question, draft=updated_draft, versions=versions)

    def approve_draft(self, item_id: str, *, override: bool = False) -> QueueItem:
        """Approve a single draft; flagged drafts require explicit override=True (P3-07)."""
        question, draft = self._resolve_pair(item_id)

        next_q_status = validate_question_transition(question.status, QuestionStatus.APPROVED)
        next_d_status = validate_draft_transition(draft.status, DraftStatus.APPROVED)

        is_flagged = draft.compliance_verdict == "FLAGGED" or bool(draft.reviewer_flags)
        if is_flagged and not override:
            raise OverrideRequiredError(
                "Draft has reviewer flags or FLAGGED verdict; pass override=true to approve."
            )

        updated_question = question.model_copy(update={"status": next_q_status})
        updated_draft = draft.model_copy(update={"status": next_d_status})
        self._question_repo.save(updated_question, commit=False)
        self._draft_repo.save(updated_draft, commit=False)
        self._session.commit()

        versions = self._draft_repo.list_versions(draft.id)
        return QueueItem(question=updated_question, draft=updated_draft, versions=versions)

    def reject_draft(self, item_id: str) -> QueueItem:
        """Reject a single draft without affecting any other queue items."""
        question, draft = self._resolve_pair(item_id)

        next_q_status = validate_question_transition(question.status, QuestionStatus.REJECTED)
        next_d_status = validate_draft_transition(draft.status, DraftStatus.REJECTED)

        updated_question = question.model_copy(update={"status": next_q_status})
        updated_draft = draft.model_copy(update={"status": next_d_status})
        self._question_repo.save(updated_question, commit=False)
        self._draft_repo.save(updated_draft, commit=False)
        self._session.commit()

        versions = self._draft_repo.list_versions(draft.id)
        return QueueItem(question=updated_question, draft=updated_draft, versions=versions)

    def enqueue_question(
        self,
        question_text: str,
        *,
        question_id: str | None = None,
    ) -> InvestorQuestion:
        """Persist a sanitized question in QUEUED state for SKIP LOCKED worker claiming."""
        verdict = detect_pii(question_text)
        if verdict.has_pii:
            record_pii_refusal(
                self._audit_repo,
                loop="response",
                categories=verdict.categories,
                clock=self._clock,
            )
            raise PIIDetected(categories=verdict.categories, loop="response")

        cleaned = " ".join(question_text.split()).strip()
        question = InvestorQuestion(
            id=question_id or generate_safe_id("Q"),
            sanitized_text=cleaned,
            status=QuestionStatus.QUEUED,
            created_at=self._now(),
        )
        self._question_repo.save(question)
        return question

    def claim_and_process_next(
        self,
        *,
        worker_id: str,
        record_frequency: bool = True,
    ) -> QueueItem | None:
        """Claim the next QUEUED question via SKIP LOCKED/CAS and run ResponseGraph."""
        claimed = self._question_repo.claim_next_queued(
            worker_id=worker_id,
            now=self._now(),
        )
        if claimed is None:
            return None

        try:
            graph = self._build_graph()
            result = graph.run(
                claimed.sanitized_text,
                question_id=claimed.id,
                record_frequency=record_frequency,
            )
            terminal_status = validate_question_transition(
                claimed.status, result.question.status
            )
            updated_question = result.question.model_copy(
                update={
                    "status": terminal_status,
                    "created_at": claimed.created_at,
                    "processing_started_at": claimed.processing_started_at,
                    "claimed_by": claimed.claimed_by,
                }
            )
            initial_version = DraftVersion(
                id=generate_safe_id("DV"),
                draft_id=result.draft.id,
                version=1,
                text=result.draft.draft_text,
                edited_by="system",
                edited_at=self._now(),
            )
            self._question_repo.save(updated_question, commit=False)
            self._draft_repo.save(result.draft, commit=False)
            self._draft_repo.add_version(initial_version, commit=False)
            if (
                updated_question.status == QuestionStatus.DRAFT_READY
                and result.draft.retrieval_mode == RetrievalMode.CANONICAL_REUSE
                and result.draft.canonical_explainer_id
            ):
                CanonicalService(
                    self._explainer_repo,
                    allowlist=self._allowlist,
                    clock=self._clock,
                ).increment_reuse(result.draft.canonical_explainer_id, commit=False)
            self._session.commit()
            return QueueItem(
                question=updated_question,
                draft=result.draft,
                versions=[initial_version],
            )
        except Exception:
            self._session.rollback()
            current = self._question_repo.get(claimed.id)
            if current is not None and current.status == QuestionStatus.PROCESSING:
                err_status = validate_question_transition(current.status, QuestionStatus.ERROR)
                self._question_repo.save(current.model_copy(update={"status": err_status}))
            raise

    def recover_stale_processing(self, *, timeout_seconds: int | None = None) -> list[str]:
        """Transition stuck PROCESSING queue items older than `timeout_seconds` to ERROR."""
        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._settings.QUEUE_PROCESSING_TIMEOUT_SECONDS
        )
        cutoff = self._now() - timedelta(seconds=max(1, effective_timeout))
        stale_items = self._question_repo.find_stale_processing(cutoff=cutoff)
        recovered_ids: list[str] = []
        for item in stale_items:
            err_status = validate_question_transition(item.status, QuestionStatus.ERROR)
            self._question_repo.save(
                item.model_copy(update={"status": err_status}),
                commit=False,
            )
            recovered_ids.append(item.id)
        if recovered_ids:
            self._session.commit()
        return recovered_ids
