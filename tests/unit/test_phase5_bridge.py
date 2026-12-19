"""Unit tests for Phase 5 Bridge, Canonical Explainers, Tier 1 reuse, and Trends."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.agents.planner import PlannerAgent
from groww_ops.agents.rag_agent import RAGAgent
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.bridge.frequency import FrequencyTracker
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.corpus.refresh_job import run_refresh_job
from groww_ops.domain.errors import IllegalStateTransitionError
from groww_ops.domain.models import (
    CanonicalExplainer,
    EvidenceRef,
    RetrievalMode,
    Theme,
    TrendLabel,
)
from groww_ops.domain.states import ExplainerStatus, QuestionStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.validators import validate_reply_draft
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.frequency_repo import FrequencyRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository
from groww_ops.retrieval.canonical_store import CanonicalStore
from groww_ops.retrieval.hybrid import HybridRetriever
from groww_ops.reviews.trends import compute_theme_trends
from groww_ops.services.queue_service import QueueService
from groww_ops.services.weekly_service import WeeklyService

REPO_ROOT = Path(__file__).resolve().parents[2]
REPEAT_SET_CSV = REPO_ROOT / "data" / "raw" / "questions" / "repeat_set.csv"


def _setup_db() -> tuple[
    sessionmaker[Session],
    AllowlistRegistry,
    LocalHashingEmbedder,
    FakeClock,
]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    clock = FakeClock()
    allowlist = AllowlistRegistry.from_manifest()
    embedder = LocalHashingEmbedder()
    with sf() as session:
        index_corpus(
            source_repo=SourceRepository(session),
            corpus_repo=CorpusRepository(session),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
    return sf, allowlist, embedder, clock


def _make_kyc_explainer(
    session: Session,
    *,
    explainer_id: str = "CE-kyc-1",
    run_id: str = "WR-test1",
    status: ExplainerStatus = ExplainerStatus.STAGED,
) -> CanonicalExplainer:
    corpus_repo = CorpusRepository(session)
    amfi_chunks = corpus_repo.list_chunks("amfi_kyc")
    groww_chunks = corpus_repo.list_chunks("groww_mf_kyc")
    assert amfi_chunks and groww_chunks

    allowlist = AllowlistRegistry.from_manifest()
    ev = [
        EvidenceRef(
            chunk_id=amfi_chunks[0].id,
            source_id="amfi_kyc",
            snippet=amfi_chunks[0].text[:400],
            url=allowlist.resolve_url("amfi_kyc"),
        ),
        EvidenceRef(
            chunk_id=groww_chunks[0].id,
            source_id="groww_mf_kyc",
            snippet=groww_chunks[0].text[:400],
            url=allowlist.resolve_url("groww_mf_kyc"),
        ),
    ]
    # Extract clean sentences directly from chunks so grounding always holds.
    bullets = [
        amfi_chunks[0].text.split(": ", 1)[-1].split(".")[0].strip() + ".",
        groww_chunks[0].text.split(": ", 1)[-1].split(".")[0].strip() + ".",
    ]
    exp = CanonicalExplainer(
        id=explainer_id,
        run_id=run_id,
        topic="KYC",
        entities=["KYC"],
        bullets=bullets,
        source_ids=["amfi_kyc", "groww_mf_kyc"],
        evidence=ev,
        status=status,
    )
    ExplainerRepository(session).save(exp)
    return exp


def test_frequency_threshold_and_7_day_rolling_window_boundary() -> None:
    sf, _, _, clock = _setup_db()
    with sf() as session:
        tracker = FrequencyTracker(FrequencyRepository(session), clock=clock)
        key = "expense_ratio:hdfc_mid_cap"

        # 4 occurrences do NOT meet threshold=5 (P5-01)
        for _ in range(4):
            tracker.record(key)
        assert tracker.count_recent(key) == 4
        assert tracker.at_threshold() == []

        # 1 occurrence strictly older than 7 days (now - 7d - 1s) is excluded
        now = clock.now()
        from datetime import timedelta

        tracker.record(key, occurred_at=now - timedelta(days=7, seconds=1))
        assert tracker.count_recent(key) == 4
        assert tracker.at_threshold() == []

        # 1 occurrence inside the 7-day window (now - 7d + 1s) pushes count to 5
        tracker.record(key, occurred_at=now - timedelta(days=7) + timedelta(seconds=1))
        assert tracker.count_recent(key) == 5
        assert tracker.at_threshold() == [(key, 5)]


def test_repeat_set_variants_route_to_single_cluster_key_and_surface_in_pulse() -> None:
    sf, allowlist, embedder, clock = _setup_db()
    with REPEAT_SET_CSV.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5

    planner = PlannerAgent()
    assert {planner.plan(r["question_text"]).cluster_key for r in rows} == {
        "expense_ratio:hdfc_mid_cap"
    }

    with sf() as session:
        q_svc = QueueService(
            session, llm=FakeLLM(), embedder=embedder, allowlist=allowlist, clock=clock
        )
        for row in rows:
            item = q_svc.ingest_question(row["question_text"])
            assert item.question.cluster_key == "expense_ratio:hdfc_mid_cap"

        # Historical review week W03 evaluates 5x frequency against ClockPort.now() (P5-02 / D16)
        w_svc = WeeklyService(
            session, llm=FakeLLM(), embedder=embedder, allowlist=allowlist, clock=clock
        )
        bundle = w_svc.run_week_sync("W03")
        assert bundle.pulse is not None
        assert any(
            sq.get("cluster_key") == "expense_ratio:hdfc_mid_cap" and sq.get("count") == 5
            for sq in bundle.pulse.surfaced_questions
        )
        assert "expense_ratio:hdfc_mid_cap" in bundle.pulse.markdown


def test_canonical_store_blocks_generic_explainer_on_scheme_specific_query() -> None:
    sf, allowlist, embedder, clock = _setup_db()
    with sf() as session:
        sources = SourceRepository(session).list_all()
        chunks = CorpusRepository(session).list_chunks()
        retriever = HybridRetriever(chunks, sources, allowlist=allowlist)

        exit_load_chunks = CorpusRepository(session).list_chunks("groww_exit_load_guide")
        generic_exp = CanonicalExplainer(
            id="CE-gen-exit",
            run_id="WR-1",
            topic="exit_load",
            entities=["exit_load"],
            bullets=["Exit load is a fee charged by mutual funds when units are redeemed early."],
            source_ids=["groww_exit_load_guide", "amfi_investor_corner"],
            evidence=[
                EvidenceRef(
                    chunk_id=exit_load_chunks[0].id,
                    source_id="groww_exit_load_guide",
                    snippet=exit_load_chunks[0].text[:400],
                    url=allowlist.resolve_url("groww_exit_load_guide"),
                )
            ],
            status=ExplainerStatus.ACTIVE,
        )
        other_scheme_exp = CanonicalExplainer(
            id="CE-large-exit",
            run_id="WR-2",
            topic="exit_load",
            entities=["hdfc_large_cap", "exit_load"],
            bullets=["HDFC Large Cap exit load details apply only to HDFC Large Cap Fund."],
            source_ids=["hdfc_large_cap", "groww_exit_load_guide"],
            evidence=[
                EvidenceRef(
                    chunk_id=exit_load_chunks[0].id,
                    source_id="groww_exit_load_guide",
                    snippet=exit_load_chunks[0].text[:400],
                    url=allowlist.resolve_url("groww_exit_load_guide"),
                )
            ],
            status=ExplainerStatus.ACTIVE,
        )

        store = CanonicalStore(
            [generic_exp, other_scheme_exp],
            embedder=embedder,
            allowlist=allowlist,
        )
        planner = PlannerAgent()

        # Scheme-specific question MUST NOT match generic or wrong-scheme explainer (P5-04)
        scheme_plan = planner.plan("What is the exit load of HDFC Mid-Cap Fund?")
        assert scheme_plan.scheme_id == "hdfc_mid_cap"
        assert (
            store.lookup(
                query=scheme_plan.normalized_question,
                topic=scheme_plan.topic,
                scheme_id=scheme_plan.scheme_id,
                entities=scheme_plan.entities,
            )
            is None
        )

        rag = RAGAgent(
            retriever=retriever,
            sources=sources,
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
            all_chunks=chunks,
            canonical_store=store,
        )
        res = rag.answer(scheme_plan)
        assert res.retrieval_mode == RetrievalMode.TIER_2
        assert res.canonical_explainer_id is None
        assert res.source_id == "hdfc_mid_cap"

        # Generic question DOES match generic explainer, NOT scheme-specific explainer
        generic_plan = planner.plan("What is exit load in mutual funds?")
        assert generic_plan.scheme_id is None
        match = store.lookup(
            query=generic_plan.normalized_question,
            topic=generic_plan.topic,
            scheme_id=generic_plan.scheme_id,
            entities=generic_plan.entities,
        )
        assert match is not None
        assert match.explainer.id == "CE-gen-exit"


def test_canonical_service_promote_supersede_stale_and_reuse_increment() -> None:
    sf, allowlist, embedder, clock = _setup_db()
    with sf() as session:
        svc = CanonicalService(
            ExplainerRepository(session),
            weekly_repo=WeeklyRepository(session),
            allowlist=allowlist,
            clock=clock,
        )
        exp1 = _make_kyc_explainer(session, explainer_id="CE-kyc-1", run_id="WR-1")
        exp2 = _make_kyc_explainer(session, explainer_id="CE-kyc-2", run_id="WR-2")

        promoted1 = svc.promote(exp1.id)
        assert promoted1.status == ExplainerStatus.ACTIVE
        assert promoted1.approved_at == clock.now()

        # Promoting a second explainer on the same topic supersedes the first
        clock.advance(hours=1)
        promoted2 = svc.promote(exp2.id)
        assert promoted2.status == ExplainerStatus.ACTIVE
        reloaded1 = ExplainerRepository(session).get(exp1.id)
        assert reloaded1 is not None and reloaded1.status == ExplainerStatus.SUPERSEDED

        # Illegal transition on SUPERSEDED explainer raises
        with pytest.raises(IllegalStateTransitionError):
            svc.promote(exp1.id)

        # Tier 1 reuse via QueueService cites 1 official URL and increments reuse_count (P5-06)
        q_svc = QueueService(
            session,
            llm=FakeLLM(),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
        item = q_svc.ingest_question("How do I complete mutual fund KYC on Groww?")
        assert item.question.status == QuestionStatus.DRAFT_READY
        assert item.draft.retrieval_mode == RetrievalMode.CANONICAL_REUSE
        assert item.draft.canonical_explainer_id == exp2.id
        assert item.draft.source_id in {"amfi_kyc", "groww_mf_kyc"}
        assert item.draft.citation_url == allowlist.resolve_url(item.draft.source_id or "")

        val = validate_reply_draft(
            item.draft.draft_text,
            allowlist=allowlist,
            footer=item.draft.footer,
            routing_note=item.draft.routing_note,
            citation_url=item.draft.citation_url,
        )
        assert val.valid, val.reasons
        ev_chunks = CorpusRepository(session).get_chunks_by_ids(item.draft.evidence_chunk_ids)
        assert verify_grounding(
            item.draft.draft_text,
            [c.text for c in ev_chunks],
            footer_text=item.draft.footer,
        ).grounded

        reloaded2 = ExplainerRepository(session).get(exp2.id)
        assert reloaded2 is not None and reloaded2.reuse_count == 1

        # Feature flag CANONICAL_REUSE_ENABLED=False bypasses Tier 1 (P5-07)
        q_svc_disabled = QueueService(
            session,
            llm=FakeLLM(),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
            settings=Settings(CANONICAL_REUSE_ENABLED=False),
        )
        item_tier2 = q_svc_disabled.ingest_question("How do I complete mutual fund KYC on Groww?")
        assert item_tier2.draft.retrieval_mode == RetrievalMode.TIER_2
        assert item_tier2.draft.canonical_explainer_id is None
        reloaded2_after = ExplainerRepository(session).get(exp2.id)
        assert reloaded2_after is not None and reloaded2_after.reuse_count == 1

        # Source content_hash change via refresh_job marks ACTIVE explainer STALE (P5-05)
        clock.advance(hours=2)
        updated_html = (
            "<html><body><main><h1>AMFI KYC Revised Policy</h1><p>"
            + ("Revised mutual fund KYC rules mandate CKYC verification via KRA. " * 6)
            + "</p></main></body></html>"
        )
        report = run_refresh_job(
            source_repo=SourceRepository(session),
            corpus_repo=CorpusRepository(session),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
            source_ids=["amfi_kyc"],
            http_get=lambda _u: (200, updated_html),
            on_source_changed=svc.mark_stale_for_source,
        )
        assert exp2.id in report.stale_explainer_ids
        stale_exp2 = ExplainerRepository(session).get(exp2.id)
        assert stale_exp2 is not None and stale_exp2.status == ExplainerStatus.STALE

        # Stale explainer is skipped by Tier 1 -> falls back to Tier 2
        item_after_stale = q_svc.ingest_question("How do I complete mutual fund KYC on Groww?")
        assert item_after_stale.draft.retrieval_mode == RetrievalMode.TIER_2
        assert item_after_stale.draft.canonical_explainer_id is None


def test_trends_two_week_fixture_exact_labels() -> None:
    # First week returns []
    w1_themes = [
        Theme(id="T1", run_id="WR-1", theme_name="withdrawals", rank=1, review_count=40),
        Theme(id="T2", run_id="WR-1", theme_name="payments", rank=2, review_count=30),
        Theme(id="T3", run_id="WR-1", theme_name="KYC", rank=3, review_count=20),
        Theme(id="T4", run_id="WR-1", theme_name="statements", rank=4, review_count=10),
        Theme(id="T5", run_id="WR-1", theme_name="onboarding", rank=5, review_count=0),
    ]
    assert compute_theme_trends(run_id="WR-1", current_themes=w1_themes, previous_themes=None) == []

    # Week 2: withdrawals DOWN (40->10), payments FLAT (30->30), KYC UP (20->45),
    # statements drops to 0 -> DOWN, onboarding 0->15 -> NEW (total 100 in both weeks)
    w2_themes = [
        Theme(id="T6", run_id="WR-2", theme_name="KYC", rank=1, review_count=45),
        Theme(id="T7", run_id="WR-2", theme_name="payments", rank=2, review_count=30),
        Theme(id="T8", run_id="WR-2", theme_name="onboarding", rank=3, review_count=15),
        Theme(id="T9", run_id="WR-2", theme_name="withdrawals", rank=4, review_count=10),
        Theme(id="T10", run_id="WR-2", theme_name="statements", rank=5, review_count=0),
    ]
    trends = compute_theme_trends(
        run_id="WR-2",
        current_themes=w2_themes,
        previous_themes=w1_themes,
    )
    by_name = {t.theme_name: t for t in trends}
    assert by_name["KYC"].label == TrendLabel.UP
    assert by_name["KYC"].delta == 25
    assert by_name["payments"].label == TrendLabel.FLAT
    assert by_name["payments"].delta == 0
    assert by_name["onboarding"].label == TrendLabel.NEW
    assert by_name["onboarding"].prev_count == 0
    assert by_name["withdrawals"].label == TrendLabel.DOWN
    assert by_name["withdrawals"].delta == -30
    assert by_name["statements"].label == TrendLabel.DOWN
    assert by_name["statements"].count == 0
