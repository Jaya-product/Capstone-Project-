"""Corpus indexer: validates manifest allowlist, chunks snapshots, embeds & persists (Phase 2)."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path

from groww_ops.corpus.chunker import chunk_source
from groww_ops.corpus.fetcher import default_snapshots_dir, load_snapshot
from groww_ops.domain.models import CorpusChunk, OfficialSource
from groww_ops.domain.ports import (
    ClockPort,
    CorpusRepositoryPort,
    EmbedderPort,
    SourceRepositoryPort,
)
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry


def _load_fetch_log_dates(fetch_log_path: Path) -> dict[str, datetime]:
    if not fetch_log_path.exists():
        return {}
    dates: dict[str, datetime] = {}
    with fetch_log_path.open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            sid = row.get("source_id", "").strip()
            ts = row.get("fetched_at", "").strip()
            if sid and ts:
                try:
                    dates[sid] = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except ValueError:
                    continue
    return dates


def index_corpus(
    *,
    source_repo: SourceRepositoryPort,
    corpus_repo: CorpusRepositoryPort,
    embedder: EmbedderPort,
    allowlist: AllowlistRegistry | None = None,
    manifest_path: Path | str | None = None,
    snapshots_dir: Path | None = None,
    clock: ClockPort | None = None,
) -> tuple[int, int]:
    """Load manifest.yaml & snapshots into official_sources and corpus_chunks.

    Returns (sources_indexed, total_chunks_indexed).
    """
    registry = allowlist or AllowlistRegistry.from_manifest(manifest_path)
    snap_dir = snapshots_dir or default_snapshots_dir()
    fetch_dates = _load_fetch_log_dates(snap_dir.parent / "fetch_log.csv")
    now = clock.now() if clock is not None else datetime.now(UTC)

    sources_indexed = 0
    chunks_indexed = 0

    for src in registry.list_sources():
        # Enforce exact allowlist check before touching persistence.
        registry.validate_url(src.url)
        checked_at = fetch_dates.get(src.id, now)
        fetch_res = load_snapshot(
            src,
            snapshots_dir=snap_dir,
            allowlist=registry,
            fetched_at=checked_at,
        )

        enriched_source = OfficialSource(
            id=src.id,
            url=src.url,
            title=src.title,
            category=src.category,
            scheme_id=src.scheme_id,
            topics=registry.topics_for(src.id),
            required=src.required,
            last_checked_at=checked_at,
            content_hash=fetch_res.content_hash,
        )
        source_repo.upsert(enriched_source)
        sources_indexed += 1

        chunks = chunk_source(enriched_source, fetch_res)
        if chunks:
            embeddings = embedder.embed_texts([f"{c.section_heading} {c.text}" for c in chunks])
            enriched_chunks: list[CorpusChunk] = []
            for chunk, emb in zip(chunks, embeddings, strict=True):
                bm25 = tokenize_bm25(f"{chunk.section_heading} {chunk.text}", expand_synonyms=False)
                enriched_chunks.append(
                    chunk.model_copy(update={"embedding": emb, "bm25_tokens": bm25})
                )
            corpus_repo.replace_chunks(src.id, enriched_chunks)
            chunks_indexed += len(enriched_chunks)

    return sources_indexed, chunks_indexed
