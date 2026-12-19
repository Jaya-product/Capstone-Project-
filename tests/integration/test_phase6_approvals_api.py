"""Integration tests for Phase 6 Approvals API, DB state isolation, and DryRunMCP."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.dry_run_mcp import DryRunMCP
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import ApprovalActionORM, WeeklyPulseORM


def _make_client() -> tuple[TestClient, sessionmaker[Session], DryRunMCP]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    mcp = DryRunMCP()
    settings = Settings(
        MCP_MODE="dry_run",
        LLM_MODE="fake",
        GOOGLE_DOC_ID="test-doc-id-001",
    )
    app = create_app(
        session_factory=sf,
        clock=FakeClock(),
        llm=FakeLLM(),
        embedder=LocalHashingEmbedder(),
        mcp_client=mcp,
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
    return client, sf, mcp


def _snapshot_approvals(session_factory: sessionmaker[Session]) -> dict[str, tuple[Any, ...]]:
    with session_factory() as session:
        rows = session.execute(select(ApprovalActionORM)).scalars().all()
        return {
            r.id: (
                r.run_id,
                r.action_type,
                r.entity_id,
                r.payload_hash,
                r.idempotency_key,
                r.status,
                r.error,
                r.decided_by,
            )
            for r in rows
        }


def test_approvals_api_single_action_isolation_tampering_retry_and_reject() -> None:
    client, sf, mcp = _make_client()

    # Trigger W12 weekly run -> stages 5 PENDING approval actions, 0 MCP calls
    trig = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert trig.status_code == 202
    run_id = trig.json()["run_id"]
    assert len(mcp.calls) == 0

    list_res = client.get("/api/approvals")
    assert list_res.status_code == 200
    body = list_res.json()
    assert body["mcp_mode"] == "dryrun"
    assert body["google_doc_id_configured"] is True
    assert body["latest_run_id"] == run_id
    assert body["latest_run_status"] == "AWAITING_APPROVAL"
    assert body["total"] == 5
    assert body["pending_count"] == 5

    by_type = {a["action_type"]: a for a in body["actions"]}
    a_doc_pulse = by_type["DOC_APPEND_PULSE"]["id"]
    a_doc_exp = by_type["DOC_APPEND_EXPLAINER"]["id"]
    a_gmail_pulse = by_type["GMAIL_DRAFT_PULSE"]["id"]
    a_gmail_exp = by_type["GMAIL_DRAFT_EXPLAINER"]["id"]
    a_activate = by_type["EXPLAINER_ACTIVATE"]["id"]

    # 1. Approve DOC_APPEND_PULSE -> mutates ONLY A1, leaves A2-A5 identical & PENDING
    snap_before_a1 = _snapshot_approvals(sf)
    app_res = client.post(f"/api/approvals/{a_doc_pulse}/approve")
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "EXECUTED"
    assert len(mcp.calls) == 1
    assert mcp.calls[0]["tool"] == "append_google_doc"
    assert mcp.calls[0]["doc_id"] == "test-doc-id-001"

    snap_after_a1 = _snapshot_approvals(sf)
    for aid in (a_doc_exp, a_gmail_pulse, a_gmail_exp, a_activate):
        assert snap_after_a1[aid] == snap_before_a1[aid]
        assert snap_after_a1[aid][5] == "PENDING"

    # 2. Duplicate approve click on EXECUTED action -> 409 and still 1 MCP call
    dup_res = client.post(f"/api/approvals/{a_doc_pulse}/approve")
    assert dup_res.status_code == 409
    assert len(mcp.calls) == 1

    # 3. Reject GMAIL_DRAFT_EXPLAINER -> mutates ONLY A4, 0 new MCP calls
    snap_before_rej = _snapshot_approvals(sf)
    rej_res = client.post(f"/api/approvals/{a_gmail_exp}/reject")
    assert rej_res.status_code == 200
    assert rej_res.json()["status"] == "REJECTED"
    assert len(mcp.calls) == 1
    snap_after_rej = _snapshot_approvals(sf)
    assert snap_after_rej[a_doc_exp] == snap_before_rej[a_doc_exp]
    assert snap_after_rej[a_gmail_pulse] == snap_before_rej[a_gmail_pulse]
    assert snap_after_rej[a_activate] == snap_before_rej[a_activate]

    # 4. Approve EXPLAINER_ACTIVATE -> activates explainer in Tier 1, 0 MCP calls
    act_res = client.post(f"/api/approvals/{a_activate}/approve")
    assert act_res.status_code == 200
    assert act_res.json()["status"] == "EXECUTED"
    assert len(mcp.calls) == 1
    exp_list = client.get("/api/explainers", params={"status": "ACTIVE"}).json()
    assert exp_list["active_count"] == 1

    # 5. Tamper with pulse markdown in DB -> approve GMAIL_DRAFT_PULSE returns 409, 0 MCP calls
    with sf() as session:
        pulse_row = session.execute(
            select(WeeklyPulseORM).where(WeeklyPulseORM.run_id == run_id)
        ).scalar_one()
        original_md = pulse_row.markdown
        pulse_row.markdown = original_md + " [tampered]"
        session.commit()

    tampered_res = client.post(f"/api/approvals/{a_gmail_pulse}/approve")
    assert tampered_res.status_code == 409
    assert len(mcp.calls) == 1

    with sf() as session:
        pulse_row = session.execute(
            select(WeeklyPulseORM).where(WeeklyPulseORM.run_id == run_id)
        ).scalar_one()
        pulse_row.markdown = original_md
        session.commit()

    # 6. Simulate MCP failure on GMAIL_DRAFT_PULSE -> 502 + FAILED -> retry succeeds 200
    mcp.should_fail = True
    fail_res = client.post(f"/api/approvals/{a_gmail_pulse}/approve")
    assert fail_res.status_code == 502
    assert len(mcp.calls) == 1

    failed_list = client.get("/api/approvals", params={"status": "FAILED"}).json()
    assert failed_list["total"] == 1
    assert failed_list["actions"][0]["id"] == a_gmail_pulse

    mcp.should_fail = False
    retry_res = client.post(f"/api/approvals/{a_gmail_pulse}/approve")
    assert retry_res.status_code == 200
    assert retry_res.json()["status"] == "EXECUTED"
    assert len(mcp.calls) == 2
    assert mcp.calls[1]["tool"] == "create_gmail_draft"

    # 7. Re-running W12 supersedes the remaining PENDING action (DOC_APPEND_EXPLAINER)
    trig2 = client.post("/api/weekly/run", json={"week_label": "W12"})
    assert trig2.status_code == 202
    run2_id = trig2.json()["run_id"]
    superseded = client.get("/api/approvals", params={"status": "SUPERSEDED"}).json()
    assert superseded["total"] == 1
    assert superseded["actions"][0]["id"] == a_doc_exp

    run2_list = client.get("/api/approvals", params={"run_id": run2_id}).json()
    assert run2_list["total"] == 5
    assert run2_list["pending_count"] == 5

    # 8. Missing action id -> 404
    assert client.post("/api/approvals/AA-doesnotexist/approve").status_code == 404
    assert client.post("/api/approvals/AA-doesnotexist/reject").status_code == 404
