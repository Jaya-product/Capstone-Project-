"""Official source fetcher and normalized content extractor (Phase 2)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from groww_ops.domain.errors import DisallowedSourceError, GrowwOpsError
from groww_ops.domain.models import OfficialSource
from groww_ops.domain.ports import ClockPort
from groww_ops.guardrails.allowlist import AllowlistRegistry

_DEFAULT_SNAPSHOTS_CANDIDATES: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "data" / "raw" / "sources" / "snapshots",
    Path("data/raw/sources/snapshots"),
)

_MIN_VALID_TEXT_CHARS = 200
_BOT_BLOCK_MARKERS: tuple[str, ...] = (
    "verify you are human",
    "checking your browser",
    "cf-browser-verification",
    "g-recaptcha",
    "hcaptcha",
    "access denied",
    "enable javascript and cookies to continue",
)
_GROWW_FOOTER_CUTOFF_RE = re.compile(
    r"(?:Vaishnavi Tech Park|Share Market Indices\s+F&O\s+Mutual Funds|"
    r"Invest with India's #1 Stock Broker|Recent Posts\s+Milestone Gears)",
    re.IGNORECASE,
)


class FetchError(GrowwOpsError):
    """Raised when an official page fetch fails, is empty, or is bot-blocked."""


class FetchResult(BaseModel):
    """Normalized fetch payload for an official source."""

    source_id: str
    url: str
    html: str
    normalized_text: str
    structured_data: dict[str, Any] | None = None
    content_hash: str
    fetched_at: datetime


def default_snapshots_dir() -> Path:
    """Return the default path to data/raw/sources/snapshots/."""
    for candidate in _DEFAULT_SNAPSHOTS_CANDIDATES:
        if candidate.exists():
            return candidate
    return _DEFAULT_SNAPSHOTS_CANDIDATES[0]


def _compute_content_hash(
    normalized_text: str, structured_data: dict[str, Any] | None
) -> str:
    payload = normalized_text
    if structured_data is not None:
        payload = json.dumps(structured_data, sort_keys=True, ensure_ascii=False) + "\n" + payload
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_normalized_content(
    html: str, source_id: str
) -> tuple[dict[str, Any] | None, str]:
    """Extract deterministic main content + structured fund JSON, stripping volatile HTML noise."""
    soup = BeautifulSoup(html, "html.parser")
    structured_data: dict[str, Any] | None = None

    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data and next_data.string and source_id.startswith("hdfc_"):
        try:
            payload = json.loads(next_data.string)
            page_props = payload.get("props", {}).get("pageProps", {})
            if isinstance(page_props, dict) and page_props:
                # Drop volatile timestamps from structured payload if present.
                cleaned_props = dict(page_props)
                single_fund = cleaned_props.get("singleFundResponse")
                if isinstance(single_fund, dict):
                    structured_data = {"singleFundResponse": single_fund}
                else:
                    structured_data = cleaned_props
        except json.JSONDecodeError:
            structured_data = None

    # Remove non-content / volatile boilerplate elements before computing text & hash (P2-04).
    for tag in soup(
        ["script", "style", "noscript", "svg", "header", "nav", "footer", "aside", "input"]
    ):
        tag.decompose()

    main = soup.find("article") or soup.find("main") or soup.body or soup
    raw_text = " ".join(main.get_text(" ").split())

    if source_id.startswith("groww_"):
        cutoff = _GROWW_FOOTER_CUTOFF_RE.search(raw_text)
        if cutoff:
            raw_text = raw_text[: cutoff.start()].strip()

    return structured_data, raw_text.strip()


def validate_fetched_body(html: str, normalized_text: str, source_id: str) -> None:
    """Reject empty, JS-shell, or bot-blocked responses (P2-05)."""
    lowered_html = html.lower()
    lowered_text = normalized_text.lower()
    for marker in _BOT_BLOCK_MARKERS:
        if marker in lowered_text or (
            len(normalized_text) < 800 and marker in lowered_html
        ):
            raise FetchError(f"Bot/CAPTCHA block detected while fetching {source_id}")
    if len(normalized_text) < _MIN_VALID_TEXT_CHARS:
        raise FetchError(
            f"Empty or shell response for {source_id} ({len(normalized_text)} chars)"
        )


def load_snapshot(
    source: OfficialSource,
    *,
    snapshots_dir: Path | None = None,
    allowlist: AllowlistRegistry | None = None,
    fetched_at: datetime | None = None,
) -> FetchResult:
    """Load and normalize a local snapshot from data/raw/sources/snapshots/."""
    if allowlist is not None:
        allowlist.validate_url(source.url)

    base_dir = snapshots_dir or default_snapshots_dir()
    html_path = base_dir / f"{source.id}.html"
    txt_path = base_dir / f"{source.id}.txt"

    if html_path.exists():
        html = html_path.read_text(encoding="utf-8")
        structured, norm_text = extract_normalized_content(html, source.id)
    elif txt_path.exists():
        raw_txt = txt_path.read_text(encoding="utf-8")
        html = f"<html><body><main>{raw_txt}</main></body></html>"
        structured = None
        norm_text = " ".join(raw_txt.split())
    else:
        raise FetchError(f"Snapshot missing for source '{source.id}' in {base_dir}")

    validate_fetched_body(html, norm_text, source.id)
    return FetchResult(
        source_id=source.id,
        url=source.url,
        html=html,
        normalized_text=norm_text,
        structured_data=structured,
        content_hash=_compute_content_hash(norm_text, structured),
        fetched_at=fetched_at or datetime.now(UTC),
    )


def fetch_url(
    source: OfficialSource,
    *,
    allowlist: AllowlistRegistry | None = None,
    http_get: Callable[[str], tuple[int, str]] | None = None,
    clock: ClockPort | None = None,
) -> FetchResult:
    """Fetch an official allowlisted URL live and return normalized FetchResult."""
    if allowlist is not None:
        allowlist.validate_url(source.url)
    elif not source.url.startswith("https://"):
        raise DisallowedSourceError(f"Only HTTPS official URLs are permitted: {source.url}")

    now = clock.now() if clock is not None else datetime.now(UTC)

    try:
        if http_get is not None:
            status_code, html = http_get(source.url)
        else:
            resp = httpx.get(
                source.url,
                follow_redirects=True,
                timeout=20.0,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            status_code, html = resp.status_code, resp.text
    except Exception as exc:
        raise FetchError(f"HTTP fetch failed for {source.id}: {type(exc).__name__}") from exc

    if status_code != 200:
        raise FetchError(f"Non-200 status ({status_code}) fetching {source.id}")

    structured, norm_text = extract_normalized_content(html, source.id)
    validate_fetched_body(html, norm_text, source.id)

    return FetchResult(
        source_id=source.id,
        url=source.url,
        html=html,
        normalized_text=norm_text,
        structured_data=structured,
        content_hash=_compute_content_hash(norm_text, structured),
        fetched_at=now,
    )
