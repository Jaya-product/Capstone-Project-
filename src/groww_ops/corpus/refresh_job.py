"""Freshness refresh job detecting content_hash changes and fetch failures (Phase 2)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from groww_ops.corpus.chunker import chunk_source
from groww_ops.corpus.fetcher import FetchError, fetch_url
from groww_ops.domain.ports import (
    ClockPort,
    CorpusRepositoryPort,
    EmbedderPort,
    SourceRepositoryPort,
)
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry

logger = logging.getLogger(__name__)


class RefreshAlert(BaseModel):
    """Alert generated when an official source fails or returns empty/blocked content."""

    source_id: str
    url: str
    reason: str


class RefreshReport(BaseModel):
    """Summary of a corpus refresh run."""

    checked_count: int = 0
    unchanged_count: int = 0
    updated_count: int = 0
    failed_count: int = 0
    stale_explainer_ids: list[str] = Field(default_factory=list)
    alerts: list[RefreshAlert] = Field(default_factory=list)


def run_refresh_job(
    *,
    source_repo: SourceRepositoryPort,
    corpus_repo: CorpusRepositoryPort,
    embedder: EmbedderPort,
    allowlist: AllowlistRegistry | None = None,
    clock: ClockPort | None = None,
    http_get: Callable[[str], tuple[int, str]] | None = None,
    source_ids: list[str] | None = None,
    on_source_changed: Callable[[str], list[str]] | None = None,
) -> RefreshReport:
    """Re-fetch allowlisted sources, update last_checked_at, and detect content changes.

    - Unchanged normalized content: updates last_checked_at only (P2-04).
    - Failed/empty/bot-blocked fetch: alerts and leaves chunks & last_checked_at intact (P2-05).
    - Changed content_hash: re-indexes chunks, updates metadata, flags affected explainers STALE.
    """
    registry = allowlist or AllowlistRegistry.from_manifest()
    report = RefreshReport()

    sources = source_repo.list_all()
    if source_ids is not None:
        wanted = set(source_ids)
        sources = [s for s in sources if s.id in wanted]

    for src in sources:
        report.checked_count += 1
        # Enforce allowlist check (raises DisallowedSourceError on tampered URL).
        registry.validate_url(src.url)

        try:
            fetched = fetch_url(
                src,
                allowlist=registry,
                http_get=http_get,
                clock=clock,
            )
        except FetchError as exc:
            report.failed_count += 1
            msg = str(exc)
            report.alerts.append(RefreshAlert(source_id=src.id, url=src.url, reason=msg))
            logger.warning("Corpus refresh alert for %s: %s", src.id, msg)
            continue

        if src.content_hash == fetched.content_hash:
            # Body unchanged (even if HTML scripts/nonces changed): only advance last_checked_at.
            updated_src = src.model_copy(update={"last_checked_at": fetched.fetched_at})
            source_repo.upsert(updated_src)
            report.unchanged_count += 1
            continue

        # Content hash changed: re-chunk, re-embed, persist, and flag stale explainers.
        chunks = chunk_source(src, fetched)
        if not chunks:
            report.failed_count += 1
            msg = f"Chunker produced 0 chunks for {src.id}; retaining previous chunks"
            report.alerts.append(RefreshAlert(source_id=src.id, url=src.url, reason=msg))
            logger.warning(msg)
            continue

        embeddings = embedder.embed_texts([f"{c.section_heading} {c.text}" for c in chunks])
        enriched: list[Any] = []
        for chunk, emb in zip(chunks, embeddings, strict=True):
            bm25 = tokenize_bm25(f"{chunk.section_heading} {chunk.text}", expand_synonyms=False)
            enriched.append(chunk.model_copy(update={"embedding": emb, "bm25_tokens": bm25}))

        corpus_repo.replace_chunks(src.id, enriched)
        updated_src = src.model_copy(
            update={
                "content_hash": fetched.content_hash,
                "last_checked_at": fetched.fetched_at,
            }
        )
        source_repo.upsert(updated_src)
        report.updated_count += 1

        if on_source_changed is not None:
            stale_ids = on_source_changed(src.id)
            report.stale_explainer_ids.extend(stale_ids)

    return report
