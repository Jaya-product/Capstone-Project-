"""Content-free audit repository for PII refusal events (Phase 1)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import PIIRefusalEvent
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import PIIRefusalEventORM


class AuditRepository(PIIGuardedMixin):
    """Persists content-free PII refusal audit events."""

    pii_loop = "audit"

    def __init__(self, session: Session) -> None:
        self._session = session

    def record_pii_refusal(self, event: PIIRefusalEvent) -> None:
        """Persist a content-free PIIRefusalEvent after PII persistence scan."""
        self.assert_no_pii(event)
        row = PIIRefusalEventORM(
            id=event.id,
            loop=event.loop,
            category=event.category,
            occurred_at=event.occurred_at,
        )
        self._session.add(row)
        self._session.commit()

    def list_pii_refusals(self) -> list[PIIRefusalEvent]:
        """Return recorded PII refusal audit events ordered by time."""
        stmt = select(PIIRefusalEventORM).order_by(PIIRefusalEventORM.occurred_at.asc())
        rows = self._session.execute(stmt).scalars().all()
        return [
            PIIRefusalEvent(
                id=r.id,
                loop=r.loop,
                category=r.category,
                occurred_at=r.occurred_at,
            )
            for r in rows
        ]
