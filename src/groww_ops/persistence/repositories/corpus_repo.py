"""Repository for indexed corpus chunks (Phase 2)."""

from __future__ import annotations

import json

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from groww_ops.domain.models import CorpusChunk
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import CorpusChunkORM


class CorpusRepository(PIIGuardedMixin):
    """Persists CorpusChunk records with PII pre-write enforcement."""

    pii_loop = "corpus_chunks"

    def __init__(self, session: Session) -> None:
        self._session = session

    def _to_domain(self, row: CorpusChunkORM) -> CorpusChunk:
        return CorpusChunk(
            id=row.id,
            source_id=row.source_id,
            section_heading=row.section_heading,
            text=row.text,
            content_hash=row.content_hash,
            embedding=json.loads(row.embedding_json or "[]"),
            bm25_tokens=json.loads(row.bm25_tokens_json or "[]"),
            chunk_index=row.chunk_index,
        )

    def replace_chunks(self, source_id: str, chunks: list[CorpusChunk]) -> None:
        """Atomically replace all chunks for source_id."""
        self.assert_no_pii(chunks)
        self._session.execute(delete(CorpusChunkORM).where(CorpusChunkORM.source_id == source_id))
        for idx, chunk in enumerate(chunks):
            self._session.add(
                CorpusChunkORM(
                    id=chunk.id,
                    source_id=source_id,
                    section_heading=chunk.section_heading[:256],
                    text=chunk.text,
                    content_hash=chunk.content_hash,
                    embedding_json=json.dumps(chunk.embedding),
                    bm25_tokens_json=json.dumps(chunk.bm25_tokens),
                    chunk_index=chunk.chunk_index if chunk.chunk_index else idx,
                )
            )
        self._session.commit()

    def list_chunks(self, source_id: str | None = None) -> list[CorpusChunk]:
        """Return chunks (optionally filtered by source_id) ordered by chunk_index."""
        stmt = select(CorpusChunkORM)
        if source_id is not None:
            stmt = stmt.where(CorpusChunkORM.source_id == source_id)
        stmt = stmt.order_by(CorpusChunkORM.source_id.asc(), CorpusChunkORM.chunk_index.asc())
        rows = self._session.execute(stmt).scalars().all()
        return [self._to_domain(r) for r in rows]

    def chunk_counts_by_source(self) -> dict[str, int]:
        """Return {source_id: chunk_count} for Sources Panel diagnostics."""
        stmt = select(CorpusChunkORM.source_id, func.count(CorpusChunkORM.id)).group_by(
            CorpusChunkORM.source_id
        )
        return {sid: int(cnt) for sid, cnt in self._session.execute(stmt).all()}

    def get_chunks_by_ids(self, chunk_ids: list[str]) -> list[CorpusChunk]:
        """Return CorpusChunks matching chunk_ids preserving requested order."""
        if not chunk_ids:
            return []
        stmt = select(CorpusChunkORM).where(CorpusChunkORM.id.in_(chunk_ids))
        rows = self._session.execute(stmt).scalars().all()
        by_id = {row.id: self._to_domain(row) for row in rows}
        return [by_id[cid] for cid in chunk_ids if cid in by_id]
