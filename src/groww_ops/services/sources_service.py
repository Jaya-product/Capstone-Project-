"""Application service for official source registry and corpus indexing (Phase 2)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.corpus.refresh_job import RefreshReport, run_refresh_job
from groww_ops.domain.models import RetrievalMode, SourceCategory
from groww_ops.domain.ports import ClockPort, EmbedderPort
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.draft_repo import DraftRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository


class ClaimEvidenceItem(BaseModel):
    """Single claim-level evidence snippet resolved to its official source."""

    chunk_id: str
    source_id: str
    source_title: str
    section_heading: str
    snippet: str
    url: str
    category: SourceCategory
    last_checked_at: datetime | None = None


class ClaimProvenance(BaseModel):
    """Claim-level provenance payload for GET /api/sources/claims/{draft_id}."""

    draft_id: str
    question_id: str
    draft_text: str
    source_id: str | None = None
    source_title: str | None = None
    citation_url: str | None = None
    category: SourceCategory | None = None
    last_checked_at: datetime | None = None
    retrieval_mode: RetrievalMode
    attempted_docs: list[str] = []
    evidence: list[ClaimEvidenceItem] = []


class SourceSummary(BaseModel):
    """Registry-level view model for the Sources Panel and GET /api/sources."""

    id: str
    url: str
    title: str
    category: SourceCategory
    scheme_id: str | None = None
    topics: list[str] = []
    required: bool = False
    last_checked_at: datetime | None = None
    content_hash: str | None = None
    chunk_count: int = 0


class SourcesService:
    """Coordinates corpus indexing and registry-level source queries."""

    def __init__(
        self,
        source_repo: SourceRepository,
        corpus_repo: CorpusRepository,
        *,
        embedder: EmbedderPort | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
    ) -> None:
        self._source_repo = source_repo
        self._corpus_repo = corpus_repo
        self._embedder = embedder or LocalHashingEmbedder()
        self._allowlist = allowlist
        self._clock = clock

    def ensure_indexed(
        self,
        *,
        manifest_path: Path | str | None = None,
        snapshots_dir: Path | None = None,
    ) -> tuple[int, int]:
        """Index manifest sources & snapshots if official_sources is currently empty."""
        existing = self._source_repo.list_all()
        if existing:
            return len(existing), sum(self._corpus_repo.chunk_counts_by_source().values())
        return index_corpus(
            source_repo=self._source_repo,
            corpus_repo=self._corpus_repo,
            embedder=self._embedder,
            allowlist=self._allowlist,
            manifest_path=manifest_path,
            snapshots_dir=snapshots_dir,
            clock=self._clock,
        )

    def list_sources(
        self,
        *,
        category: SourceCategory | None = None,
        query: str | None = None,
        auto_index: bool = True,
    ) -> list[SourceSummary]:
        """Return registered official sources with chunk counts and optional filtering."""
        if auto_index:
            self.ensure_indexed()

        sources = self._source_repo.list_all()
        counts = self._corpus_repo.chunk_counts_by_source()
        needle = query.strip().lower() if query else ""

        results: list[SourceSummary] = []
        for src in sources:
            if category is not None and src.category != category:
                continue
            if needle:
                haystack = (
                    f"{src.id} {src.title} {src.url} "
                    f"{src.scheme_id or ''} {' '.join(src.topics)}"
                ).lower()
                if needle not in haystack:
                    continue
            results.append(
                SourceSummary(
                    id=src.id,
                    url=src.url,
                    title=src.title,
                    category=src.category,
                    scheme_id=src.scheme_id,
                    topics=src.topics,
                    required=src.required,
                    last_checked_at=src.last_checked_at,
                    content_hash=src.content_hash,
                    chunk_count=counts.get(src.id, 0),
                )
            )
        return results

    def get_claim_provenance(
        self,
        draft_id: str,
        *,
        draft_repo: DraftRepository,
    ) -> ClaimProvenance | None:
        """Resolve a reply draft's evidence_chunk_ids and URL for claim-level inspection."""
        draft = draft_repo.get(draft_id) or draft_repo.get_by_question(draft_id)
        if draft is None:
            return None

        registry = self._allowlist or AllowlistRegistry.from_manifest()
        primary_src = self._source_repo.get(draft.source_id) if draft.source_id else None
        resolved_citation_url = draft.citation_url
        if draft.source_id:
            resolved_citation_url = registry.resolve_url(draft.source_id)

        chunks = self._corpus_repo.get_chunks_by_ids(draft.evidence_chunk_ids)
        evidence_items: list[ClaimEvidenceItem] = []
        for ch in chunks:
            src = self._source_repo.get(ch.source_id)
            if src is None:
                src = registry.resolve_source_id(ch.source_id)
            official_url = registry.resolve_url(src.id)
            evidence_items.append(
                ClaimEvidenceItem(
                    chunk_id=ch.id,
                    source_id=src.id,
                    source_title=src.title,
                    section_heading=ch.section_heading,
                    snippet=ch.text,
                    url=official_url,
                    category=src.category,
                    last_checked_at=src.last_checked_at,
                )
            )

        return ClaimProvenance(
            draft_id=draft.id,
            question_id=draft.question_id,
            draft_text=draft.draft_text,
            source_id=draft.source_id,
            source_title=primary_src.title if primary_src else None,
            citation_url=resolved_citation_url,
            category=primary_src.category if primary_src else None,
            last_checked_at=primary_src.last_checked_at if primary_src else None,
            retrieval_mode=draft.retrieval_mode,
            attempted_docs=draft.attempted_docs,
            evidence=evidence_items,
        )

    def refresh_sources(
        self,
        *,
        http_get: Callable[[str], tuple[int, str]] | None = None,
        source_ids: list[str] | None = None,
        on_source_changed: Callable[[str], list[str]] | None = None,
    ) -> RefreshReport:
        """Run corpus freshness refresh and propagate content-hash changes to explainers."""
        return run_refresh_job(
            source_repo=self._source_repo,
            corpus_repo=self._corpus_repo,
            embedder=self._embedder,
            allowlist=self._allowlist,
            clock=self._clock,
            http_get=http_get,
            source_ids=source_ids,
            on_source_changed=on_source_changed,
        )
