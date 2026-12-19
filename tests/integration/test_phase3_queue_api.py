"""Integration tests for Queue API, claim-level Sources API, PII on edit, and state isolation."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import (
    DraftVersionORM,
    InvestorQuestionORM,
    PIIRefusalEventORM,
    QuestionEventORM,
    ReplyDraftORM,
)


def _make_test_client(*, llm: FakeLLM | None = None) -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    app = create_app(session_factory=sf, clock=FakeClock(), llm=llm or FakeLLM())
    client = TestClient(app)
    login_res = client.post(
        "/api/auth/login",
        json={"username": "reviewer", "password": "reviewer-dev-pass"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client, sf


def _snapshot_queue_tables(session_factory: sessionmaker[Session]) -> dict[str, dict[str, Any]]:
    with session_factory() as session:
        questions = {
            r.id: (r.status, r.sanitized_text, r.route, r.cluster_key)
            for r in session.execute(select(InvestorQuestionORM)).scalars().all()
        }
        drafts = {
            r.id: (
                r.question_id,
                r.status,
                r.version,
                r.draft_text,
                r.compliance_verdict,
                json.loads(r.reviewer_flags_json),
            )
            for r in session.execute(select(ReplyDraftORM)).scalars().all()
        }
        versions = {
            r.id: (r.draft_id, r.version, r.text, r.edited_by)
            for r in session.execute(select(DraftVersionORM)).scalars().all()
        }
        events = {
            r.id: (r.cluster_key, r.occurred_at.isoformat())
            for r in session.execute(select(QuestionEventORM)).scalars().all()
        }
        return {
            "questions": questions,
            "drafts": drafts,
            "versions": versions,
            "events": events,
        }


def test_ingest_edit_approve_reject_isolation_and_claims_api() -> None:
    client, sf = _make_test_client()

    # 1. Ingest 3 items: factual (D1), factual (D2), advice refusal (D3)
    r1 = client.post(
        "/api/queue/ingest",
        json={"question_text": "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?"},
    )
    assert r1.status_code == 201
    d1 = r1.json()
    assert d1["status"] == "DRAFT_READY"

    r2 = client.post(
        "/api/queue/ingest",
        json={"question_text": "What is the exit load of HDFC Liquid Fund?"},
    )
    assert r2.status_code == 201
    d2 = r2.json()
    assert d2["status"] == "DRAFT_READY"

    r3 = client.post(
        "/api/queue/ingest",
        json={"question_text": "Should I invest in HDFC Mid-Cap Fund right now?"},
    )
    assert r3.status_code == 201
    d3 = r3.json()
    assert d3["status"] == "REFUSED_OUT_OF_SCOPE"
    assert d3["draft"]["reviewer_flags"] == ["Flagged: User asked for advice"]

    # 2. Claim-level Sources Panel endpoint for D1
    claims_res = client.get(f"/api/sources/claims/{d1['draft']['id']}")
    assert claims_res.status_code == 200
    claims = claims_res.json()
    assert claims["source_id"] == "hdfc_mid_cap"
    assert claims["citation_url"] == "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct"
    assert len(claims["evidence"]) >= 1
    assert claims["evidence"][0]["url"] == claims["citation_url"]

    # 3. Edit D1 with PII -> 400 REFUSED_PII and ZERO DB mutations to queue/drafts/versions
    before_bad = _snapshot_queue_tables(sf)
    bad_pii = client.patch(
        f"/api/queue/{d1['id']}/draft",
        json={"draft_text": "Please call +91 9876543210 for HDFC Mid-Cap details."},
    )
    assert bad_pii.status_code == 400
    assert bad_pii.json()["status"] == "REFUSED_PII"
    assert "9876543210" not in bad_pii.text
    after_bad = _snapshot_queue_tables(sf)
    assert before_bad == after_bad

    # Verify audit event recorded without raw PII
    with sf() as session:
        refusals = session.execute(select(PIIRefusalEventORM)).scalars().all()
        assert len(refusals) == 1
        assert refusals[0].category == "PHONE"

    # 4. Edit D1 with >3 sentences or ungrounded number -> 422 and ZERO DB mutations
    bad_len = client.patch(
        f"/api/queue/{d1['id']}/draft",
        json={"draft_text": "One. Two. Three. Four."},
    )
    assert bad_len.status_code == 422
    assert _snapshot_queue_tables(sf) == before_bad

    bad_ungrounded = client.patch(
        f"/api/queue/{d1['id']}/draft",
        json={"draft_text": "HDFC Mid-Cap Direct Plan has an expense ratio of 9.99%."},
    )
    assert bad_ungrounded.status_code == 422
    assert _snapshot_queue_tables(sf) == before_bad

    # 5. Valid edit on D1 mutates ONLY D1 + 1 new DraftVersion row
    before_edit = _snapshot_queue_tables(sf)
    ok_edit = client.patch(
        f"/api/queue/{d1['id']}/draft",
        json={
            "draft_text": "HDFC Mid-Cap Fund Direct Plan carries a Total Expense Ratio of 0.73%.",
            "expected_version": 1,
        },
    )
    assert ok_edit.status_code == 200
    d1_edited = ok_edit.json()
    assert d1_edited["status"] == "EDITED"
    assert d1_edited["draft"]["version"] == 2
    assert len(d1_edited["versions"]) == 2

    after_edit = _snapshot_queue_tables(sf)
    assert after_edit["questions"][d2["id"]] == before_edit["questions"][d2["id"]]
    assert after_edit["questions"][d3["id"]] == before_edit["questions"][d3["id"]]
    assert after_edit["drafts"][d2["draft"]["id"]] == before_edit["drafts"][d2["draft"]["id"]]
    assert after_edit["drafts"][d3["draft"]["id"]] == before_edit["drafts"][d3["draft"]["id"]]
    assert len(after_edit["versions"]) == len(before_edit["versions"]) + 1

    # Optimistic concurrency conflict check (P3-09)
    stale_edit = client.patch(
        f"/api/queue/{d1['id']}/draft",
        json={"draft_text": "HDFC Mid-Cap Fund Direct Plan TER is 0.73%.", "expected_version": 1},
    )
    assert stale_edit.status_code == 409

    # 6. Approve D1 -> mutates ONLY D1
    before_app = _snapshot_queue_tables(sf)
    app_d1 = client.post(f"/api/queue/{d1['id']}/approve")
    assert app_d1.status_code == 200
    assert app_d1.json()["status"] == "APPROVED"
    after_app = _snapshot_queue_tables(sf)
    assert after_app["questions"][d2["id"]] == before_app["questions"][d2["id"]]
    assert after_app["questions"][d3["id"]] == before_app["questions"][d3["id"]]

    # Illegal terminal transition (APPROVED -> REJECTED) -> 409
    illegal_rej = client.post(f"/api/queue/{d1['id']}/reject")
    assert illegal_rej.status_code == 409

    # 7. Reject D2 -> mutates ONLY D2
    rej_d2 = client.post(f"/api/queue/{d2['id']}/reject")
    assert rej_d2.status_code == 200
    assert rej_d2.json()["status"] == "REJECTED"
    after_rej = _snapshot_queue_tables(sf)
    assert after_rej["questions"][d3["id"]] == before_app["questions"][d3["id"]]

    # 8. Flagged refusal D3 requires override=true to approve (P3-07 & P3-05)
    no_override = client.post(f"/api/queue/{d3['id']}/approve")
    assert no_override.status_code == 409

    with_override = client.post(f"/api/queue/{d3['id']}/approve", json={"override": True})
    assert with_override.status_code == 200
    assert with_override.json()["status"] == "APPROVED"

    # 9. Queue listing filters work
    flagged_list = client.get("/api/queue?flagged_only=true")
    assert flagged_list.status_code == 200
    assert flagged_list.json()["total"] == 1
    assert flagged_list.json()["items"][0]["id"] == d3["id"]
