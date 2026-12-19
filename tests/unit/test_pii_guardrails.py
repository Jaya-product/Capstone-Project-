"""Phase 1 tests: Zero-PII normalization, detection, logging, persistence, and API middleware."""

from __future__ import annotations

import csv
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from tests.fakes import FakeClock

from groww_ops.api.main import create_app
from groww_ops.domain.errors import PIIDetected
from groww_ops.domain.models import OfficialSource, SourceCategory
from groww_ops.guardrails.normalize import (
    collapse_separators,
    fold_digits,
    normalize_text,
    strip_zero_width,
)
from groww_ops.guardrails.pii import detect_pii, redact_pii
from groww_ops.guardrails.pii_logging import (
    PIIRedactingFilter,
    PIISafeFormatter,
    install_pii_logging,
)
from groww_ops.guardrails.pii_persistence import (
    PIIGuardedMixin,
    register_session_pii_guard,
    scan_payload_for_pii,
)
from groww_ops.observability.audit import record_pii_refusal
from groww_ops.persistence.db import Base
from groww_ops.persistence.orm import OfficialSourceORM, PIIRefusalEventORM
from groww_ops.persistence.repositories.audit_repo import AuditRepository

CANARIES_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "pii_canaries.csv"


def _load_canaries() -> list[dict[str, str]]:
    with CANARIES_PATH.open("r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.mark.parametrize("row", _load_canaries(), ids=lambda r: r["canary_id"])
def test_pii_canaries_detected_and_redacted(row: dict[str, str]) -> None:
    assert row["is_synthetic"] == "true"
    text = row["input_text"]
    verdict = detect_pii(text)
    assert verdict.has_pii is True, f"Missed canary {row['canary_id']}: {row['variant_type']}"

    expected_cat = row["pii_category"]
    if expected_cat == "MULTI":
        assert "PAN" in verdict.categories
        assert "PHONE" in verdict.categories
    else:
        assert expected_cat in verdict.categories

    # PIIVerdict must never serialize raw canary text.
    verdict_dump = verdict.model_dump_json()
    assert "ABCDE1234F" not in verdict_dump
    assert "234567890123" not in verdict_dump
    assert "9876543210" not in verdict_dump

    redacted, red_verdict = redact_pii(text)
    assert red_verdict.has_pii is True
    assert detect_pii(redacted).has_pii is False, f"Residual PII in redacted: {redacted}"


@pytest.mark.parametrize(
    "clean_text",
    [
        "What is the expense ratio of HDFC Mid-Cap Fund Direct Plan?",
        "The AUM is Rs. 100000000000 as of 20261215.",
        "Minimum SIP is ₹100 and NAV is ₹1,09,847.79.",
        "ISIN INF179K01XQ0 and SEBI registration INZ000313032 (MF/044/00/6).",
        "Pincode 560103 Bengaluru and exit load 1.00% within 1 year.",
        "Exit load is 1.50% if redeemed within 365 days.",
    ],
)
def test_financial_figures_do_not_false_positive(clean_text: str) -> None:
    verdict = detect_pii(clean_text)
    assert verdict.has_pii is False, f"Unexpected PII {verdict.categories} in: {clean_text}"


def test_normalization_helpers() -> None:
    assert strip_zero_width("AB\u200bC\ufeffD") == "ABCD"
    assert fold_digits("१२३४ ５６７８") == "1234 5678"
    assert normalize_text("ＡＢＣ\u200b१२३–4") == "ABC123-4"
    assert collapse_separators("A B C D E 1 2 3 4 F") == "ABCDE1234F"
    assert normalize_text("") == ""


def test_pii_logging_filter_and_formatter_strip_canaries() -> None:
    logger = logging.getLogger("test.pii.logger")
    logger.handlers.clear()
    logger.filters.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False

    records: list[str] = []

    class _MemoryHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    handler = _MemoryHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    install_pii_logging(logger)

    assert any(isinstance(f, PIIRedactingFilter) for f in logger.filters)
    assert isinstance(handler.formatter, PIISafeFormatter)

    logger.info("User PAN ABCDE1234F and phone %s", "+91 9876543210")
    logger.info("Nested args: %s", {"otp": "OTP 482910", "list": ["Aadhaar 2345 6789 0123"]})

    joined = "\n".join(records)
    for secret in ("ABCDE1234F", "9876543210", "482910", "2345 6789 0123"):
        assert secret not in joined
    assert "[REDACTED_PAN]" in joined
    assert "[REDACTED_PHONE]" in joined


def test_pii_persistence_payload_and_sqlalchemy_hook(tmp_path: Path) -> None:
    class _NestedModel(BaseModel):
        items: list[dict[str, str]]

    # 1. Payload scanner catches nested PII
    with pytest.raises(PIIDetected) as exc_info:
        scan_payload_for_pii(
            _NestedModel(items=[{"note": "Account no 123456789012"}]),
            loop="checkpointer",
        )
    assert "ACCOUNT" in exc_info.value.categories
    assert "123456789012" not in str(exc_info.value)

    mixin = PIIGuardedMixin()
    mixin.assert_no_pii({"clean": "HDFC Mid Cap expense ratio 0.73%"})

    # 2. SQLAlchemy before_flush guard aborts DB writes containing PII
    db_path = tmp_path / "pii_guard.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    register_session_pii_guard()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SessionLocal() as session:
        session.add(
            OfficialSourceORM(
                id="bad_src",
                url="https://groww.in/test",
                title="Call +91 9876543210",
                category="GROWW",
                topics_json="[]",
                required=False,
            )
        )
        with pytest.raises(PIIDetected):
            session.flush()
        session.rollback()

    # Verify zero canary strings in SQLite file
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT title FROM official_sources").fetchall()
    conn.close()
    assert rows == []


def test_api_pii_middleware_and_safe_422_handler(tmp_path: Path) -> None:
    db_path = tmp_path / "api_pii.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    clock = FakeClock(datetime(2026, 12, 16, 10, 0, tzinfo=UTC))

    app: FastAPI = create_app(session_factory=SessionLocal, clock=clock)

    class _Payload(BaseModel):
        question_text: str
        count: int

    @app.post("/_test/pii_validation")
    def _dummy_ingest(payload: _Payload) -> dict[str, str]:
        return {"received": payload.question_text}

    client = TestClient(app)

    # 1. PII in JSON body refused at middleware with content-free audit event
    resp = client.post(
        "/_test/pii_validation",
        json={"question_text": "My PAN is ABCDE1234F check KYC", "count": 1},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["status"] == "REFUSED_PII"
    assert "PAN" in body["categories"]
    assert "ABCDE1234F" not in resp.text

    # 2. PII in query string refused at middleware
    resp_q = client.get("/health?phone=9876543210")
    assert resp_q.status_code == 400
    assert "9876543210" not in resp_q.text

    # 3. Invalid field type (422) does NOT echo input value (P1-05)
    resp_422 = client.post(
        "/_test/pii_validation",
        json={"question_text": "Clean question text", "count": "not-an-int"},
    )
    assert resp_422.status_code == 422
    assert "not-an-int" not in resp_422.text
    assert "Clean question text" not in resp_422.text

    # 4. Audit table has only content-free rows (zero canary strings)
    with SessionLocal() as session:
        events = AuditRepository(session).list_pii_refusals()
        assert len(events) == 2
        assert {e.category for e in events} == {"PAN", "PHONE"}
        db_text = " ".join(
            f"{r.id} {r.loop} {r.category}"
            for r in session.execute(select(PIIRefusalEventORM)).scalars().all()
        )
        assert "ABCDE1234F" not in db_text
        assert "9876543210" not in db_text

    # 5. Direct audit helper test
    with SessionLocal() as session:
        ev = record_pii_refusal(
            AuditRepository(session), loop="weekly", categories=["OTP", "PHONE"], clock=clock
        )
        assert ev.category == "OTP,PHONE"
        assert ev.loop == "weekly"

    # Clean domain model check
    src = OfficialSource(
        id="hdfc_mid_cap",
        url="https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct",
        title="HDFC Mid-Cap Fund",
        category=SourceCategory.AMC,
    )
    assert src.id == "hdfc_mid_cap"
