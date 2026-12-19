"""Integration tests for Phase 7 RBAC, cron protection, rate limit, SKIP LOCKED, and recovery."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.dry_run_mcp import DryRunMCP
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.domain.states import QuestionStatus
from groww_ops.persistence.db import Base, create_db_engine, get_session_factory
from groww_ops.services.queue_service import QueueService


def _make_client(
    *,
    rate_limit_requests: int = 30,
    rate_limit_window_seconds: int = 60,
    timeout_seconds: int = 300,
) -> tuple[TestClient, sessionmaker[Session], FakeClock]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    clock = FakeClock(datetime(2026, 12, 18, 12, 0, tzinfo=UTC))
    settings = Settings(
        MCP_MODE="dry_run",
        LLM_MODE="fake",
        CRON_SECRET="phase7-cron-secret",
        SESSION_SECRET="phase7-session-secret",
        REVIEWER_USERNAME="reviewer",
        REVIEWER_PASSWORD="reviewer-password",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD="admin-password",
        INGEST_RATE_LIMIT_REQUESTS=rate_limit_requests,
        INGEST_RATE_LIMIT_WINDOW_SECONDS=rate_limit_window_seconds,
        QUEUE_PROCESSING_TIMEOUT_SECONDS=timeout_seconds,
        GOOGLE_DOC_ID="doc-phase7-001",
    )
    app = create_app(
        session_factory=sf,
        clock=clock,
        llm=FakeLLM(),
        embedder=LocalHashingEmbedder(),
        mcp_client=DryRunMCP(),
        settings=settings,
    )
    app.state.refresh_http_get = lambda url: (200, "<html><body><h1>Unchanged</h1></body></html>")
    return TestClient(app), sf, clock


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_unauthenticated_writes_401_and_rbac_reviewer_vs_admin_and_attribution() -> None:
    client, _sf, _clock = _make_client()

    # 1. Unauthenticated write & admin endpoints return 401
    assert client.get("/api/auth/me").status_code == 401
    assert (
        client.post(
            "/api/queue/ingest",
            json={"question_text": "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?"},
        ).status_code
        == 401
    )
    assert (
        client.patch("/api/queue/Q-1/draft", json={"draft_text": "Updated text."}).status_code
        == 401
    )
    assert client.post("/api/queue/Q-1/approve").status_code == 401
    assert client.post("/api/queue/Q-1/reject").status_code == 401
    assert client.post("/api/weekly/run", json={"week_label": "W12"}).status_code == 401
    assert client.post("/api/approvals/AA-1/approve").status_code == 401
    assert client.post("/api/approvals/AA-1/reject").status_code == 401
    assert client.post("/api/admin/corpus/refresh", json={}).status_code == 401
    assert client.get("/api/admin/traces").status_code == 401
    assert client.post("/api/admin/queue/recover-timeouts").status_code == 401

    # Wrong cron secret returns 403
    assert (
        client.post(
            "/api/weekly/run",
            headers={"X-Cron-Secret": "wrong-secret"},
            json={"week_label": "W12"},
        ).status_code
        == 403
    )

    rev_headers = _login_headers(client, "reviewer", "reviewer-password")
    adm_headers = _login_headers(client, "admin", "admin-password")

    assert client.get("/api/auth/me", headers=rev_headers).json() == {
        "username": "reviewer",
        "role": "reviewer",
        "demo_mode": False,
    }
    assert client.get("/api/auth/me", headers=adm_headers).json() == {
        "username": "admin",
        "role": "admin",
        "demo_mode": False,
    }

    # 2. Reviewer CAN ingest & edit & approve queue items; edited_by comes from session
    question_text = "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?"
    ing = client.post(
        "/api/queue/ingest",
        headers=rev_headers,
        json={"question_text": question_text},
    )
    assert ing.status_code == 201
    q_item = ing.json()

    edit = client.patch(
        f"/api/queue/{q_item['id']}/draft",
        headers=rev_headers,
        json={
            "draft_text": "HDFC Mid-Cap Fund Direct Plan has a Total Expense Ratio of 0.73%.",
            "expected_version": 1,
        },
    )
    assert edit.status_code == 200
    assert edit.json()["versions"][-1]["edited_by"] == "reviewer"

    # Reviewer CANNOT access admin endpoints or trigger weekly run without cron secret -> 403
    assert client.post("/api/admin/corpus/refresh", headers=rev_headers, json={}).status_code == 403
    assert client.get("/api/admin/traces", headers=rev_headers).status_code == 403
    assert client.post("/api/admin/queue/recover-timeouts", headers=rev_headers).status_code == 403
    assert (
        client.post("/api/weekly/run", headers=rev_headers, json={"week_label": "W12"}).status_code
        == 403
    )

    # 3. Cron secret CAN trigger weekly run -> 202, and reviewer CAN decide approval actions
    cron_run = client.post(
        "/api/weekly/run",
        headers={"X-Cron-Secret": "phase7-cron-secret"},
        json={"week_label": "W12"},
    )
    assert cron_run.status_code == 202

    approvals = client.get("/api/approvals").json()["actions"]
    assert len(approvals) == 5
    app_res = client.post(f"/api/approvals/{approvals[0]['id']}/approve", headers=rev_headers)
    assert app_res.status_code == 200
    assert app_res.json()["decided_by"] == "reviewer"

    # Admin CAN decide approval action -> decided_by == "admin"
    adm_app = client.post(f"/api/approvals/{approvals[1]['id']}/reject", headers=adm_headers)
    assert adm_app.status_code == 200
    assert adm_app.json()["decided_by"] == "admin"

    # 4. Admin CAN refresh corpus & export traces (zero free text!)
    ref = client.post(
        "/api/admin/corpus/refresh",
        headers=adm_headers,
        json={"source_ids": ["hdfc_mid_cap"]},
    )
    assert ref.status_code == 200
    assert ref.json()["checked_count"] == 1

    traces_res = client.get("/api/admin/traces", headers=adm_headers)
    assert traces_res.status_code == 200
    traces_body = traces_res.json()
    assert traces_body["total"] >= 4
    serialized = traces_res.text
    assert question_text not in serialized
    assert "Total Expense Ratio of 0.73%" not in serialized


def test_cookie_login_and_logout_flow() -> None:
    client, _sf, _clock = _make_client()

    login_res = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin-password"},
    )
    assert login_res.status_code == 200
    # TestClient stores Set-Cookie automatically; subsequent request without Bearer header succeeds
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/admin/traces").status_code == 200

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_ingest_rate_limiting_returns_429_and_recovers_after_window() -> None:
    client, _sf, clock = _make_client(rate_limit_requests=2, rate_limit_window_seconds=60)
    headers = _login_headers(client, "reviewer", "reviewer-password")

    q = {"question_text": "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?"}
    assert client.post("/api/queue/ingest", headers=headers, json=q).status_code == 201
    assert client.post("/api/queue/ingest", headers=headers, json=q).status_code == 201

    limited = client.post("/api/queue/ingest", headers=headers, json=q)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1

    # Advance clock past the 60s window -> requests allowed again
    clock.advance(seconds=61)
    assert client.post("/api/queue/ingest", headers=headers, json=q).status_code == 201


def test_timeout_recovery_transitions_stale_processing_to_error() -> None:
    client, sf, clock = _make_client(timeout_seconds=120)
    adm_headers = _login_headers(client, "admin", "admin-password")
    llm = FakeLLM()
    embedder = LocalHashingEmbedder()

    with sf() as session:
        svc = QueueService(session, llm=llm, embedder=embedder, clock=clock)
        q_stale = svc.enqueue_question(
            "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?"
        )
        claimed_stale = svc._question_repo.claim_next_queued(
            worker_id="worker-crash", now=clock.now()
        )
        assert claimed_stale is not None
        assert claimed_stale.id == q_stale.id

    # Advance 150 seconds (> 120s timeout), then claim a fresh item
    clock.advance(seconds=150)
    with sf() as session:
        svc = QueueService(session, llm=llm, embedder=embedder, clock=clock)
        q_fresh = svc.enqueue_question("What is the exit load of HDFC Liquid Fund?")
        claimed_fresh = svc._question_repo.claim_next_queued(
            worker_id="worker-live", now=clock.now()
        )
        assert claimed_fresh is not None
        assert claimed_fresh.id == q_fresh.id

    rec = client.post("/api/admin/queue/recover-timeouts", headers=adm_headers)
    assert rec.status_code == 200
    body = rec.json()
    assert body["recovered_count"] == 1
    assert body["recovered_question_ids"] == [q_stale.id]

    with sf() as session:
        svc = QueueService(session, llm=llm, embedder=embedder, clock=clock)
        stale_row = svc._question_repo.get(q_stale.id)
        fresh_row = svc._question_repo.get(q_fresh.id)
        assert stale_row is not None and stale_row.status == QuestionStatus.ERROR
        assert fresh_row is not None and fresh_row.status == QuestionStatus.PROCESSING


def test_concurrent_workers_never_claim_same_queue_item(tmp_path: Path) -> None:
    db_file = tmp_path / "concurrent_queue.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    sf = get_session_factory(engine)
    clock = FakeClock()
    llm = FakeLLM()
    embedder = LocalHashingEmbedder()

    with sf() as session:
        svc = QueueService(session, llm=llm, embedder=embedder, clock=clock)
        # Pre-index corpus once before parallel workers start
        svc._build_graph()
        expected_ids: set[str] = set()
        for i in range(10):
            q = svc.enqueue_question(
                f"What is the expense ratio of HDFC Mid-Cap Fund Direct Plan? ({i})",
                question_id=f"Q-CONC-{i:02d}",
            )
            expected_ids.add(q.id)

    def _worker(worker_idx: int) -> list[str]:
        claimed_ids: list[str] = []
        worker_id = f"worker-{worker_idx}"
        while True:
            with sf() as session:
                svc = QueueService(session, llm=llm, embedder=embedder, clock=clock)
                item = svc.claim_and_process_next(worker_id=worker_id, record_frequency=False)
                if item is None:
                    break
                claimed_ids.append(item.question.id)
        return claimed_ids

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(6)))

    all_claimed = [qid for batch in results for qid in batch]
    # Zero duplicates and every queued item processed exactly once
    assert len(all_claimed) == len(expected_ids)
    assert set(all_claimed) == expected_ids
