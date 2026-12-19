"""Unit tests for Phase 6 Approval Gate, payload_hash tampering, idempotency, and supersession."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from tests.fakes.dry_run_mcp import DryRunMCP
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.approvals.mcp_client import GoogleWorkspaceMCP, build_mcp_client
from groww_ops.approvals.service import ApprovalService, MCPExecutionError
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.domain.errors import (
    IllegalStateTransitionError,
    LiveMCPNotConfiguredError,
    PayloadTamperedError,
)
from groww_ops.domain.models import ActionType, CorpusChunk, OfficialSource, SourceCategory
from groww_ops.domain.states import ApprovalActionStatus, ExplainerStatus, WeeklyRunStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import ApprovalActionORM, WeeklyPulseORM
from groww_ops.persistence.repositories.approval_repo import ApprovalRepository
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.pipelines.weekly_graph import WeeklyGraph
from groww_ops.services.weekly_service import WeeklyService


def _setup_session(
    *, doc_id: str = "sandbox-doc-123"
) -> tuple[sessionmaker[Session], AllowlistRegistry, LocalHashingEmbedder, FakeClock, Settings]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    clock = FakeClock()
    allowlist = AllowlistRegistry.from_manifest()
    embedder = LocalHashingEmbedder()
    settings = Settings(
        MCP_MODE="dry_run",
        LLM_MODE="fake",
        GOOGLE_DOC_ID=doc_id,
    )
    with sf() as session:
        index_corpus(
            source_repo=SourceRepository(session),
            corpus_repo=CorpusRepository(session),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
    return sf, allowlist, embedder, clock, settings


def test_settings_normalizes_dry_run_and_blocks_unconfigured_live_mcp() -> None:
    s_dry = Settings(MCP_MODE="dry_run", LLM_MODE="fake")
    assert s_dry.MCP_MODE == "dryrun"
    client = build_mcp_client(s_dry)
    assert client.append_google_doc(
        doc_id="d1", title="T", content="C", idempotency_key="k1"
    )["status"] == "dryrun_ok"

    s_live_incomplete = Settings(
        MCP_MODE="live",
        LLM_MODE="fake",
        GOOGLE_DOC_ID="",
        GOOGLE_CLIENT_ID="",
        GOOGLE_CLIENT_SECRET="",
        GOOGLE_REFRESH_TOKEN="",
    )
    with pytest.raises(LiveMCPNotConfiguredError):
        build_mcp_client(s_live_incomplete)

    s_url = Settings(
        MCP_MODE="live",
        LLM_MODE="fake",
        GOOGLE_DOC_ID="https://docs.google.com/document/d/1AbCdEf_TestDoc99/edit?usp=sharing",
        GOOGLE_CLIENT_ID="cid",
        GOOGLE_CLIENT_SECRET="csec",
        GOOGLE_REFRESH_TOKEN="rtok",
    )
    assert s_url.GOOGLE_DOC_ID == "1AbCdEf_TestDoc99"
    live_client = build_mcp_client(s_url)
    assert isinstance(live_client, GoogleWorkspaceMCP)
    live_client.close()


def test_weekly_graph_stages_2_actions_on_no_coverage_partial(tmp_path: Path) -> None:
    embedder = LocalHashingEmbedder()
    kyc_1 = OfficialSource(
        id="amfi_kyc",
        url="https://www.amfiindia.com/kyc",
        title="AMFI KYC",
        category=SourceCategory.AMFI,
        topics=["KYC"],
    )
    allowlist = AllowlistRegistry(
        [kyc_1],
        allowed_domains={"www.amfiindia.com"},
        topics_by_id={"amfi_kyc": ["KYC"]},
    )
    chunks = [
        CorpusChunk(
            id="c_kyc_1",
            source_id="amfi_kyc",
            section_heading="KYC",
            text="AMFI KYC requires PAN and Aadhaar verification.",
            content_hash="h1",
            embedding=embedder.embed_query("KYC verification"),
        )
    ]
    csv_mini = tmp_path / "mini.csv"
    csv_mini.write_text(
        "review_id,rating,review_text,created_at\n"
        "rev-1,1,My UPI payment for SIP failed twice today and amount got stuck.,"
        "2026-12-10 10:00:00\n"
        "rev-2,2,Withdrawal from Groww balance is taking too long to reach bank.,"
        "2026-12-10 11:00:00\n"
        "rev-3,1,KYC verification status is still pending after PAN upload.,2026-12-10 12:00:00\n",
        encoding="utf-8",
    )
    graph = WeeklyGraph(
        embedder=embedder,
        llm=FakeLLM(),
        allowlist=allowlist,
        sources=[kyc_1],
        chunks=chunks,
        clock=FakeClock(),
        csv_path=csv_mini,
    )
    out = graph.run("W12")
    assert out.run.status == WeeklyRunStatus.NO_COVERAGE_PARTIAL
    assert [a.action_type for a in out.approval_actions] == [
        ActionType.DOC_APPEND_PULSE,
        ActionType.GMAIL_DRAFT_PULSE,
    ]
    assert all(a.status == ApprovalActionStatus.PENDING for a in out.approval_actions)


def test_approval_isolation_tampering_duplicate_retry_and_supersession() -> None:
    sf, allowlist, embedder, clock, settings = _setup_session()
    mcp = DryRunMCP()

    with sf() as session:
        w_svc = WeeklyService(
            session,
            llm=FakeLLM(),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
            settings=settings,
        )
        bundle = w_svc.run_week_sync("W12", seed=42)
        assert bundle.run.status == WeeklyRunStatus.AWAITING_APPROVAL
        actions = ApprovalRepository(session).list_by_run(bundle.run.id)
        assert len(actions) == 5
        assert len(mcp.calls) == 0

        by_type = {a.action_type: a for a in actions}
        a_doc_pulse = by_type[ActionType.DOC_APPEND_PULSE]
        a_gmail_pulse = by_type[ActionType.GMAIL_DRAFT_PULSE]
        a_activate = by_type[ActionType.EXPLAINER_ACTIVATE]

        a_svc = ApprovalService(
            session, mcp_client=mcp, allowlist=allowlist, clock=clock, settings=settings
        )

        # 1. Approve A1 -> only A1 executed, A2-A5 remain PENDING, 1 MCP call
        done_a1 = a_svc.approve(a_doc_pulse.id, decided_by="reviewer-1")
        assert done_a1.status == ApprovalActionStatus.EXECUTED
        assert done_a1.decided_by == "reviewer-1"
        assert done_a1.executed_at is not None
        assert len(mcp.calls) == 1
        assert mcp.calls[0]["tool"] == "append_google_doc"
        assert mcp.calls[0]["doc_id"] == "sandbox-doc-123"
        assert mcp.calls[0]["idempotency_key"] == a_doc_pulse.idempotency_key

        remaining = ApprovalRepository(session).list_by_run(bundle.run.id)
        for act in remaining:
            if act.id == a_doc_pulse.id:
                assert act.status == ApprovalActionStatus.EXECUTED
            else:
                assert act.status == ApprovalActionStatus.PENDING

        # 2. Duplicate approve on A1 -> rejected by state machine, still 1 MCP call
        with pytest.raises(IllegalStateTransitionError):
            a_svc.approve(a_doc_pulse.id)
        assert len(mcp.calls) == 1

        # 3. Approve EXPLAINER_ACTIVATE -> promotes explainer to ACTIVE with 0 extra MCP calls
        done_act = a_svc.approve(a_activate.id, decided_by="reviewer-1")
        assert done_act.status == ApprovalActionStatus.EXECUTED
        assert len(mcp.calls) == 1
        promoted = ExplainerRepository(session).get(a_activate.entity_id)
        assert promoted is not None
        assert promoted.status == ExplainerStatus.ACTIVE

        # 4. Payload tampering invalidates approval (mutating preview or underlying pulse)
        row_preview = session.get(ApprovalActionORM, a_gmail_pulse.id)
        assert row_preview is not None
        orig_preview = row_preview.payload_preview
        row_preview.payload_preview = orig_preview + "\nTAMPERED"
        session.commit()

        with pytest.raises(PayloadTamperedError):
            a_svc.approve(a_gmail_pulse.id)
        unchanged = ApprovalRepository(session).get(a_gmail_pulse.id)
        assert unchanged is not None
        assert unchanged.status == ApprovalActionStatus.PENDING
        assert len(mcp.calls) == 1

        # Restore preview, now tamper with WeeklyPulse markdown -> still caught!
        row_preview.payload_preview = orig_preview
        pulse_row = session.get(WeeklyPulseORM, bundle.pulse.id)
        assert pulse_row is not None
        orig_md = pulse_row.markdown
        pulse_row.markdown = orig_md + " tampered"
        session.commit()

        with pytest.raises(PayloadTamperedError):
            a_svc.approve(a_gmail_pulse.id)
        assert len(mcp.calls) == 1

        # Restore pulse markdown for retry test
        pulse_row.markdown = orig_md
        session.commit()

        # 5. Failed MCP call transitions EXECUTING -> FAILED and retries cleanly with same key
        mcp.should_fail = True
        with pytest.raises(MCPExecutionError):
            a_svc.approve(a_gmail_pulse.id)
        failed = ApprovalRepository(session).get(a_gmail_pulse.id)
        assert failed is not None
        assert failed.status == ApprovalActionStatus.FAILED
        assert failed.error is not None
        assert len(mcp.calls) == 1

        mcp.should_fail = False
        retried = a_svc.approve(a_gmail_pulse.id)
        assert retried.status == ApprovalActionStatus.EXECUTED
        assert retried.idempotency_key == a_gmail_pulse.idempotency_key
        assert len(mcp.calls) == 2
        assert mcp.calls[1]["tool"] == "create_gmail_draft"
        assert mcp.calls[1]["idempotency_key"] == a_gmail_pulse.idempotency_key

        # 6. Re-running W12 supersedes remaining PENDING actions from run 1, keeps EXECUTED
        clock.advance(hours=1)
        bundle2 = w_svc.run_week_sync("W12", seed=42)
        assert bundle2.run.id != bundle.run.id

        run1_after = {
            a.action_type: a for a in ApprovalRepository(session).list_by_run(bundle.run.id)
        }
        assert run1_after[ActionType.DOC_APPEND_PULSE].status == ApprovalActionStatus.EXECUTED
        assert run1_after[ActionType.GMAIL_DRAFT_PULSE].status == ApprovalActionStatus.EXECUTED
        assert run1_after[ActionType.EXPLAINER_ACTIVATE].status == ApprovalActionStatus.EXECUTED
        assert (
            run1_after[ActionType.DOC_APPEND_EXPLAINER].status == ApprovalActionStatus.SUPERSEDED
        )
        assert (
            run1_after[ActionType.GMAIL_DRAFT_EXPLAINER].status == ApprovalActionStatus.SUPERSEDED
        )

        run2_actions = ApprovalRepository(session).list_by_run(bundle2.run.id)
        assert len(run2_actions) == 5
        assert all(a.status == ApprovalActionStatus.PENDING for a in run2_actions)


def test_google_workspace_mcp_draft_only_and_single_doc_isolation() -> None:
    recorded_requests: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append((request.method, str(request.url), request.content))
        if str(request.url) == "https://oauth2.googleapis.com/token":
            return httpx.Response(200, json={"access_token": "tok-123", "expires_in": 3600})
        if "/v1/documents/single-doc-1:batchUpdate" in str(request.url):
            return httpx.Response(200, json={"documentId": "single-doc-1", "replies": [{}]})
        if str(request.url) == "https://gmail.googleapis.com/gmail/v1/users/me/drafts":
            return httpx.Response(200, json={"id": "r-draft-42"})
        return httpx.Response(404, json={"error": "unexpected"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GoogleWorkspaceMCP(
        doc_id="single-doc-1",
        client_id="cid",
        client_secret="csec",
        refresh_token="rtok",
        http_client=http,
    )

    # Rejects any doc_id other than the single configured GOOGLE_DOC_ID
    with pytest.raises(LiveMCPNotConfiguredError):
        adapter.append_google_doc(
            doc_id="other-doc-999",
            title="Should Fail",
            content="Nope",
            idempotency_key="k-wrong-doc",
        )

    # Appends to the single configured doc and deduplicates by idempotency_key
    doc_res_1 = adapter.append_google_doc(
        doc_id="single-doc-1",
        title="Weekly Pulse W12",
        content="Pulse body",
        idempotency_key="k-doc-1",
    )
    doc_res_2 = adapter.append_google_doc(
        doc_id="single-doc-1",
        title="Weekly Pulse W12",
        content="Pulse body",
        idempotency_key="k-doc-1",
    )
    assert doc_res_1 == doc_res_2
    assert doc_res_1["status"] == "live_ok"

    # Creates a Gmail draft ONLY (never calls any /send endpoint)
    gmail_res = adapter.create_gmail_draft(
        subject="Pulse Subject",
        body="Draft body text",
        idempotency_key="k-gmail-1",
    )
    assert gmail_res["status"] == "live_draft_created"
    assert gmail_res["draft_id"] == "r-draft-42"

    urls = [u for _, u, _ in recorded_requests]
    assert len(recorded_requests) == 3  # 1 token refresh (cached), 1 Docs batchUpdate, 1 draft
    assert not any("/send" in u for u in urls)

    doc_payload = json.loads(recorded_requests[1][2].decode("utf-8"))
    assert "endOfSegmentLocation" in doc_payload["requests"][0]["insertText"]
    assert "Pulse body" in doc_payload["requests"][0]["insertText"]["text"]

    draft_payload = json.loads(recorded_requests[2][2].decode("utf-8"))
    raw_mime = base64.urlsafe_b64decode(draft_payload["message"]["raw"]).decode("utf-8")
    assert "Subject: Pulse Subject" in raw_mime
    assert "Draft body text" in raw_mime

