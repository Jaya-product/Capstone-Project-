"""Phase 0 data freeze, manifest validation, and readiness gate tests."""

from __future__ import annotations

import pytest
from scripts.validate_manifest import canonicalize_url, validate_manifest
from scripts.verify_phase0 import verify_readiness


def test_manifest_validation_passes() -> None:
    report = validate_manifest()
    assert report["total_sources"] >= 10
    assert len(report["required_hdfc_present"]) == 5


def test_canonicalize_url_normalizes_case_trailing_slash_and_utm() -> None:
    u1 = canonicalize_url("HTTPS://WWW.HDFCFUND.COM/explore/mutual-funds/hdfc-mid-cap-fund/direct/?utm_source=x")
    u2 = canonicalize_url("https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct")
    assert u1 == u2


def test_manifest_validator_rejects_aggregator_or_duplicate(tmp_path) -> None:
    bad_manifest = tmp_path / "manifest.yaml"
    bad_manifest.write_text(
        """
allowed_domains:
  - www.hdfcfund.com
sources:
  - id: bad_blog
    url: https://hdfc.thirdpartyblog.com/mid-cap
    title: Blog
    category: AMC
    topics: [KYC]
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not in exact allowed_domains"):
        validate_manifest(bad_manifest)


def test_phase0_readiness_and_checksums() -> None:
    errors = verify_readiness()
    assert errors == [], f"Phase 0 readiness errors: {errors}"
