"""Integration tests for Phase 4 Weekly API, run lock, 202 response, and review traces."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.domain.states import WeeklyRunStatus
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import PlayStoreReviewORM, WeeklyRunORM


def _make_client() -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    app = create_app(
        session_factory=sf,
        clock=FakeClock(),
        llm=FakeLLM(),
        embedder=LocalHashingEmbedder(),
    )
    client = TestClient(app)
    client.headers.update({"X-Cron-Secret": "dev-cron-secret"})
    return client, sf


def test_weekly_api_trigger_latest_run_detail_and_review_trace() -> None:
    client, sf = _make_client()

    # Before any run, /latest returns 404
    assert client.get("/api/weekly/latest").status_code == 404

    # Trigger W11 then W12 via POST /api/weekly/run -> 202 Accepted
    r1 = client.post("/api/weekly/run", json={"week_label": "W11"})
    assert r1.status_code == 202
    trig1 = r1.json()
    assert trig1["week_label"] == "W11"
    assert trig1["run_id"]

    r2 = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert r2.status_code == 202
    trig2 = r2.json()
    assert trig2["week_label"] == "W12"

    # Fetch /api/weekly/runs/{id}
    detail_res = client.get(f"/api/weekly/runs/{trig2['run_id']}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["run"]["status"] == "AWAITING_APPROVAL"
    assert 1 <= len(detail["themes"]) <= 5
    assert detail["pulse"]["word_count"] <= 250
    assert len(detail["pulse"]["quotes"]) == 3
    assert len(detail["pulse"]["actions"]) == 3
    assert detail["explainer"] is not None
    assert len(detail["explainer"]["bullets"]) <= 6
    assert len(detail["explainer"]["source_urls"]) == 2
    assert len(detail["trends"]) >= 1

    # Fetch /api/weekly/latest
    latest_res = client.get("/api/weekly/latest")
    assert latest_res.status_code == 200
    assert latest_res.json()["run"]["id"] == trig2["run_id"]

    # Fetch /api/weekly/runs list
    runs_res = client.get("/api/weekly/runs")
    assert runs_res.status_code == 200
    runs_body = runs_res.json()
    assert runs_body["total"] == 2
    assert len(runs_body["available_weeks"]) == 12

    # Clickable quote trace: GET /api/reviews/{review_id}
    for quote in detail["pulse"]["quotes"]:
        trace_res = client.get(f"/api/reviews/{quote['review_id']}")
        assert trace_res.status_code == 200
        trace = trace_res.json()
        assert trace["review_id"] == quote["review_id"]
        assert trace["quote_eligible"] is True
        assert quote["text"] in trace["sanitized_text"]
        assert trace["week_label"] == "W12"

    assert client.get("/api/reviews/nonexistent-review-id").status_code == 404

    # Re-running W12 does not duplicate play_store_reviews
    with sf() as session:
        before_count = len(session.execute(select(PlayStoreReviewORM.review_id)).scalars().all())
    r_dup = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert r_dup.status_code == 202
    with sf() as session:
        after_count = len(session.execute(select(PlayStoreReviewORM.review_id)).scalars().all())
    assert before_count == after_count


def test_weekly_run_lock_returns_409_when_active() -> None:
    client, sf = _make_client()

    with sf() as session:
        session.add(
            WeeklyRunORM(
                id="WR-locked1",
                week_label="W12",
                status=WeeklyRunStatus.RUNNING.value,
                triggered_at=datetime.now(UTC),
            )
        )
        session.commit()

    resp = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert resp.status_code == 409
    assert "already" in resp.json()["detail"].lower()
