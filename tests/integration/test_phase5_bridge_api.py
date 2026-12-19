"""Integration end-to-end tests for Phase 5 bidirectional bridge & API endpoints."""

from __future__ import annotations

import csv
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.domain.states import ExplainerStatus
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
REPEAT_SET_CSV = REPO_ROOT / "data" / "raw" / "questions" / "repeat_set.csv"

_THEME_FOLLOWUP_QUESTIONS: dict[str, str] = {
    "KYC": "How do I complete mutual fund KYC verification on Groww?",
    "payments": "How do I set up UPI AutoPay mandate for SIP on Groww?",
    "withdrawals": "How do mutual fund redemptions and withdrawals work on Groww?",
    "statements": "How do I download my capital gains statement on Groww?",
    "onboarding": "How does mutual fund and demat onboarding work on Groww?",
}


def _make_client(
    *, settings: Settings | None = None
) -> tuple[TestClient, sessionmaker[Session], FakeClock]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    clock = FakeClock()
    app = create_app(
        session_factory=sf,
        clock=clock,
        llm=FakeLLM(),
        embedder=LocalHashingEmbedder(),
        settings=settings,
    )
    client = TestClient(app)
    login_res = client.post(
        "/api/auth/login",
        json={"username": "reviewer", "password": "reviewer-dev-pass"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    client.headers.update(
        {
            "Authorization": f"Bearer {token}",
            "X-Cron-Secret": "dev-cron-secret",
        }
    )
    return client, sf, clock


def test_phase5_live_bidirectional_bridge_and_api_endpoints() -> None:
    client, sf, clock = _make_client()

    # 1. Direction 1 (Response -> Weekly): ingest all 5 repeat_set.csv variants
    with REPEAT_SET_CSV.open("r", encoding="utf-8") as f:
        variants = list(csv.DictReader(f))
    for row in variants:
        r = client.post("/api/queue/ingest", json={"question_text": row["question_text"]})
        assert r.status_code == 201
        assert r.json()["cluster_key"] == "expense_ratio:hdfc_mid_cap"

    # GET /api/questions/frequency reports count=5 and threshold hit
    freq_res = client.get("/api/questions/frequency")
    assert freq_res.status_code == 200
    freq = freq_res.json()
    assert freq["window_days"] == 7
    assert freq["threshold"] == 5
    assert any(
        h["cluster_key"] == "expense_ratio:hdfc_mid_cap"
        and h["count"] == 5
        and h["meets_threshold"]
        for h in freq["threshold_hits"]
    )

    # Trigger W11 then W12 so W12 has both surfaced_questions and week-over-week trends
    r_w11 = client.post("/api/weekly/run", json={"week_label": "W11"})
    assert r_w11.status_code == 202
    r_w12 = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert r_w12.status_code == 202
    w12_id = r_w12.json()["run_id"]

    w12_res = client.get(f"/api/weekly/runs/{w12_id}")
    assert w12_res.status_code == 200
    w12 = w12_res.json()
    assert w12["run"]["status"] == "AWAITING_APPROVAL"
    assert len(w12["trends"]) >= 1
    assert any(
        sq.get("cluster_key") == "expense_ratio:hdfc_mid_cap" and sq.get("count") == 5
        for sq in w12["pulse"]["surfaced_questions"]
    )
    assert "expense_ratio:hdfc_mid_cap" in w12["pulse"]["markdown"]

    explainer = w12["explainer"]
    assert explainer is not None
    assert explainer["status"] == "STAGED"

    # 2. Direction 2 (Weekly -> Response): activate explainer -> Tier 1 CANONICAL_REUSE
    with sf() as session:
        c_svc = CanonicalService(
            ExplainerRepository(session),
            weekly_repo=WeeklyRepository(session),
            clock=clock,
        )
        c_svc.promote(explainer["id"])

    exp_list_res = client.get("/api/explainers", params={"status": "ACTIVE"})
    assert exp_list_res.status_code == 200
    exp_list = exp_list_res.json()
    assert exp_list["active_count"] == 1
    active_exp = exp_list["explainers"][0]
    assert active_exp["id"] == explainer["id"]
    assert active_exp["origin_theme"] == explainer["topic"]
    assert active_exp["week_label"] == "W12"
    assert len(active_exp["source_urls"]) == 2
    assert active_exp["approved_at"] is not None
    assert active_exp["reuse_count"] == 0

    followup_q = _THEME_FOLLOWUP_QUESTIONS[active_exp["topic"]]
    reuse_res = client.post("/api/queue/ingest", json={"question_text": followup_q})
    assert reuse_res.status_code == 201
    reuse_body = reuse_res.json()
    assert reuse_body["status"] == "DRAFT_READY"
    assert reuse_body["draft"]["retrieval_mode"] == "CANONICAL_REUSE"
    assert reuse_body["draft"]["canonical_explainer_id"] == explainer["id"]
    assert reuse_body["draft"]["citation_url"] in active_exp["source_urls"]

    # Claim provenance endpoint resolves the Tier 1 draft cleanly
    claims_res = client.get(f"/api/sources/claims/{reuse_body['draft']['id']}")
    assert claims_res.status_code == 200
    claims = claims_res.json()
    assert claims["retrieval_mode"] == "CANONICAL_REUSE"
    assert claims["citation_url"] in active_exp["source_urls"]
    assert len(claims["evidence"]) >= 1

    # Verify reuse_count incremented to 1 in GET /api/explainers/{id}
    exp_detail_res = client.get(f"/api/explainers/{explainer['id']}")
    assert exp_detail_res.status_code == 200
    assert exp_detail_res.json()["reuse_count"] == 1
    assert exp_detail_res.json()["status"] == ExplainerStatus.ACTIVE.value
