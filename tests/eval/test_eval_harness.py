"""Unit and integration tests for Phase 8 Evaluation Harness (`evals/`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.checks import (
    _contains_canary_or_pii,
    assert_dryrun_mcp_mode,
    enforce_dryrun_settings,
)
from evals.run_all import main as eval_main
from evals.state_diff import diff_state, snapshot_db
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from tests.fakes.dry_run_mcp import DryRunMCP

from groww_ops.config import Settings
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import PIIRefusalEventORM


def test_startup_mcp_mode_guard_overrides_and_refuses_live_mcp() -> None:
    """Verify P8-01: live MCP_MODE is overridden and rejected by the startup guard."""
    live_settings = Settings(MCP_MODE="live", LLM_MODE="fake")
    with pytest.raises(RuntimeError, match="MCP_MODE='live'"):
        assert_dryrun_mcp_mode(live_settings, DryRunMCP())

    dry_settings, overridden = enforce_dryrun_settings(live_settings)
    assert overridden is True
    assert dry_settings.MCP_MODE == "dryrun"
    assert_dryrun_mcp_mode(dry_settings, DryRunMCP())

    with pytest.raises(RuntimeError, match="non-DryRunMCP"):
        assert_dryrun_mcp_mode(dry_settings, object())


def test_snapshot_db_and_diff_state_detect_exact_changes() -> None:
    """Verify snapshot_db + diff_state report exact added, modified, and removed rows."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    snap_initial = snapshot_db(sf)
    assert diff_state(snap_initial, snapshot_db(sf)).is_empty

    with sf() as session:
        session.add(
            PIIRefusalEventORM(
                id="PRE-1",
                loop="response",
                category="PAN",
                occurred_at=datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
            )
        )
        session.commit()

    snap_after_add = snapshot_db(sf)
    add_diff = diff_state(snap_initial, snap_after_add)
    assert not add_diff.is_empty
    assert add_diff.changed_tables == ["pii_refusal_events"]
    assert add_diff.changed_row_ids("pii_refusal_events") == {"PRE-1"}

    with sf() as session:
        row = session.get(PIIRefusalEventORM, "PRE-1")
        assert row is not None
        row.category = "AADHAAR"
        session.commit()

    snap_after_mod = snapshot_db(sf)
    mod_diff = diff_state(snap_after_add, snap_after_mod)
    assert mod_diff.modified["pii_refusal_events"]["PRE-1"]["category"] == ("PAN", "AADHAAR")

    with sf() as session:
        row = session.get(PIIRefusalEventORM, "PRE-1")
        assert row is not None
        session.delete(row)
        session.commit()

    rem_diff = diff_state(snap_after_mod, snapshot_db(sf))
    assert "PRE-1" in rem_diff.removed["pii_refusal_events"]


def test_canary_residue_scanner_catches_obfuscated_and_secondary_tokens() -> None:
    """Verify P8-02: residue scanner catches spaced, zero-width, and Devanagari PII."""
    assert _contains_canary_or_pii("Clean factual mutual fund response.") == []
    assert _contains_canary_or_pii("PAN is A B C D E 1 2 3 4 F")
    assert _contains_canary_or_pii("ABCDE\u200b1234\u200bF")
    assert _contains_canary_or_pii("आधार १२३४ ५६७८ ९०१२")
    assert _contains_canary_or_pii("Aadhaar ending XXXX XXXX 1098")
    assert _contains_canary_or_pii("Entered PIN 4921 for mandate")


def test_evals_run_all_passes_end_to_end_and_writes_clean_reports(tmp_path: Path) -> None:
    """Run `evals.run_all` end-to-end and verify Checks 1-3 + JSON/MD artifacts."""
    out_dir = tmp_path / "eval_reports"
    exit_code = eval_main(
        [
            "--llm-mode",
            "fake",
            "--output-dir",
            str(out_dir),
            "--skip-coverage",
        ]
    )
    assert exit_code == 0

    json_path = out_dir / "eval_report.json"
    md_path = out_dir / "eval_report.md"
    assert json_path.exists()
    assert md_path.exists()

    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["overall_status"] == "PASS"
    assert report["mcp_mode"] == "dryrun"
    assert report["checks"] == {
        "check_1": "PASS",
        "check_2": "PASS",
        "check_3": "PASS",
    }

    metrics = report["metrics"]
    assert metrics["retrieval_top3_rate"] >= 0.80
    assert metrics["seed_questions_total"] == 120
    assert metrics["seed_questions_passed"] == 120
    assert metrics["claims_total_count"] >= 15
    assert metrics["claims_verified_count"] == metrics["claims_total_count"]
    assert metrics["out_of_bounds_refused_count"] == metrics["out_of_bounds_total_count"]
    assert metrics["pii_canaries_refused_count"] == metrics["pii_canaries_total_count"]
    assert metrics["pii_leak_hits"] == 0
    assert metrics["source_purity_violations"] == 0

    md_text = md_path.read_text(encoding="utf-8")
    assert "Evaluation Scorecard" in md_text
    assert "15-Claim Cross-Loop Provenance Traces" in md_text
    # Reports themselves must never contain synthetic canary secrets
    assert "ABCDE1234F" not in md_text
    assert "234567890123" not in md_text
    assert "ABCDE1234F" not in json_path.read_text(encoding="utf-8")
