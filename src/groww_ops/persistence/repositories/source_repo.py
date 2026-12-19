"""Repository for official fact sources (Phase 2)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import OfficialSource, SourceCategory
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import OfficialSourceORM


class SourceRepository(PIIGuardedMixin):
    """Persists OfficialSource records with PII pre-write enforcement."""

    pii_loop = "corpus_sources"

    def __init__(self, session: Session) -> None:
        self._session = session

    def _to_domain(self, row: OfficialSourceORM) -> OfficialSource:
        return OfficialSource(
            id=row.id,
            url=row.url,
            title=row.title,
            category=SourceCategory(row.category),
            scheme_id=row.scheme_id,
            topics=json.loads(row.topics_json or "[]"),
            required=bool(row.required),
            last_checked_at=row.last_checked_at,
            content_hash=row.content_hash,
        )

    def upsert(self, source: OfficialSource) -> None:
        """Insert or update an OfficialSource row."""
        self.assert_no_pii(source)
        existing = self._session.get(OfficialSourceORM, source.id)
        topics_json = json.dumps(source.topics)
        if existing is None:
            row = OfficialSourceORM(
                id=source.id,
                url=source.url,
                title=source.title,
                category=source.category.value,
                scheme_id=source.scheme_id,
                topics_json=topics_json,
                required=source.required,
                last_checked_at=source.last_checked_at,
                content_hash=source.content_hash,
            )
            self._session.add(row)
        else:
            existing.url = source.url
            existing.title = source.title
            existing.category = source.category.value
            existing.scheme_id = source.scheme_id
            existing.topics_json = topics_json
            existing.required = source.required
            existing.last_checked_at = source.last_checked_at
            existing.content_hash = source.content_hash
        self._session.commit()

    def get(self, source_id: str) -> OfficialSource | None:
        """Return OfficialSource by id or None."""
        row = self._session.get(OfficialSourceORM, source_id)
        return self._to_domain(row) if row is not None else None

    def get_by_url(self, url: str) -> OfficialSource | None:
        """Return OfficialSource by exact URL or None."""
        stmt = select(OfficialSourceORM).where(OfficialSourceORM.url == url)
        row = self._session.execute(stmt).scalar_one_or_none()
        return self._to_domain(row) if row is not None else None

    def list_all(self) -> list[OfficialSource]:
        """Return all registered OfficialSource rows ordered by id."""
        stmt = select(OfficialSourceORM).order_by(OfficialSourceORM.id.asc())
        rows = self._session.execute(stmt).scalars().all()
        return [self._to_domain(r) for r in rows]
