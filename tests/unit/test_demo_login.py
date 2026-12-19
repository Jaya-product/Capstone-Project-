"""Unit tests for auto demo login, password-only admin login, and forced dryrun MCP mode."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.dry_run_mcp import DryRunMCP
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM

from groww_ops.api.main import create_app
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.persistence.db import Base


def _make_demo_client(
    *,
    demo_login_enabled: bool,
    mcp_mode: str = "dryrun",
    admin_password: str = "super-secret-admin-pass",
) -> TestClient:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    settings = Settings(
        DEMO_LOGIN_ENABLED=demo_login_enabled,
        MCP_MODE=mcp_mode,  # type: ignore[arg-type]
        LLM_MODE="fake",
        SESSION_SECRET="demo-test-session-secret",
        REVIEWER_USERNAME="reviewer",
        REVIEWER_PASSWORD="reviewer-demo-password",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD=admin_password,
    )
    app = create_app(
        session_factory=sf,
        clock=FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=UTC)),
        llm=FakeLLM(),
        embedder=LocalHashingEmbedder(),
        mcp_client=DryRunMCP(),
        settings=settings,
    )
    return TestClient(app)


def test_demo_login_forces_mcp_mode_dryrun() -> None:
    settings = Settings(DEMO_LOGIN_ENABLED=True, MCP_MODE="live")
    assert settings.MCP_MODE == "dryrun"

    client = _make_demo_client(demo_login_enabled=True, mcp_mode="live")
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["mcp_mode"] == "dryrun"
    assert body["demo_login_enabled"] is True


def test_demo_login_disabled_returns_404() -> None:
    client = _make_demo_client(demo_login_enabled=False)
    resp = client.post("/api/auth/demo")
    assert resp.status_code == 404


def test_demo_login_issues_reviewer_only_and_blocks_admin_endpoints() -> None:
    secret = "never-leak-this-admin-pw"
    client = _make_demo_client(demo_login_enabled=True, admin_password=secret)

    resp = client.post("/api/auth/demo")
    assert resp.status_code == 200
    assert secret not in resp.text

    data = resp.json()
    assert data["user"] == {
        "username": "reviewer",
        "role": "reviewer",
        "demo_mode": True,
    }

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json() == {
        "username": "reviewer",
        "role": "reviewer",
        "demo_mode": True,
    }
    assert secret not in me.text

    # Reviewer demo session must not access admin-only routes
    assert client.get("/api/admin/traces").status_code == 403
    assert client.post("/api/admin/corpus/refresh", json={}).status_code == 403
    assert client.post("/api/weekly/run", json={"week_label": "W12"}).status_code == 403


def test_admin_login_password_only_and_logout() -> None:
    secret = "only-server-knows-this-pw"
    client = _make_demo_client(demo_login_enabled=True, admin_password=secret)

    bad = client.post("/api/auth/admin-login", json={"password": "wrong"})
    assert bad.status_code == 401
    assert secret not in bad.text

    ok = client.post("/api/auth/admin-login", json={"password": secret})
    assert ok.status_code == 200
    assert ok.json()["user"] == {
        "username": "admin",
        "role": "admin",
        "demo_mode": True,
    }
    assert secret not in ok.text

    # Admin can now read traces
    assert client.get("/api/admin/traces").status_code == 200

    # Logout clears cookie; next /me is 401 so frontend can auto-call /api/auth/demo
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401
