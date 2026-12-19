"""Boot, config, and port-fake smoke tests for Phase 0."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from tests.fakes import DryRunMCP, FakeClock, FakeEmbedder, FakeLLM

from groww_ops import config
from groww_ops.api.main import app


def test_health_endpoint_returns_200() -> None:
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["llm_mode"] in {"fake", "real"}
    assert body["mcp_mode"] in {"dryrun", "live"}


def test_config_constants_match_spec() -> None:
    assert config.REPLY_MAX_SENTENCES == 3
    assert config.PULSE_MAX_WORDS == 250
    assert config.EXPLAINER_MAX_BULLETS == 6
    assert config.MAX_THEMES == 5
    assert config.FREQ_THRESHOLD == 5
    assert config.FREQ_WINDOW_DAYS == 7
    assert config.MIN_REVIEW_CHARS > 0
    assert config.TREND_DELTA_THRESHOLD > 0


def test_fakes_implement_ports() -> None:
    llm = FakeLLM(text_responses={"exit load": "Exit load is 1%."})
    assert "1%" in llm.generate("What is the exit load?")

    embedder = FakeEmbedder(dim=16)
    vecs = embedder.embed_texts(["hdfc mid cap", "kyc status"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 16

    clock = FakeClock()
    t0 = clock.now()
    t1 = clock.advance(days=7)
    assert (t1 - t0).days == 7

    mcp = DryRunMCP()
    res1 = mcp.append_google_doc(
        doc_id="doc-1", title="Pulse", content="Body", idempotency_key="k1"
    )
    res2 = mcp.append_google_doc(
        doc_id="doc-1", title="Pulse", content="Body", idempotency_key="k1"
    )
    assert res1 == res2
    assert len(mcp.calls) == 1


def test_alembic_upgrade_head_on_temp_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "test_alembic.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    alembic_cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")
    assert db_file.exists()
