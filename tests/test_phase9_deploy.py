"""Phase 9 deployment config, idempotent bootstrap, and smoke-test verification."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from scripts.bootstrap_deploy import bootstrap_deploy
from scripts.smoke_deploy import run_smoke_checks

from groww_ops.api.main import create_app
from groww_ops.config import Settings
from groww_ops.persistence.db import (
    Base,
    create_db_engine,
    get_session_factory,
    normalize_database_url,
)
from groww_ops.persistence.repositories.question_repo import QuestionRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository


def test_normalize_database_url_variants() -> None:
    assert (
        normalize_database_url("postgres://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )
    assert normalize_database_url("sqlite:///./test.db") == "sqlite:///./test.db"


def test_cors_origins_list_parses_comma_separated_values() -> None:
    settings = Settings(
        CORS_ALLOWED_ORIGINS="https://groww-ops-web.onrender.com/, http://localhost:3000 , "
    )
    assert settings.cors_origins_list() == [
        "https://groww-ops-web.onrender.com",
        "http://localhost:3000",
    ]


def test_bootstrap_deploy_is_idempotent_and_passes_smoke_checks(tmp_path: Path) -> None:
    db_path = tmp_path / "phase9_test.db"
    settings = Settings(
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        LLM_MODE="fake",
        MCP_MODE="dryrun",
        SEED_DEMO_DATA=True,
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD="test-admin-password",
    )
    engine = create_db_engine(settings.DATABASE_URL)
    Base.metadata.create_all(bind=engine)

    first = bootstrap_deploy(settings=settings)
    assert first["sources_indexed"] > 0
    assert first["chunks_indexed"] > 0
    assert first["seeded_questions"] == 3
    assert first["seeded_weeks"] == 2

    # Second run must be a safe no-op with zero duplicate seed rows.
    second = bootstrap_deploy(settings=settings)
    assert second["sources_indexed"] == first["sources_indexed"]
    assert second["seeded_questions"] == 0
    assert second["seeded_weeks"] == 0

    session_factory = get_session_factory(engine)
    with session_factory() as session:
        assert len(SourceRepository(session).list_all()) == first["sources_indexed"]
        assert len(QuestionRepository(session).list_all()) == 3
        assert len(WeeklyRepository(session).list_runs()) == 2

    app = create_app(session_factory=session_factory, settings=settings)
    with TestClient(app) as client:
        checks = run_smoke_checks(
            api_url="http://testserver",
            username="admin",
            password="test-admin-password",
            client=client,
        )
    assert all(ok for _, ok, _ in checks), f"Smoke checks failed: {checks}"
