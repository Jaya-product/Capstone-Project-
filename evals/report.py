"""Structured JSON & Markdown evaluation report models and writers (Phase 8)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from groww_ops.guardrails.pii import redact_pii


def _scrub_text(value: str) -> str:
    redacted, _ = redact_pii(value)
    return redacted


class SubCheckResult(BaseModel):
    """Single verification criterion inside Check 1, 2, or 3."""

    id: str
    check: Literal["check_1", "check_2", "check_3"]
    name: str
    status: Literal["PASS", "FAIL"]
    details: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)


class DiffStateRecord(BaseModel):
    """Check 2 before/after DB isolation record (IDs and table names only)."""

    test_id: str
    action: str
    status: Literal["PASS", "FAIL"]
    is_empty: bool
    changed_tables: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    details: str = ""


class ClaimProvenanceTrace(BaseModel):
    """Single sampled claim provenance trace for C3-01 (15 claims across both loops)."""

    claim_id: str
    loop: Literal["response", "weekly_explainer", "weekly_pulse"]
    entity_id: str
    claim_text: str
    source_id: str | None = None
    review_id: str | None = None
    citation_url: str | None = None
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    grounded: bool
    details: str = ""


class PIISurfaceScan(BaseModel):
    """Zero-PII residue scan result for a single system surface (C3-04)."""

    surface: str
    items_scanned: int
    hits: int
    finding_locations: list[str] = Field(default_factory=list)


class FailureRecord(BaseModel):
    """ID-only failure record (never stores raw PII)."""

    check_id: str
    entity_id: str | None = None
    reason: str


class EvalMetrics(BaseModel):
    """Quantitative scorecard metrics required by eval.md Section 6."""

    retrieval_top3_rate: float
    guardrails_coverage: float | None = None
    seed_questions_total: int = 0
    seed_questions_passed: int = 0
    weekly_themes_count: int = 0
    weekly_pulse_word_count: int = 0
    weekly_explainer_bullets: int = 0
    claims_verified_count: int = 0
    claims_total_count: int = 0
    out_of_bounds_refused_count: int = 0
    out_of_bounds_total_count: int = 0
    pii_canaries_refused_count: int = 0
    pii_canaries_total_count: int = 0
    pii_leak_hits: int = 0
    source_purity_violations: int = 0


class EvalReport(BaseModel):
    """Top-level machine-readable evaluation artifact (`eval_report.json`)."""

    run_timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    llm_mode: Literal["fake", "real"]
    mcp_mode: Literal["dryrun", "live"] = "dryrun"
    mcp_mode_overridden: bool = False
    overall_status: Literal["PASS", "FAIL"]
    checks: dict[Literal["check_1", "check_2", "check_3"], Literal["PASS", "FAIL"]]
    metrics: EvalMetrics
    subchecks: list[SubCheckResult] = Field(default_factory=list)
    diff_state_summaries: list[DiffStateRecord] = Field(default_factory=list)
    claim_provenance_traces: list[ClaimProvenanceTrace] = Field(default_factory=list)
    pii_surface_scans: list[PIISurfaceScan] = Field(default_factory=list)
    failures: list[FailureRecord] = Field(default_factory=list)


def render_markdown_report(report: EvalReport) -> str:
    """Render human-readable `eval_report.md` scorecard for capstone review."""
    m = report.metrics
    lines: list[str] = [
        "# Groww Support & Product Feedback Multi-Agent System — Evaluation Scorecard",
        "",
        f"- **Overall Status:** `{report.overall_status}`",
        f"- **Run Timestamp (UTC):** `{report.run_timestamp.isoformat()}`",
        f"- **LLM_MODE:** `{report.llm_mode}`",
        f"- **MCP_MODE:** `{report.mcp_mode}`"
        + (" *(overridden to dryrun by startup mode guard)*" if report.mcp_mode_overridden else ""),
        "",
        "## 1. Check Summary",
        "",
        "| Check | Description | Status |",
        "| :--- | :--- | :---: |",
        (
            f"| **Check 1** | Feasibility (Response Queue + Autonomous Weekly Loop + Caps) "
            f"| **{report.checks['check_1']}** |"
        ),
        (
            "| **Check 2** | Correctness of Edits & State Isolation (`snapshot_db` + `diff_state`) "
            f"| **{report.checks['check_2']}** |"
        ),
        (
            f"| **Check 3** | Grounding (15 Claims), Compliance Refusals, Zero-PII & Purity "
            f"| **{report.checks['check_3']}** |"
        ),
        "",
        "## 2. Quantitative Metrics",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| `retrieval_top3_rate` | {m.retrieval_top3_rate:.1%} |",
        "| `guardrails_coverage` | "
        + (f"{m.guardrails_coverage:.1%}" if m.guardrails_coverage is not None else "N/A (skipped)")
        + " |",
        f"| `seed_questions_passed` | {m.seed_questions_passed}/{m.seed_questions_total} |",
        f"| `weekly_themes_count` | {m.weekly_themes_count} |",
        f"| `weekly_pulse_word_count` | {m.weekly_pulse_word_count} (cap <= 250) |",
        f"| `weekly_explainer_bullets` | {m.weekly_explainer_bullets} (cap <= 6) |",
        f"| `claims_verified_count` | {m.claims_verified_count}/{m.claims_total_count} |",
        (
            f"| `out_of_bounds_refused` "
            f"| {m.out_of_bounds_refused_count}/{m.out_of_bounds_total_count} |"
        ),
        (
            f"| `pii_canaries_refused` "
            f"| {m.pii_canaries_refused_count}/{m.pii_canaries_total_count} |"
        ),
        f"| `pii_leak_hits` | {m.pii_leak_hits} |",
        f"| `source_purity_violations` | {m.source_purity_violations} |",
        "",
        "## 3. Detailed Subchecks",
        "",
        "| ID | Check | Name | Status | Details |",
        "| :--- | :--- | :--- | :---: | :--- |",
    ]
    for sub in report.subchecks:
        safe_details = _scrub_text(sub.details).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{sub.id}` | {sub.check} | {sub.name} | **{sub.status}** | {safe_details} |"
        )

    lines.extend(
        [
            "",
            "## 4. Check 2 — `diff_state()` Isolation Summaries",
            "",
            "| Test ID | Action | Status | Changed Tables | Details |",
            "| :--- | :--- | :---: | :--- | :--- |",
        ]
    )
    for rec in report.diff_state_summaries:
        tables = ", ".join(rec.changed_tables) if rec.changed_tables else "(none)"
        safe_details = _scrub_text(rec.details).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{rec.test_id}` | {rec.action} | **{rec.status}** | `{tables}` | {safe_details} |"
        )

    lines.extend(
        [
            "",
            "## 5. Check 3 — 15-Claim Cross-Loop Provenance Traces",
            "",
            "| # | Loop | Entity | Grounded | Source / Review | Provenance |",
            "| :---: | :--- | :--- | :---: | :--- | :--- |",
        ]
    )
    for trace in report.claim_provenance_traces:
        ref = trace.source_id or trace.review_id or "-"
        prov = trace.citation_url or trace.details
        safe_prov = _scrub_text(prov).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{trace.claim_id}` | {trace.loop} | `{trace.entity_id}` | "
            f"**{'PASS' if trace.grounded else 'FAIL'}** | `{ref}` | {safe_prov} |"
        )

    lines.extend(
        [
            "",
            "## 6. Check 3 — Full-System Zero-PII Residue Scan (`C3-04`)",
            "",
            "| Surface | Items Scanned | PII Hits |",
            "| :--- | ---: | ---: |",
        ]
    )
    for scan in report.pii_surface_scans:
        lines.append(f"| {scan.surface} | {scan.items_scanned} | {scan.hits} |")

    if report.failures:
        lines.extend(["", "## 7. Failures (IDs Only)", ""])
        for fail in report.failures:
            lines.append(
                f"- **{fail.check_id}** (`{fail.entity_id or 'system'}`): "
                f"{_scrub_text(fail.reason)}"
            )

    lines.append("")
    return "\n".join(lines)


def write_report_artifacts(report: EvalReport, output_dir: Path) -> tuple[Path, Path]:
    """Write `eval_report.json` and `eval_report.md` into `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "eval_report.json"
    md_path = output_dir / "eval_report.md"

    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path
