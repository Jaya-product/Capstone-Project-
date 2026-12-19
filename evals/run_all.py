"""Unified Phase 8 evaluation CLI (`python -m evals.run_all`)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from evals.checks import assert_dryrun_mcp_mode, run_all_checks
from evals.report import write_report_artifacts
from groww_ops.config import Settings

DEFAULT_REPORTS_DIR = Path(__file__).resolve().parent / "reports"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run_all",
        description="Run Phase 8 end-to-end Checks 1-3 against the assembled Groww Ops system.",
    )
    parser.add_argument(
        "--llm-mode",
        choices=("fake", "real"),
        default="fake",
        help="LLM mode for the evaluation run (default: 'fake' for deterministic offline checks).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_REPORTS_DIR,
        help="Directory for eval_report.json and eval_report.md (default: evals/reports).",
    )
    parser.add_argument(
        "--skip-coverage",
        action="store_true",
        help="Skip measuring guardrails pytest-cov percentage (faster inside nested pytest).",
    )
    parser.add_argument(
        "--strict-mcp-guard",
        action="store_true",
        help=(
            "Abort with non-zero exit if MCP_MODE is set to 'live' "
            "instead of overriding to 'dryrun'."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run Checks 1-3, write JSON & Markdown reports, and return 0 on PASS or 1 on FAIL."""
    args = _parse_args(argv)
    base_settings = Settings()

    if args.strict_mcp_guard and base_settings.MCP_MODE != "dryrun":
        assert_dryrun_mcp_mode(base_settings, None)

    resolved_llm_mode = args.llm_mode
    # Default to computing guardrails coverage unless explicitly skipped or nested inside pytest.
    include_coverage = not args.skip_coverage and "PYTEST_CURRENT_TEST" not in os.environ

    report = run_all_checks(
        llm_mode=resolved_llm_mode,
        include_coverage=include_coverage,
        base_settings=base_settings,
    )
    json_path, md_path = write_report_artifacts(report, args.output_dir)

    print(
        f"Phase 8 Evaluation: {report.overall_status} "
        f"(check_1={report.checks['check_1']}, "
        f"check_2={report.checks['check_2']}, "
        f"check_3={report.checks['check_3']})"
    )
    print(
        f"Metrics: retrieval_top3={report.metrics.retrieval_top3_rate:.1%}, "
        f"seed={report.metrics.seed_questions_passed}/{report.metrics.seed_questions_total}, "
        f"claims={report.metrics.claims_verified_count}/{report.metrics.claims_total_count}, "
        f"pii_hits={report.metrics.pii_leak_hits}, "
        f"purity_violations={report.metrics.source_purity_violations}"
    )
    print(f"Reports: {json_path} | {md_path}")
    return 0 if report.overall_status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
