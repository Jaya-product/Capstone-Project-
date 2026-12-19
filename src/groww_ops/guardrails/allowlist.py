"""Exact-URL official allowlist registry loaded from manifest.yaml (Phase 1)."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

import yaml

from groww_ops.domain.errors import DisallowedSourceError
from groww_ops.domain.models import OfficialSource, SourceCategory

_DEFAULT_MANIFEST_CANDIDATES: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "data" / "raw" / "sources" / "manifest.yaml",
    Path("data/raw/sources/manifest.yaml"),
)

_MD_LINK_RE = re.compile(r"\[[^\]]*\]\((https?://[^\s)]+)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\]\"')]+")


def default_manifest_path() -> Path:
    """Return the default path to data/raw/sources/manifest.yaml."""
    for candidate in _DEFAULT_MANIFEST_CANDIDATES:
        if candidate.exists():
            return candidate
    return _DEFAULT_MANIFEST_CANDIDATES[0]


def extract_urls(text: str) -> list[str]:
    """Extract all URLs (markdown + bare) in order without double-counting."""
    if not text:
        return []

    matches: list[tuple[int, int, str]] = []
    for m in _MD_LINK_RE.finditer(text):
        matches.append((m.start(), m.end(), m.group(1).rstrip(".,;:")))

    for m in _BARE_URL_RE.finditer(text):
        start, end = m.start(), m.end()
        if any(s <= start and end <= e for s, e, _ in matches):
            continue
        matches.append((start, end, m.group(0).rstrip(".,;:)")))

    matches.sort(key=lambda item: item[0])
    return [url for _, _, url in matches]


class AllowlistRegistry:
    """Exact-URL official source registry enforcing source_id -> URL integrity."""

    def __init__(
        self,
        sources: list[OfficialSource],
        *,
        allowed_domains: set[str] | None = None,
        topics_by_id: dict[str, list[str]] | None = None,
    ) -> None:
        self._by_id: dict[str, OfficialSource] = {}
        self._by_url: dict[str, OfficialSource] = {}
        self._allowed_domains: set[str] = set(allowed_domains or set())
        self._topics_by_id: dict[str, list[str]] = dict(topics_by_id or {})

        for src in sources:
            if self._allowed_domains:
                host = urlparse(src.url).netloc
                if host not in self._allowed_domains:
                    raise DisallowedSourceError(f"Domain '{host}' not in allowlist for {src.id}")
            if src.id in self._by_id:
                raise DisallowedSourceError(f"Duplicate source_id in allowlist: {src.id}")
            if src.url in self._by_url:
                raise DisallowedSourceError(f"Duplicate exact URL in allowlist: {src.url}")
            self._by_id[src.id] = src
            self._by_url[src.url] = src

    @classmethod
    def from_manifest(cls, path: Path | str | None = None) -> AllowlistRegistry:
        """Load allowlist registry from manifest.yaml."""
        manifest_path = Path(path) if path is not None else default_manifest_path()
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        allowed_domains = set(raw.get("allowed_domains", []))
        sources: list[OfficialSource] = []
        topics_by_id: dict[str, list[str]] = {}
        for entry in raw.get("sources", []):
            sid = str(entry["id"])
            sources.append(
                OfficialSource(
                    id=sid,
                    url=str(entry["url"]),
                    title=str(entry["title"]),
                    category=SourceCategory(str(entry["category"])),
                    scheme_id=entry.get("scheme_id"),
                )
            )
            topics_by_id[sid] = [str(t) for t in entry.get("topics", [])]
        return cls(sources, allowed_domains=allowed_domains, topics_by_id=topics_by_id)

    def resolve_source_id(self, source_id: str) -> OfficialSource:
        """Return OfficialSource for an allowlisted source_id or raise DisallowedSourceError."""
        src = self._by_id.get(source_id)
        if src is None:
            raise DisallowedSourceError(f"Unknown source_id: {source_id}")
        return src

    def resolve_url(self, source_id: str) -> str:
        """Resolve an allowlisted source_id to its exact official URL."""
        return self.resolve_source_id(source_id).url

    def validate_url(self, url: str) -> OfficialSource:
        """Verify an exact URL is in the allowlist or raise DisallowedSourceError."""
        src = self._by_url.get(url)
        if src is None:
            raise DisallowedSourceError(f"Disallowed or non-exact URL: {url}")
        return src

    def is_allowlisted_url(self, url: str) -> bool:
        """Return True iff url is an exact match in the allowlist."""
        return url in self._by_url

    def topics_for(self, source_id: str) -> list[str]:
        """Return manifest topics for a registered source_id."""
        return list(self._topics_by_id.get(source_id, []))

    def list_sources(self) -> list[OfficialSource]:
        """Return all registered OfficialSource entries in manifest order."""
        return list(self._by_id.values())

    def educational_sources(self) -> list[OfficialSource]:
        """Return allowlisted official sources suitable for educational refusal links."""
        edu = [
            src
            for sid, src in self._by_id.items()
            if "education" in self._topics_by_id.get(sid, [])
            or src.category in {SourceCategory.AMFI, SourceCategory.SEBI}
        ]
        return edu or self.list_sources()
