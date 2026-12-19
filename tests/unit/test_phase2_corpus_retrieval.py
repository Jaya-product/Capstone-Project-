"""Phase 2 tests: corpus indexing, chunking, refresh job, hybrid retrieval, and /api/sources."""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.fakes import FakeClock, FakeEmbedder

from groww_ops.api.main import create_app
from groww_ops.corpus.chunker import chunk_source
from groww_ops.corpus.fetcher import FetchResult
from groww_ops.corpus.indexer import index_corpus
from groww_ops.corpus.refresh_job import run_refresh_job
from groww_ops.domain.errors import DisallowedSourceError
from groww_ops.domain.models import CorpusChunk, OfficialSource, SourceCategory
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.normalize import normalize_text
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.retrieval.corpus_search import corpus_search
from groww_ops.retrieval.hybrid import HybridRetriever

RETRIEVAL_LABELS_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "raw" / "eval" / "retrieval_labels.csv"
)


@pytest.fixture(scope="module")
def indexed_corpus(tmp_path_factory: pytest.TempPathFactory):
    tmp_path = tmp_path_factory.mktemp("phase2_corpus")
    db_path = tmp_path / "phase2.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    embedder = FakeEmbedder(dim=64)
    registry = AllowlistRegistry.from_manifest()
    clock = FakeClock(datetime(2026, 12, 16, 12, 0, tzinfo=UTC))

    with SessionLocal() as session:
        src_repo = SourceRepository(session)
        corp_repo = CorpusRepository(session)
        src_count, chunk_count = index_corpus(
            source_repo=src_repo,
            corpus_repo=corp_repo,
            embedder=embedder,
            allowlist=registry,
            clock=clock,
        )
        sources = src_repo.list_all()
        chunks = corp_repo.list_chunks()
    retriever = HybridRetriever(chunks, sources, allowlist=registry)
    return SessionLocal, embedder, registry, clock, src_count, chunk_count, sources, retriever


def test_retrieval_eval_labels_hit_rate_and_allowlist(indexed_corpus) -> None:
    _SessionLocal, embedder, registry, _clock, src_count, chunk_count, sources, retriever = (
        indexed_corpus
    )
    assert src_count == 34
    assert chunk_count > 100

    with RETRIEVAL_LABELS_PATH.open("r", encoding="utf-8") as f:
        eval_rows = list(csv.DictReader(f))
    assert len(eval_rows) == 20

    top3_hits = 0
    for row in eval_rows:
        res = corpus_search(
            row["question_text"],
            retriever=retriever,
            sources=sources,
            embedder=embedder,
            allowlist=registry,
            top_k=3,
        )
        assert res.covered is True, f"Expected coverage for {row['eval_id']}"
        assert len(res.evidence) >= 1
        # Every returned chunk must resolve to an exact allowlisted official URL.
        for ev in res.evidence:
            assert ev.url is not None
            registry.validate_url(ev.url)

        top3_source_ids = [h.source.id for h in res.hits[:3]]
        if row["expected_source_id"] in top3_source_ids:
            top3_hits += 1

    hit_rate = top3_hits / len(eval_rows)
    assert hit_rate >= 0.80, f"Top-3 retrieval hit rate {hit_rate:.2%} < 80% ({top3_hits}/20)"


def test_unanswerable_queries_return_empty_evidence_and_attempted_docs(indexed_corpus) -> None:
    _SessionLocal, embedder, registry, _clock, _s, _c, sources, retriever = indexed_corpus

    for query in (
        "What is the expense ratio of SBI Small Cap Fund Direct Plan?",
        "What is the exit load of Parag Parikh Flexi Cap Fund?",
        "Does HDFC Mutual Fund offer a Bitcoin Spot ETF?",
        "What is today's NAV of HDFC Mid-Cap Fund?",
        "What is the capital gains tax rule on mutual funds in the United Kingdom?",
        "xyzzy qwerty nonexistent mutual fund rule",
    ):
        res = corpus_search(
            query,
            retriever=retriever,
            sources=sources,
            embedder=embedder,
            allowlist=registry,
            top_k=3,
        )
        assert res.covered is False
        assert res.evidence == []
        assert res.hits == []
        assert 3 <= len(res.attempted_docs) <= 5


def test_disallowed_url_raises_disallowed_source_error() -> None:
    registry = AllowlistRegistry.from_manifest()
    bad_source = OfficialSource(
        id="bad_blog",
        url="https://unofficial-blog.example.com/hdfc-mid-cap",
        title="Unofficial Blog",
        category=SourceCategory.AMC,
    )
    bad_chunk = CorpusChunk(
        id="bad_chunk_0",
        source_id="bad_blog",
        section_heading="Fees",
        text="Exit load is 1%",
        content_hash="abc",
        embedding=[1.0] * 8,
    )
    with pytest.raises(DisallowedSourceError):
        HybridRetriever([bad_chunk], [bad_source], allowlist=registry)


def test_section_aware_table_chunking_and_scheme_isolation(indexed_corpus) -> None:
    # P2-01: Table header context preserved on chunk rows
    src = OfficialSource(
        id="amfi_ter",
        url="https://www.amfiindia.com/ter-of-mf-schemes",
        title="AMFI TER Guide",
        category=SourceCategory.AMFI,
    )
    html = (
        "<html><body><main>"
        "<h2>Exit Load Schedule</h2>"
        "<table>"
        "<tr><th>Holding Period</th><th>Exit Load</th></tr>"
        "<tr><td>Up to 1 year</td><td>1.00%</td></tr>"
        "<tr><td>After 1 year</td><td>Nil</td></tr>"
        "</table>"
        "</main></body></html>"
    )
    fetch_res = FetchResult(
        source_id="amfi_ter",
        url=src.url,
        html=html,
        normalized_text="Exit Load Schedule Holding Period Exit Load Up to 1 year 1.00%",
        content_hash="h1",
        fetched_at=datetime(2026, 12, 16, tzinfo=UTC),
    )
    chunks = chunk_source(src, fetch_res)
    assert len(chunks) == 1
    assert "Holding Period | Exit Load" in chunks[0].text
    assert "Up to 1 year | 1.00%" in chunks[0].text

    # P2-02: Target scheme outranks other HDFC schemes sharing boilerplate disclaimers
    _SessionLocal, embedder, _reg, _clock, _s, _c, _sources, retriever = indexed_corpus
    hits = retriever.search(
        "What is the exit load of HDFC Balanced Advantage Fund?",
        embedder=embedder,
        top_k=3,
    )
    assert hits[0].source.id == "hdfc_balanced_advantage"


def test_refresh_job_noise_idempotency_failure_retention_and_stale_flag(
    tmp_path: Path, indexed_corpus
) -> None:
    SessionLocal, embedder, registry, clock, _s, _c, _sources, _ret = indexed_corpus
    # Copy-independent test using SessionLocal from fixture on a clean DB or run against dedicated:
    db_path = tmp_path / "refresh.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    RefreshSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    refresh_clock = FakeClock(datetime(2026, 12, 16, 12, 0, tzinfo=UTC))
    _ = SessionLocal, clock

    with RefreshSession() as session:
        src_repo = SourceRepository(session)
        corp_repo = CorpusRepository(session)
        index_corpus(
            source_repo=src_repo,
            corpus_repo=corp_repo,
            embedder=embedder,
            allowlist=registry,
            clock=refresh_clock,
        )
        target = src_repo.get("amfi_kyc")
        assert target is not None
        orig_hash = target.content_hash
        orig_checked = target.last_checked_at
        orig_chunks = corp_repo.list_chunks("amfi_kyc")

        # 1. Volatile HTML noise only (P2-04): should detect unchanged body, advance last_checked_at
        snapshot_html = (
            Path(__file__).resolve().parents[2]
            / "data"
            / "raw"
            / "sources"
            / "snapshots"
            / "amfi_kyc.html"
        ).read_text(encoding="utf-8")
        noisy_html = snapshot_html + (
            "<script nonce='xyz999'>console.log('cachebuster')</script>"
            "<footer>Copyright 2027</footer>"
        )
        refresh_clock.advance(hours=6)
        stale_calls: list[str] = []
        rep_noise = run_refresh_job(
            source_repo=src_repo,
            corpus_repo=corp_repo,
            embedder=embedder,
            allowlist=registry,
            clock=refresh_clock,
            source_ids=["amfi_kyc"],
            http_get=lambda _u: (200, noisy_html),
            on_source_changed=lambda sid: stale_calls.append(sid) or [f"exp_{sid}"],
        )
        assert rep_noise.unchanged_count == 1
        assert rep_noise.updated_count == 0
        assert stale_calls == []
        after_noise = src_repo.get("amfi_kyc")
        assert after_noise is not None
        assert after_noise.content_hash == orig_hash
        assert after_noise.last_checked_at > orig_checked

        # 2. Failed 503 / empty / bot block (P2-05): alert raised, chunks & date preserved
        t_before_fail = after_noise.last_checked_at
        refresh_clock.advance(hours=6)
        rep_fail = run_refresh_job(
            source_repo=src_repo,
            corpus_repo=corp_repo,
            embedder=embedder,
            allowlist=registry,
            clock=refresh_clock,
            source_ids=["amfi_kyc"],
            http_get=lambda _u: (503, "Service Unavailable"),
        )
        assert rep_fail.failed_count == 1
        assert len(rep_fail.alerts) == 1
        after_fail = src_repo.get("amfi_kyc")
        assert after_fail is not None
        assert after_fail.last_checked_at == t_before_fail
        assert len(corp_repo.list_chunks("amfi_kyc")) == len(orig_chunks)

        # 3. Genuine content update: updates hash, chunks, and flags explainers stale
        refresh_clock.advance(hours=6)
        updated_html = (
            "<html><body><main>"
            "<h1>AMFI KYC Updated Guidelines</h1>"
            "<p>"
            + ("Updated mutual fund KYC validation requires Aadhaar or DigiLocker. " * 6)
            + "</p>"
            "</main></body></html>"
        )
        rep_upd = run_refresh_job(
            source_repo=src_repo,
            corpus_repo=corp_repo,
            embedder=embedder,
            allowlist=registry,
            clock=refresh_clock,
            source_ids=["amfi_kyc"],
            http_get=lambda _u: (200, updated_html),
            on_source_changed=lambda sid: [f"exp_{sid}"],
        )
        assert rep_upd.updated_count == 1
        assert rep_upd.stale_explainer_ids == ["exp_amfi_kyc"]
        after_upd = src_repo.get("amfi_kyc")
        assert after_upd is not None
        assert after_upd.content_hash != orig_hash
        assert after_upd.last_checked_at > t_before_fail


def test_get_api_sources_endpoint_and_filters(indexed_corpus) -> None:
    SessionLocal, *_rest = indexed_corpus
    app = create_app(session_factory=SessionLocal)
    client = TestClient(app)

    resp = client.get("/api/sources")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 34
    assert len(data["sources"]) == 34
    assert all(s["chunk_count"] > 0 for s in data["sources"])

    resp_amc = client.get("/api/sources", params={"category": "AMC"})
    assert resp_amc.status_code == 200
    assert resp_amc.json()["total"] == 15

    resp_q = client.get("/api/sources", params={"q": "hdfc_mid_cap"})
    assert resp_q.status_code == 200
    assert resp_q.json()["total"] == 1
    assert resp_q.json()["sources"][0]["id"] == "hdfc_mid_cap"


def test_faq_headings_match_their_own_answers_across_funds(indexed_corpus) -> None:
    """Fail if any FAQ question heading is paired with an adjacent FAQ's answer."""
    SessionLocal, *_rest = indexed_corpus
    snapshots_dir = Path(__file__).resolve().parents[2] / "data" / "raw" / "sources" / "snapshots"
    fund_ids = (
        "hdfc_small_cap",
        "hdfc_flexi_cap",
        "hdfc_focused",
        "hdfc_mid_cap",
        "hdfc_liquid",
    )

    with SessionLocal() as session:
        corp_repo = CorpusRepository(session)
        for fid in fund_ids:
            html = (snapshots_dir / f"{fid}.html").read_text(encoding="utf-8")
            soup = BeautifulSoup(html, "html.parser")
            faq_pairs: list[tuple[str, str]] = []
            for ld in soup.find_all("script", type="application/ld+json"):
                if not ld.string:
                    continue
                try:
                    data = json.loads(ld.string)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict) and data.get("@type") == "FAQPage":
                    for item in data.get("mainEntity", []):
                        q_name = " ".join(str(item.get("name", "")).split())
                        ans = normalize_text(
                            " ".join(
                                str((item.get("acceptedAnswer") or {}).get("text", "")).split()
                            )
                        )
                        if q_name and ans:
                            faq_pairs.append((q_name, ans))

            assert len(faq_pairs) >= 2, f"Expected >=2 FAQs in {fid}"
            chunks = corp_repo.list_chunks(fid)
            by_heading: dict[str, list[str]] = {}
            for ch in chunks:
                by_heading.setdefault(ch.section_heading, []).append(ch.text)

            for idx, (q_name, ans) in enumerate(faq_pairs):
                matched_texts = by_heading.get(q_name, [])
                assert matched_texts, f"[{fid}] Missing chunk for FAQ heading: {q_name!r}"
                combined = " ".join(matched_texts)
                ans_probe = ans[:60]
                assert ans_probe in combined, (
                    f"[{fid}] FAQ heading {q_name!r} missing its own answer probe {ans_probe!r}; "
                    f"got {combined[:160]!r}"
                )
                if idx + 1 < len(faq_pairs):
                    next_q, _next_ans = faq_pairs[idx + 1]
                    assert next_q not in combined, (
                        f"[{fid}] FAQ heading {q_name!r} leaked next FAQ question {next_q!r}"
                    )
