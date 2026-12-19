"""Typed Response Loop state graph: PII Gate -> Orchestrate -> RAG -> Reviewer -> Stage."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from groww_ops.agents.orchestrator import OrchestratorAgent, OrchestratorDecision
from groww_ops.agents.planner import QueryPlan
from groww_ops.agents.rag_agent import RAGAgent, RAGDraftResult
from groww_ops.agents.reviewer import ReviewerAgent, ReviewResult
from groww_ops.domain.errors import PIIDetected
from groww_ops.domain.models import (
    InvestorQuestion,
    OfficialSource,
    QuestionRoute,
    ReplyDraft,
    RetrievalMode,
)
from groww_ops.domain.ports import ClockPort
from groww_ops.domain.states import DraftStatus, QuestionStatus
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.pii_persistence import scan_payload_for_pii


class ResponseGraphState(BaseModel):
    """Typed state carried across Response Loop graph nodes (scanned for PII at checkpoints)."""

    question_id: str
    draft_id: str
    sanitized_text: str
    cluster_key: str | None = None
    route: QuestionRoute | None = None
    question_status: QuestionStatus = QuestionStatus.PROCESSING
    plan: QueryPlan | None = None
    rag_result: RAGDraftResult | None = None
    review_result: ReviewResult | None = None
    repair_attempts: int = 0
    terminal_draft: ReplyDraft | None = None
    trace_nodes: list[str] = Field(default_factory=list)


class ResponseGraphResult(BaseModel):
    """Final output produced by ResponseGraph.run()."""

    question: InvestorQuestion
    draft: ReplyDraft
    trace_nodes: list[str] = Field(default_factory=list)
    repair_attempts: int = 0
    frequency_recorded: bool = False


class ResponseGraph:
    """Executes the Phase 3 Response Loop end-to-end with PII-checked state transitions."""

    def __init__(
        self,
        *,
        orchestrator: OrchestratorAgent,
        rag_agent: RAGAgent,
        reviewer: ReviewerAgent,
        sources_by_id: dict[str, OfficialSource] | None = None,
        clock: ClockPort | None = None,
    ) -> None:
        self._orchestrator = orchestrator
        self._rag_agent = rag_agent
        self._reviewer = reviewer
        self._sources_by_id = sources_by_id or {}
        self._clock = clock

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(UTC)

    @staticmethod
    def _checkpoint(state: ResponseGraphState, node_name: str) -> ResponseGraphState:
        state.trace_nodes.append(node_name)
        scan_payload_for_pii(state, loop="response_graph_checkpoint")
        return state

    def run(
        self,
        raw_question: str,
        *,
        question_id: str | None = None,
        draft_id: str | None = None,
        record_frequency: bool = True,
    ) -> ResponseGraphResult:
        """Run INGEST -> PII_GATE -> ORCHESTRATE -> RAG -> REVIEWER -> REPAIR -> STAGE_DRAFT."""
        # 1. PII_GATE (before creating any question state)
        pii = detect_pii(raw_question)
        if pii.has_pii:
            raise PIIDetected(categories=pii.categories, loop="response")

        qid = question_id or generate_safe_id("Q")
        did = draft_id or generate_safe_id("D")
        created_at = self._now()

        state = ResponseGraphState(
            question_id=qid,
            draft_id=did,
            sanitized_text=" ".join(raw_question.split()).strip(),
            question_status=QuestionStatus.PROCESSING,
        )
        self._checkpoint(state, "PII_GATE")

        # 2. ORCHESTRATE
        decision: OrchestratorDecision = self._orchestrator.route(
            state.sanitized_text,
            sources_by_id=self._sources_by_id,
            record_frequency=record_frequency,
        )
        state.route = decision.route
        state.cluster_key = decision.cluster_key
        state.plan = decision.plan
        self._checkpoint(state, "ORCHESTRATE")

        # 3. Non-factual branch (OUT_OF_SCOPE / ACCOUNT_HANDOFF / OFF_TOPIC)
        if decision.route != QuestionRoute.FACTUAL:
            review = self._reviewer.review(
                question=state.sanitized_text,
                route=decision.route,
                covered=False,
                draft_text=decision.templated_body or "",
                citation_url=decision.citation_url,
                footer=decision.footer or "",
                routing_note=decision.routing_note or "",
                evidence_texts=[],
                initial_flags=decision.reviewer_flags,
            )
            state.review_result = review
            q_status = (
                decision.initial_terminal_status
                if review.structural_valid and not review.pii_detected
                else QuestionStatus.ERROR
            )
            state.question_status = q_status
            draft = ReplyDraft(
                id=did,
                question_id=qid,
                status=DraftStatus.DRAFT_READY,
                version=1,
                draft_text=decision.templated_body or "",
                source_id=decision.source_id,
                citation_url=decision.citation_url,
                footer=decision.footer or "",
                routing_note=decision.routing_note or "",
                compliance_verdict=(
                    "VALIDATION_FAILED" if q_status == QuestionStatus.ERROR else "FLAGGED"
                ),
                reviewer_flags=review.flags,
                evidence_chunk_ids=[],
                attempted_docs=[],
                retrieval_mode=RetrievalMode.NONE,
                canonical_explainer_id=None,
            )
            state.terminal_draft = draft
            self._checkpoint(state, "STAGE_DRAFT")
            return ResponseGraphResult(
                question=InvestorQuestion(
                    id=qid,
                    sanitized_text=state.sanitized_text,
                    cluster_key=state.cluster_key,
                    route=decision.route,
                    status=q_status,
                    created_at=created_at,
                ),
                draft=draft,
                trace_nodes=list(state.trace_nodes),
                repair_attempts=0,
                frequency_recorded=False,
            )

        # 4. FACTUAL branch: RAG_AGENT (Tier 2 in Phase 3)
        rag_res = self._rag_agent.answer(decision.plan)
        state.rag_result = rag_res
        self._checkpoint(state, "RAG_AGENT")

        ev_texts = [ref.snippet for ref in rag_res.evidence_refs]
        # Fetch full chunk texts from retriever/agent if available via evidence_refs;
        # use full chunk texts stored in rag_agent._chunks_by_source when present so
        # grounding checks full chunk content rather than a 400-char snippet truncation.
        if rag_res.source_id and hasattr(self._rag_agent, "_chunks_by_source"):
            chunk_map = {
                ch.id: ch.text
                for ch in self._rag_agent._chunks_by_source.get(rag_res.source_id, [])
            }
            full_texts = [chunk_map[cid] for cid in rag_res.evidence_chunk_ids if cid in chunk_map]
            if full_texts:
                ev_texts = full_texts

        # 5. REVIEWER + VALIDATE (+ at most 1 automatic REPAIR on FLAGGED)
        review = self._reviewer.review(
            question=state.sanitized_text,
            route=QuestionRoute.FACTUAL,
            covered=rag_res.covered,
            draft_text=rag_res.draft_text,
            citation_url=rag_res.citation_url,
            footer=rag_res.footer,
            routing_note=rag_res.routing_note,
            evidence_texts=ev_texts,
            attempted_docs=rag_res.attempted_docs,
            initial_flags=rag_res.reviewer_flags,
        )
        state.review_result = review
        self._checkpoint(state, "REVIEWER")

        if rag_res.covered and review.verdict == "FLAGGED" and state.repair_attempts < 1:
            state.repair_attempts += 1
            rag_res = self._rag_agent.repair(decision.plan, rag_res, issues=review.flags)
            state.rag_result = rag_res
            self._checkpoint(state, "REPAIR")
            review = self._reviewer.review(
                question=state.sanitized_text,
                route=QuestionRoute.FACTUAL,
                covered=rag_res.covered,
                draft_text=rag_res.draft_text,
                citation_url=rag_res.citation_url,
                footer=rag_res.footer,
                routing_note=rag_res.routing_note,
                evidence_texts=ev_texts,
                attempted_docs=rag_res.attempted_docs,
                initial_flags=rag_res.reviewer_flags,
            )
            state.review_result = review
            self._checkpoint(state, "REVIEWER_AFTER_REPAIR")

        if not review.structural_valid or review.pii_detected:
            q_status = QuestionStatus.ERROR
            verdict_str = "VALIDATION_FAILED"
        elif not rag_res.covered:
            q_status = QuestionStatus.NOT_COVERED
            verdict_str = "FLAGGED"
        else:
            q_status = QuestionStatus.DRAFT_READY
            verdict_str = review.verdict

        state.question_status = q_status
        draft = ReplyDraft(
            id=did,
            question_id=qid,
            status=DraftStatus.DRAFT_READY,
            version=1,
            draft_text=rag_res.draft_text,
            source_id=rag_res.source_id,
            citation_url=rag_res.citation_url,
            footer=rag_res.footer,
            routing_note=rag_res.routing_note,
            compliance_verdict=verdict_str,
            reviewer_flags=review.flags,
            evidence_chunk_ids=rag_res.evidence_chunk_ids,
            attempted_docs=rag_res.attempted_docs,
            retrieval_mode=rag_res.retrieval_mode,
            canonical_explainer_id=rag_res.canonical_explainer_id,
        )
        state.terminal_draft = draft
        self._checkpoint(state, "STAGE_DRAFT")

        return ResponseGraphResult(
            question=InvestorQuestion(
                id=qid,
                sanitized_text=state.sanitized_text,
                cluster_key=state.cluster_key,
                route=QuestionRoute.FACTUAL,
                status=q_status,
                created_at=created_at,
            ),
            draft=draft,
            trace_nodes=list(state.trace_nodes),
            repair_attempts=state.repair_attempts,
            frequency_recorded=decision.frequency_recorded,
        )
