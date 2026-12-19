"""Manifest domain allowlist and uniqueness validator (Step 0.6, P0-03)."""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import yaml

MANIFEST_PATH = Path("data/raw/sources/manifest.yaml")
REQUIRED_HDFC_IDS = frozenset(
    {
        "hdfc_mid_cap",
        "hdfc_flexi_cap",
        "hdfc_large_cap",
        "hdfc_small_cap",
        "hdfc_balanced_advantage",
    }
)
REQUIRED_THEMES = ("onboarding", "KYC", "payments", "statements", "withdrawals")
TRACKING_PARAMS = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref"}
)


def canonicalize_url(raw_url: str) -> str:
    """Normalize scheme/host casing, strip tracking params and trailing slashes."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    query = urlencode(sorted(filtered_query))
    return urlunparse((scheme, netloc, path, "", query, ""))


def validate_manifest(manifest_path: Path = MANIFEST_PATH) -> dict[str, object]:
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    allowed_domains = {d.lower().strip() for d in data.get("allowed_domains", [])}
    sources = data.get("sources", [])

    if not allowed_domains:
        raise ValueError("Manifest missing allowed_domains")
    if not sources:
        raise ValueError("Manifest contains no sources")

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    errors: list[str] = []
    topic_sources: dict[str, set[str]] = {t: set() for t in REQUIRED_THEMES}

    for entry in sources:
        sid = str(entry.get("id", "")).strip()
        raw_url = str(entry.get("url", "")).strip()
        cat = str(entry.get("category", "")).strip()
        if not sid or not raw_url:
            errors.append(f"Entry missing id or url: {entry}")
            continue
        if sid in seen_ids:
            errors.append(f"Duplicate source id: {sid}")
        seen_ids.add(sid)

        parsed = urlparse(raw_url)
        if parsed.scheme.lower() != "https":
            errors.append(f"Non-HTTPS URL disallowed ({sid}): {raw_url}")
        host = parsed.netloc.lower()
        if host not in allowed_domains:
            errors.append(f"Domain '{host}' not in exact allowed_domains ({sid}): {raw_url}")

        canon = canonicalize_url(raw_url)
        if canon in seen_urls:
            errors.append(f"Duplicate canonical URL ({sid}): {canon}")
        seen_urls.add(canon)

        if cat not in {"AMC", "AMFI", "SEBI", "GROWW"}:
            errors.append(f"Invalid category '{cat}' for {sid}")

        for topic in entry.get("topics", []):
            if topic in topic_sources:
                topic_sources[topic].add(sid)

    missing_required = REQUIRED_HDFC_IDS - seen_ids
    if missing_required:
        errors.append(f"Missing required HDFC scheme IDs: {sorted(missing_required)}")

    for theme, sids in topic_sources.items():
        if len(sids) < 2:
            errors.append(f"Theme '{theme}' has < 2 supporting sources in manifest: {sorted(sids)}")

    if errors:
        raise ValueError("Manifest validation failed:\n- " + "\n- ".join(errors))

    return {
        "total_sources": len(sources),
        "allowed_domains": sorted(allowed_domains),
        "required_hdfc_present": sorted(REQUIRED_HDFC_IDS),
        "theme_coverage": {k: sorted(v) for k, v in topic_sources.items()},
    }


if __name__ == "__main__":
    try:
        report = validate_manifest()
        print("Manifest validation PASSED:")
        print(f"  Total sources: {report['total_sources']}")
        print(f"  Allowed domains: {report['allowed_domains']}")
        print(f"  Required 5 HDFC IDs: {report['required_hdfc_present']}")
        for theme, sids in report["theme_coverage"].items():  # type: ignore[union-attr]
            print(f"  Theme '{theme}': {len(sids)} sources {sids}")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
