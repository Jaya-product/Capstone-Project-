"""Repository for rolling-window factual question frequency events (Phase 3 / Phase 5)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import QuestionEventORM


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class FrequencyRepository(PIIGuardedMixin):
    """Persists question_events for FACTUAL questions only."""

    pii_loop = "question_events"

    def __init__(self, session: Session) -> None:
        self._session = session

    def record_event(self, cluster_key: str, occurred_at: datetime) -> None:
        """Record a single factual question occurrence."""
        self.assert_no_pii({"cluster_key": cluster_key})
        self._session.add(
            QuestionEventORM(
                id=generate_safe_id("QE"),
                cluster_key=cluster_key,
                occurred_at=_to_utc(occurred_at),
            )
        )
        self._session.commit()

    def count_since(self, cluster_key: str, since: datetime) -> int:
        """Count occurrences of cluster_key at or after `since`."""
        utc_since = _to_utc(since)
        stmt = select(func.count(QuestionEventORM.id)).where(
            QuestionEventORM.cluster_key == cluster_key,
            QuestionEventORM.occurred_at >= utc_since,
        )
        return int(self._session.execute(stmt).scalar_one() or 0)

    def keys_at_threshold(self, since: datetime, threshold: int) -> list[tuple[str, int]]:
        """Return (cluster_key, count) pairs with count >= threshold since `since`."""
        utc_since = _to_utc(since)
        stmt = (
            select(QuestionEventORM.cluster_key, func.count(QuestionEventORM.id))
            .where(QuestionEventORM.occurred_at >= utc_since)
            .group_by(QuestionEventORM.cluster_key)
            .having(func.count(QuestionEventORM.id) >= threshold)
            .order_by(func.count(QuestionEventORM.id).desc(), QuestionEventORM.cluster_key.asc())
        )
        return [(str(k), int(c)) for k, c in self._session.execute(stmt).all()]

    def list_counts_since(self, since: datetime) -> list[tuple[str, int, datetime | None]]:
        """Return (cluster_key, count, latest_occurred_at) for all keys active since `since`."""
        utc_since = _to_utc(since)
        stmt = (
            select(
                QuestionEventORM.cluster_key,
                func.count(QuestionEventORM.id),
                func.max(QuestionEventORM.occurred_at),
            )
            .where(QuestionEventORM.occurred_at >= utc_since)
            .group_by(QuestionEventORM.cluster_key)
            .order_by(func.count(QuestionEventORM.id).desc(), QuestionEventORM.cluster_key.asc())
        )
        rows = self._session.execute(stmt).all()
        return [
            (str(k), int(c), _to_utc(latest) if latest is not None else None)
            for k, c, latest in rows
        ]
