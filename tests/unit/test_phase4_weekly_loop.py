"""Unit & exit-gate tests for Phase 4 Weekly Loop across all 12 batches (W01-W12)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.agents.explainer_agent import ExplainerAgent
from groww_ops.agents.pulse_agent import PulseAgent, PulseDraftOutput, PulseRewriteOutput
from groww_ops.config import EXPLAINER_MAX_BULLETS, MAX_THEMES, MIN_REVIEW_CHARS, PULSE_MAX_WORDS
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.domain.models import CorpusChunk, OfficialSource, SourceCategory, Theme
from groww_ops.domain.states import ExplainerStatus, WeeklyRunStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.validators import validate_explainer, validate_pulse
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import PlayStoreReviewORM, ReviewBatchORM
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.review_repo import ReviewRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.pipelines.weekly_graph import WeeklyGraph
from groww_ops.reviews.clustering import cluster_reviews
from groww_ops.reviews.loader import (
    RawReviewRow,
    available_weeks,
    load_reviews_csv,
    load_week_batch,
)
from groww_ops.reviews.ranking import rank_themes
from groww_ops.reviews.sanitizer import sanitize_reviews
from groww_ops.services.weekly_service import WeeklyService


def _setup_corpus_session() -> tuple[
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


def test_loader_partitions_w01_to_w12_matching_profile() -> None:
    _, batches = load_reviews_csv()
    weeks = available_weeks()
    assert weeks == [f"W{i:02d}" for i in range(1, 13)]
    assert sum(len(b.rows) for b in batches.values()) == 10621
    # Check exact row counts match data/raw/reviews/reviews_profile.md
    assert len(batches["W01"].rows) == 1068
    assert len(batches["W12"].rows) == 788


def test_sanitizer_redacts_pii_marks_quote_ineligible_and_filters_short() -> None:
    raw = [
        RawReviewRow(
            review_id="rev-pii-1",
            rating=1,
            review_text="My PAN ABCDE1234F is stuck in KYC verification please help.",
            created_at=datetime(2026, 12, 10, 10, 0, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-short-1",
            rating=5,
            review_text="good app",
            created_at=datetime(2026, 12, 10, 10, 5, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-clean-1",
            rating=2,
            review_text="Withdrawal to my bank account is delayed for more than two days.",
            created_at=datetime(2026, 12, 10, 10, 10, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
    ]
    res = sanitize_reviews(raw, batch_id="RB-test1")
    assert res.total_count == 3
    assert res.redacted_count == 1
    assert res.short_excluded_count == 1
    assert len(res.clusterable_reviews) == 2

    by_id = {r.review_id: r for r in res.reviews}
    assert not by_id["rev-pii-1"].quote_eligible
    assert "ABCDE1234F" not in by_id["rev-pii-1"].sanitized_text
    assert not detect_pii(by_id["rev-pii-1"].sanitized_text).has_pii
    assert by_id["rev-clean-1"].quote_eligible
    assert len(by_id["rev-short-1"].sanitized_text) < MIN_REVIEW_CHARS


def test_clustering_reproducibility_and_no_duplicate_reviews_on_rerun() -> None:
    sf, allowlist, embedder, clock = _setup_corpus_session()
    loaded = load_week_batch("W12")
    san = sanitize_reviews(loaded.rows, batch_id="RB-repro")

    themes_a = cluster_reviews(
        san.clusterable_reviews, run_id="WR-a", embedder=embedder, seed=42
    )
    themes_b = cluster_reviews(
        san.clusterable_reviews, run_id="WR-b", embedder=embedder, seed=42
    )
    assert len(themes_a) <= MAX_THEMES
    assert [(t.theme_name, t.review_ids) for t in themes_a] == [
        (t.theme_name, t.review_ids) for t in themes_b
    ]

    with sf() as session:
        svc = WeeklyService(
            session, llm=FakeLLM(), embedder=embedder, allowlist=allowlist, clock=clock
        )
        first = svc.run_week_sync("W12", seed=42)
        count_after_first = ReviewRepository(session).count_all()
        batches_after_first = len(session.execute(select(ReviewBatchORM)).scalars().all())

        second = svc.run_week_sync("W12", seed=42)
        count_after_second = ReviewRepository(session).count_all()
        batches_after_second = len(session.execute(select(ReviewBatchORM)).scalars().all())

        assert count_after_first == count_after_second == len(loaded.rows)
        assert batches_after_first == batches_after_second == 1
        assert [(t.theme_name, t.review_ids) for t in first.themes] == [
            (t.theme_name, t.review_ids) for t in second.themes
        ]


def test_ranking_tiebreaker_prefers_lower_ratings() -> None:
    reviews = {
        "r1": sanitize_reviews(
            [
                RawReviewRow(
                    review_id="r1",
                    rating=5,
                    review_text="Nice onboarding flow and quick setup on Groww.",
                    created_at=datetime(2026, 12, 10, 9, 0, 0),
                    review_date=date(2026, 12, 10),
                    week_label="W12",
                )
            ],
            batch_id="RB-1",
        ).reviews[0],
        "r2": sanitize_reviews(
            [
                RawReviewRow(
                    review_id="r2",
                    rating=1,
                    review_text="Withdrawal stuck for days with no clear status update.",
                    created_at=datetime(2026, 12, 10, 9, 0, 0),
                    review_date=date(2026, 12, 10),
                    week_label="W12",
                )
            ],
            batch_id="RB-1",
        ).reviews[0],
    }
    t_high = Theme(
        id="TH-1",
        run_id="WR-1",
        theme_name="onboarding",
        rank=1,
        review_count=1,
        review_ids=["r1"],
    )
    t_low = Theme(
        id="TH-2",
        run_id="WR-1",
        theme_name="withdrawals",
        rank=2,
        review_count=1,
        review_ids=["r2"],
    )
    ranked, top = rank_themes([t_high, t_low], reviews, top_n=1)
    assert ranked[0].theme_name == "withdrawals"
    assert top[0].theme_name == "withdrawals"


def test_explainer_no_coverage_fallback_and_no_coverage_partial(tmp_path: Path) -> None:
    embedder = LocalHashingEmbedder()
    # Only KYC has >=2 sources; withdrawals has 1 source; payments has 0.
    kyc_1 = OfficialSource(
        id="amfi_kyc",
        url="https://www.amfiindia.com/kyc",
        title="AMFI KYC",
        category=SourceCategory.AMFI,
        topics=["KYC"],
    )
    kyc_2 = OfficialSource(
        id="groww_mf_kyc",
        url="https://groww.in/p/mutual-fund-kyc",
        title="Groww KYC",
        category=SourceCategory.GROWW,
        topics=["KYC"],
    )
    wd_only_1 = OfficialSource(
        id="groww_balance_withdraw",
        url="https://groww.in/blog/how-can-you-withdraw-money-from-groww-balance",
        title="Groww Withdraw",
        category=SourceCategory.GROWW,
        topics=["withdrawals"],
    )
    allowlist = AllowlistRegistry(
        [kyc_1, kyc_2, wd_only_1],
        allowed_domains={"www.amfiindia.com", "groww.in"},
        topics_by_id={
            "amfi_kyc": ["KYC"],
            "groww_mf_kyc": ["KYC"],
            "groww_balance_withdraw": ["withdrawals"],
        },
    )
    chunks = [
        CorpusChunk(
            id="c_kyc_1",
            source_id="amfi_kyc",
            section_heading="KYC",
            text="AMFI KYC requires PAN and Aadhaar verification before mutual fund investing.",
            content_hash="h1",
            embedding=embedder.embed_query("KYC PAN Aadhaar verification"),
        ),
        CorpusChunk(
            id="c_kyc_2",
            source_id="groww_mf_kyc",
            section_heading="e-KYC",
            text="Groww supports CKYC and Aadhaar OTP verification for mutual fund KYC onboarding.",
            content_hash="h2",
            embedding=embedder.embed_query("Groww CKYC Aadhaar OTP"),
        ),
        CorpusChunk(
            id="c_wd_1",
            source_id="groww_balance_withdraw",
            section_heading="Withdrawal",
            text="Groww Balance withdrawals typically settle to your bank account.",
            content_hash="h3",
            embedding=embedder.embed_query("Groww Balance withdrawal"),
        ),
    ]
    agent = ExplainerAgent(
        sources=[kyc_1, kyc_2, wd_only_1],
        chunks=chunks,
        allowlist=allowlist,
        embedder=embedder,
        llm=FakeLLM(),
    )
    ranked = [
        Theme(
            id="TH-1",
            run_id="WR-1",
            theme_name="payments",
            rank=1,
            review_count=40,
            review_ids=["r1"],
        ),
        Theme(
            id="TH-2",
            run_id="WR-1",
            theme_name="withdrawals",
            rank=2,
            review_count=30,
            review_ids=["r2"],
        ),
        Theme(
            id="TH-3", run_id="WR-1", theme_name="KYC", rank=3, review_count=20, review_ids=["r3"]
        ),
    ]
    res = agent.generate(run_id="WR-1", ranked_themes=ranked)
    assert res.covered is True
    assert res.tried_themes == ["payments", "withdrawals", "KYC"]
    assert res.explainer is not None
    assert res.explainer.topic == "KYC"
    assert set(res.explainer.source_ids) == {"amfi_kyc", "groww_mf_kyc"}

    # Now remove one KYC source so NO theme has >= 2 sources -> NO_COVERAGE_PARTIAL
    csv_mini = tmp_path / "mini_reviews.csv"
    csv_mini.write_text(
        "review_id,rating,review_text,created_at\n"
        "rev-1,1,My UPI payment for SIP failed twice today and amount got stuck.,"
        "2026-12-10 10:00:00\n"
        "rev-2,2,Withdrawal from Groww balance is taking too long to reach bank.,"
        "2026-12-10 11:00:00\n"
        "rev-3,1,KYC verification status is still pending after PAN upload.,"
        "2026-12-10 12:00:00\n",
        encoding="utf-8",
    )
    partial_allowlist = AllowlistRegistry(
        [kyc_1, wd_only_1],
        allowed_domains={"www.amfiindia.com", "groww.in"},
        topics_by_id={"amfi_kyc": ["KYC"], "groww_balance_withdraw": ["withdrawals"]},
    )
    graph = WeeklyGraph(
        embedder=embedder,
        llm=FakeLLM(),
        allowlist=partial_allowlist,
        sources=[kyc_1, wd_only_1],
        chunks=[chunks[0], chunks[2]],
        clock=FakeClock(),
        csv_path=csv_mini,
    )
    out = graph.run("W12")
    assert out.run.status == WeeklyRunStatus.NO_COVERAGE_PARTIAL
    assert out.explainer is None
    assert len(out.pulse.quotes) == 3
    assert len(out.pulse.actions) == 3
    assert out.pulse.word_count <= PULSE_MAX_WORDS


def test_all_12_weeks_w01_to_w12_autonomous_exit_gate() -> None:
    sf, allowlist, embedder, clock = _setup_corpus_session()
    with sf() as session:
        svc = WeeklyService(
            session,
            llm=FakeLLM(),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
        chunks_by_id = {c.id: c for c in CorpusRepository(session).list_chunks()}

        for week_num in range(1, 13):
            wlabel = f"W{week_num:02d}"
            bundle = svc.run_week_sync(wlabel, seed=42)

            assert bundle.run.status in {
                WeeklyRunStatus.AWAITING_APPROVAL,
                WeeklyRunStatus.NO_COVERAGE_PARTIAL,
            }, f"{wlabel} ended in {bundle.run.status} (error={bundle.run.error})"
            assert 1 <= len(bundle.themes) <= MAX_THEMES

            stored_reviews = ReviewRepository(session).list_by_week(wlabel)
            reviews_by_id = {r.review_id: r for r in stored_reviews}
            assert len(stored_reviews) > 0
            top3_review_ids = {rid for t in bundle.themes[:3] for rid in t.review_ids}

            # Every theme has non-empty, valid, traceable review_ids in play_store_reviews
            for theme in bundle.themes:
                assert theme.review_count == len(theme.review_ids) > 0
                for rid in theme.review_ids:
                    assert rid in reviews_by_id

            # Pulse caps & verbatim quote substring traceability (1-2 stars in top 3 only)
            assert bundle.pulse is not None
            assert bundle.pulse.word_count <= PULSE_MAX_WORDS
            assert len(bundle.pulse.quotes) == 3
            assert len(bundle.pulse.actions) == 3
            pulse_val = validate_pulse(
                bundle.pulse.markdown,
                quotes=bundle.pulse.quotes,
                actions=bundle.pulse.actions,
                reviews_by_id=reviews_by_id,
            )
            assert pulse_val.valid, f"{wlabel} pulse failed validation: {pulse_val.reasons}"
            for q in bundle.pulse.quotes:
                rev = reviews_by_id[q["review_id"]]
                assert rev.quote_eligible is True
                assert rev.rating <= 2
                assert q["review_id"] in top3_review_ids
                assert q["text"] in rev.sanitized_text
                assert not detect_pii(q["text"]).has_pii

            # Explainer caps, 2 allowlisted links, and numeric/date grounding when covered
            if bundle.run.status == WeeklyRunStatus.AWAITING_APPROVAL:
                assert bundle.explainer is not None
                assert bundle.explainer.status == ExplainerStatus.STAGED
                assert 1 <= len(bundle.explainer.bullets) <= EXPLAINER_MAX_BULLETS
                assert len(bundle.explainer.source_ids) == 2
                exp_val = validate_explainer(
                    bundle.explainer.bullets,
                    bundle.explainer.source_ids,
                    allowlist=allowlist,
                )
                assert exp_val.valid, f"{wlabel} explainer failed validation: {exp_val.reasons}"
                ev_texts = [chunks_by_id[ev.chunk_id].text for ev in bundle.explainer.evidence]
                gr = verify_grounding(bundle.explainer.bullets, ev_texts)
                assert gr.grounded, f"{wlabel} explainer ungrounded: {gr.missing_tokens}"

        # Verify all 10,621 reviews across W01-W12 stored with zero PII hits
        all_db_reviews = session.execute(select(PlayStoreReviewORM)).scalars().all()
        assert len(all_db_reviews) == 10621
        for row in all_db_reviews:
            assert not detect_pii(row.sanitized_text).has_pii


def test_pulse_rewrites_once_when_over_250_words_and_never_cuts_mid_sentence() -> None:
    reviews = {
        f"rev-q{i}": sanitize_reviews(
            [
                RawReviewRow(
                    review_id=f"rev-q{i}",
                    rating=1,
                    review_text=(
                        f"Customer support complaint {i} explaining delayed withdrawal settlement "
                        "and unclear status updates across multiple days without resolution."
                    ),
                    created_at=datetime(2026, 12, 10, 10, i, 0),
                    review_date=date(2026, 12, 10),
                    week_label="W12",
                )
            ],
            batch_id="RB-pulse",
        ).reviews[0]
        for i in range(1, 4)
    }
    themes = [
        Theme(
            id="TH-1",
            run_id="WR-1",
            theme_name="withdrawals",
            rank=1,
            review_count=40,
            review_ids=["rev-q1"],
            confusion_summary="Users report delayed withdrawal payouts across bank settlements.",
        ),
        Theme(
            id="TH-2",
            run_id="WR-1",
            theme_name="payments",
            rank=2,
            review_count=30,
            review_ids=["rev-q2"],
            confusion_summary="Users report UPI mandate failures during SIP execution.",
        ),
        Theme(
            id="TH-3",
            run_id="WR-1",
            theme_name="onboarding",
            rank=3,
            review_count=20,
            review_ids=["rev-q3"],
            confusion_summary="Users report slow customer care responses during setup.",
        ),
    ]

    calls = {"draft": 0, "rewrite": 0}
    long_sentence = (
        "This first sentence contains a lot of extra descriptive operational commentary about "
        "multiple unrelated support queues and escalation workflows across regional teams. "
        "This second sentence adds even more verbose context that pushes the pulse over limit."
    )

    def responder(prompt: str, schema):  # noqa: ARG001
        if schema is PulseDraftOutput:
            calls["draft"] += 1
            return PulseDraftOutput(
                overview=f"Analysed 90 reviews for W12. {long_sentence} {long_sentence}",
                selected_review_ids=["rev-q1", "rev-q2", "rev-q3"],
                actions=[
                    f"Clarify withdrawal timelines inline. {long_sentence}",
                    f"Surface live UPI mandate status codes. {long_sentence}",
                    f"Improve onboarding support SLAs. {long_sentence}",
                ],
            )
        if schema is PulseRewriteOutput:
            calls["rewrite"] += 1
            return PulseRewriteOutput(
                overview=(
                    "Analysed 90 reviews for W12 across withdrawals, payments, and onboarding."
                ),
                theme_summaries=[
                    "Users face withdrawal settlement delays.",
                    "Users face UPI mandate failures.",
                    "Users report slow onboarding support.",
                ],
                actions=[
                    "Clarify withdrawal payout timelines inline.",
                    "Surface live UPI mandate failure codes.",
                    "Improve onboarding support response SLAs.",
                ],
            )
        return schema.model_validate({})

    agent = PulseAgent(llm=FakeLLM(structured_responder=responder))
    pulse = agent.generate(
        run_id="WR-1",
        week_label="W12",
        top_themes=themes,
        reviews_by_id=reviews,
        total_reviews=788,
        analysed_reviews=90,
    )
    assert calls["draft"] == 1
    assert calls["rewrite"] == 1
    assert pulse.word_count <= PULSE_MAX_WORDS
    assert "90" in pulse.markdown.splitlines()[2]
    assert "788" not in pulse.markdown.splitlines()[2]
    for action in pulse.actions:
        assert action[-1] in ".!?"


def test_pulse_quotes_reject_praise_and_require_1_to_2_stars_in_top_3() -> None:
    raw_rows = [
        RawReviewRow(
            review_id="rev-praise-5",
            rating=5,
            review_text="Very much useful app and superb quality for mutual funds.",
            created_at=datetime(2026, 12, 10, 10, 0, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-praise-4",
            rating=4,
            review_text="Good app overall with fast interface and easy layout.",
            created_at=datetime(2026, 12, 10, 10, 1, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-top1-low",
            rating=1,
            review_text="Withdrawal to bank account has been pending for three days.",
            created_at=datetime(2026, 12, 10, 10, 2, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-top2-low",
            rating=2,
            review_text="UPI AutoPay mandate keeps failing during monthly SIP debit.",
            created_at=datetime(2026, 12, 10, 10, 3, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-top3-low",
            rating=1,
            review_text="Customer care does not respond to onboarding tickets.",
            created_at=datetime(2026, 12, 10, 10, 4, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
        RawReviewRow(
            review_id="rev-theme4-low",
            rating=1,
            review_text="KYC document upload fails repeatedly with server timeout.",
            created_at=datetime(2026, 12, 10, 10, 5, 0),
            review_date=date(2026, 12, 10),
            week_label="W12",
        ),
    ]
    reviews = {
        r.review_id: r for r in sanitize_reviews(raw_rows, batch_id="RB-praise").reviews
    }
    top_themes = [
        Theme(
            id="TH-1",
            run_id="WR-1",
            theme_name="withdrawals",
            rank=1,
            review_count=20,
            review_ids=["rev-praise-5", "rev-top1-low"],
        ),
        Theme(
            id="TH-2",
            run_id="WR-1",
            theme_name="payments",
            rank=2,
            review_count=15,
            review_ids=["rev-praise-4", "rev-top2-low"],
        ),
        Theme(
            id="TH-3",
            run_id="WR-1",
            theme_name="onboarding",
            rank=3,
            review_count=10,
            review_ids=["rev-top3-low"],
        ),
    ]

    # Even if LLM tries to pick 5-star praise or an out-of-top-3 review, code rejects them.
    def responder(prompt: str, schema):  # noqa: ARG001
        if schema is PulseDraftOutput:
            return PulseDraftOutput(
                overview="Analysed 45 reviews for W12 across top themes.",
                selected_review_ids=["rev-praise-5", "rev-praise-4", "rev-theme4-low"],
                actions=[
                    "Fix withdrawal payout tracking.",
                    "Resolve UPI AutoPay mandate failures.",
                    "Improve onboarding support SLAs.",
                ],
            )
        return schema.model_validate({})

    pulse = PulseAgent(llm=FakeLLM(structured_responder=responder)).generate(
        run_id="WR-1",
        week_label="W12",
        top_themes=top_themes,
        reviews_by_id=reviews,
        total_reviews=100,
        analysed_reviews=45,
    )
    picked_ids = {q["review_id"] for q in pulse.quotes}
    assert picked_ids == {"rev-top1-low", "rev-top2-low", "rev-top3-low"}
    for rid in picked_ids:
        assert reviews[rid].rating <= 2


def test_explainer_returns_no_coverage_for_unrelated_payments_confusion() -> None:
    sf, allowlist, embedder, _ = _setup_corpus_session()
    with sf() as session:
        sources = SourceRepository(session).list_all()
        chunks = CorpusRepository(session).list_chunks()
        agent = ExplainerAgent(
            sources=sources,
            chunks=chunks,
            allowlist=allowlist,
            embedder=embedder,
            llm=FakeLLM(),
        )
        ranked = [
            Theme(
                id="TH-1",
                run_id="WR-1",
                theme_name="payments",
                rank=1,
                review_count=67,
                review_ids=["r1"],
                confusion_summary=(
                    "Users complain about high stock brokerage fees and intraday "
                    "stop-loss execution delays."
                ),
            ),
            Theme(
                id="TH-2",
                run_id="WR-1",
                theme_name="KYC",
                rank=2,
                review_count=26,
                review_ids=["r2"],
                confusion_summary=(
                    "Users face mutual fund KYC verification failures with PAN and Aadhaar."
                ),
            ),
        ]
        res = agent.generate(run_id="WR-1", ranked_themes=ranked)
        assert res.covered is True
        assert res.tried_themes == ["payments", "KYC"]
        assert res.explainer is not None
        assert res.explainer.topic == "KYC"
        assert set(res.explainer.source_ids) <= {
            "amfi_kyc",
            "groww_mf_kyc",
            "sebi_investor_support",
        }

