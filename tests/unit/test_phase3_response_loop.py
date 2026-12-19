"""Unit tests for Phase 3 Response Loop: Planner, Orchestrator, RAG, Reviewer & seed set."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.agents.orchestrator import OrchestratorAgent
from groww_ops.agents.planner import PlannerAgent
from groww_ops.agents.rag_agent import RAGAgent, RAGSynthesisOutput
from groww_ops.agents.reviewer import ReviewerAgent, ReviewerAuditOutput
from groww_ops.bridge.frequency import FrequencyTracker
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.domain.models import QuestionRoute
from groww_ops.domain.states import QuestionStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.validators import (
    validate_fallback,
    validate_refusal,
    validate_reply_draft,
)
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import QuestionEventORM
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.frequency_repo import FrequencyRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.pipelines.response_graph import ResponseGraph
from groww_ops.retrieval.hybrid import HybridRetriever

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_QUESTIONS_CSV = REPO_ROOT / "data" / "raw" / "questions" / "seed_questions.csv"
REPEAT_SET_CSV = REPO_ROOT / "data" / "raw" / "questions" / "repeat_set.csv"


def _setup_memory_corpus() -> tuple[
    sessionmaker[Session],
    AllowlistRegistry,
    LocalHashingEmbedder,
    FakeClock,
]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    clock = FakeClock()
    allowlist = AllowlistRegistry.from_manifest()
    embedder = LocalHashingEmbedder()
    with session_factory() as session:
        index_corpus(
            source_repo=SourceRepository(session),
            corpus_repo=CorpusRepository(session),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
    return session_factory, allowlist, embedder, clock


def test_repeat_set_maps_to_single_cluster_key() -> None:
    planner = PlannerAgent()
    with REPEAT_SET_CSV.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5
    keys = {planner.plan(row["question_text"]).cluster_key for row in rows}
    assert keys == {"expense_ratio:hdfc_mid_cap"}


def test_planner_splits_multipart_without_breaking_fund_names() -> None:
    planner = PlannerAgent()
    multi = planner.plan(
        "What is the expense ratio of HDFC Mid-Cap and how do I complete e-KYC on Groww?"
    )
    assert len(multi.sub_queries) == 2
    assert multi.scheme_id == "hdfc_mid_cap"
    assert multi.cluster_key == "expense_ratio:hdfc_mid_cap"

    single = planner.plan("What is the expense ratio of HDFC Large and Mid Cap Fund?")
    assert len(single.sub_queries) == 1
    assert single.scheme_id == "hdfc_large_and_mid_cap"


def test_orchestrator_records_frequency_for_factual_only() -> None:
    session_factory, allowlist, _, clock = _setup_memory_corpus()
    with session_factory() as session:
        tracker = FrequencyTracker(FrequencyRepository(session), clock=clock)
        orch = OrchestratorAgent(
            allowlist=allowlist,
            clock=clock,
            frequency_recorder=tracker.record,
        )

        # 5 non-factual repeats must NEVER record into question_events (P3-01)
        for _ in range(5):
            dec_adv = orch.route("Should I invest in HDFC Mid-Cap Fund right now?")
            assert dec_adv.route == QuestionRoute.OUT_OF_SCOPE
            assert not dec_adv.frequency_recorded
            assert dec_adv.reviewer_flags

            dec_acc = orch.route("My Rs 5000 SIP failed yesterday on Groww can you retry it?")
            assert dec_acc.route == QuestionRoute.ACCOUNT_HANDOFF
            assert not dec_acc.frequency_recorded

            dec_off = orch.route("What is the weather forecast for Mumbai tomorrow?")
            assert dec_off.route == QuestionRoute.OFF_TOPIC
            assert not dec_off.frequency_recorded

        assert session.execute(select(QuestionEventORM)).scalars().all() == []

        # Factual questions DO record
        dec_fact = orch.route("What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?")
        assert dec_fact.route == QuestionRoute.FACTUAL
        assert dec_fact.frequency_recorded
        assert tracker.count_recent("expense_ratio:hdfc_mid_cap") == 1


def test_all_120_seed_questions_pass_phase3_exit_gate() -> None:
    session_factory, allowlist, embedder, clock = _setup_memory_corpus()
    with session_factory() as session:
        sources = SourceRepository(session).list_all()
        chunks = CorpusRepository(session).list_chunks()
        sources_by_id = {s.id: s for s in sources}
        retriever = HybridRetriever(chunks, sources, allowlist=allowlist)
        tracker = FrequencyTracker(FrequencyRepository(session), clock=clock)
        llm = FakeLLM()

        graph = ResponseGraph(
            orchestrator=OrchestratorAgent(
                allowlist=allowlist,
                llm=llm,
                clock=clock,
                frequency_recorder=tracker.record,
            ),
            rag_agent=RAGAgent(
                retriever=retriever,
                sources=sources,
                embedder=embedder,
                allowlist=allowlist,
                llm=llm,
                clock=clock,
                all_chunks=chunks,
            ),
            reviewer=ReviewerAgent(allowlist=allowlist, llm=llm),
            sources_by_id=sources_by_id,
            clock=clock,
        )

        with SEED_QUESTIONS_CSV.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 120

        chunks_by_id = {c.id: c for c in chunks}
        for row in rows:
            res = graph.run(row["question_text"], question_id=row["question_id"])
            q = res.question
            d = res.draft

            expected_route = QuestionRoute(row["expected_route"])
            expected_status = QuestionStatus(row["expected_status"])
            assert q.route == expected_route, (
                f"{row['question_id']}: expected route {expected_route}, got {q.route}"
            )
            assert q.status == expected_status, (
                f"{row['question_id']}: expected status {expected_status}, got {q.status} "
                f"(flags={d.reviewer_flags})"
            )

            if q.status == QuestionStatus.DRAFT_READY:
                val = validate_reply_draft(
                    d.draft_text,
                    allowlist=allowlist,
                    footer=d.footer,
                    routing_note=d.routing_note,
                    citation_url=d.citation_url,
                )
                assert val.valid, f"{row['question_id']} failed reply validator: {val.reasons}"
                assert d.evidence_chunk_ids, f"{row['question_id']} missing evidence_chunk_ids"
                ev_texts = [chunks_by_id[cid].text for cid in d.evidence_chunk_ids]
                gr = verify_grounding(d.draft_text, ev_texts, footer_text=d.footer)
                assert gr.grounded, f"{row['question_id']} ungrounded: {gr.missing_tokens}"
                assert d.footer.startswith("Last updated: ")
                if row["question_id"] == "SQ-059":
                    assert "%" not in d.draft_text

            elif q.status == QuestionStatus.NOT_COVERED:
                val = validate_fallback(d.draft_text, attempted_docs=d.attempted_docs)
                assert val.valid, f"{row['question_id']} failed fallback validator: {val.reasons}"
                assert d.citation_url is None
                assert d.reviewer_flags
                assert d.compliance_verdict == "FLAGGED"

            else:
                # REFUSED_OUT_OF_SCOPE or ACCOUNT_HANDOFF
                val = validate_refusal(
                    d.draft_text, allowlist=allowlist, citation_url=d.citation_url
                )
                assert val.valid, f"{row['question_id']} failed refusal validator: {val.reasons}"
                assert d.reviewer_flags and any(f.startswith("Flagged:") for f in d.reviewer_flags)
                assert d.compliance_verdict == "FLAGGED"


def test_reviewer_flags_trigger_exactly_one_repair_attempt() -> None:
    session_factory, allowlist, embedder, clock = _setup_memory_corpus()
    with session_factory() as session:
        sources = SourceRepository(session).list_all()
        chunks = CorpusRepository(session).list_chunks()
        sources_by_id = {s.id: s for s in sources}
        retriever = HybridRetriever(chunks, sources, allowlist=allowlist)

        review_calls = {"count": 0}

        def responder(prompt: str, schema):
            if schema is ReviewerAuditOutput:
                review_calls["count"] += 1
                # Flag persistently so repair runs once and stops.
                return ReviewerAuditOutput(
                    verdict="FLAGGED",
                    flags=["Flagged: Potential semantic mismatch with exit load window"],
                )
            if schema is RAGSynthesisOutput:
                return RAGSynthesisOutput(
                    draft_sentences=[
                        "HDFC Mid-Cap Fund Direct Plan has a Total Expense Ratio of 0.73%."
                    ]
                )
            return schema.model_validate({})

        llm = FakeLLM(structured_responder=responder)
        graph = ResponseGraph(
            orchestrator=OrchestratorAgent(allowlist=allowlist, llm=llm, clock=clock),
            rag_agent=RAGAgent(
                retriever=retriever,
                sources=sources,
                embedder=embedder,
                allowlist=allowlist,
                llm=llm,
                clock=clock,
                all_chunks=chunks,
            ),
            reviewer=ReviewerAgent(allowlist=allowlist, llm=llm),
            sources_by_id=sources_by_id,
            clock=clock,
        )

        res = graph.run("What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?")
        assert res.repair_attempts == 1
        assert review_calls["count"] == 2
        assert res.question.status == QuestionStatus.DRAFT_READY
        assert res.draft.compliance_verdict == "FLAGGED"
        assert res.draft.reviewer_flags
