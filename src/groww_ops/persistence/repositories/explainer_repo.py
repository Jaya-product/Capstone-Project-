"""Repository for CanonicalExplainer records (Phase 4/5)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import CanonicalExplainer, EvidenceRef
from groww_ops.domain.states import ExplainerStatus
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import CanonicalExplainerORM


class ExplainerRepository(PIIGuardedMixin):
    """Persists CanonicalExplainer records with PII pre-write enforcement."""

    pii_loop = "canonical_explainers"

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _to_domain(row: CanonicalExplainerORM) -> CanonicalExplainer:
        raw_ev = json.loads(row.evidence_json or "[]")
        return CanonicalExplainer(
            id=row.id,
            run_id=row.run_id,
            topic=row.topic,
            entities=json.loads(row.entities_json or "[]"),
            bullets=json.loads(row.bullets_json or "[]"),
            source_ids=json.loads(row.source_ids_json or "[]"),
            evidence=[EvidenceRef.model_validate(item) for item in raw_ev],
            status=ExplainerStatus(row.status),
            approved_at=row.approved_at,
            reuse_count=row.reuse_count,
        )

    def save(self, explainer: CanonicalExplainer, *, commit: bool = True) -> None:
        """Insert or update a CanonicalExplainer record."""
        self.assert_no_pii(explainer)
        existing = self._session.get(CanonicalExplainerORM, explainer.id)
        if existing is None:
            self._session.add(
                CanonicalExplainerORM(
                    id=explainer.id,
                    run_id=explainer.run_id,
                    topic=explainer.topic,
                    entities_json=json.dumps(explainer.entities),
                    bullets_json=json.dumps(explainer.bullets),
                    source_ids_json=json.dumps(explainer.source_ids),
                    evidence_json=json.dumps([e.model_dump() for e in explainer.evidence]),
                    status=explainer.status.value,
                    approved_at=explainer.approved_at,
                    reuse_count=explainer.reuse_count,
                )
            )
        else:
            existing.topic = explainer.topic
            existing.entities_json = json.dumps(explainer.entities)
            existing.bullets_json = json.dumps(explainer.bullets)
            existing.source_ids_json = json.dumps(explainer.source_ids)
            existing.evidence_json = json.dumps([e.model_dump() for e in explainer.evidence])
            existing.status = explainer.status.value
            existing.approved_at = explainer.approved_at
            existing.reuse_count = explainer.reuse_count
        if commit:
            self._session.commit()

    def get(self, explainer_id: str) -> CanonicalExplainer | None:
        """Return CanonicalExplainer by id or None."""
        row = self._session.get(CanonicalExplainerORM, explainer_id)
        return self._to_domain(row) if row is not None else None

    def get_by_run(self, run_id: str) -> CanonicalExplainer | None:
        """Return CanonicalExplainer generated in run_id if present."""
        stmt = select(CanonicalExplainerORM).where(CanonicalExplainerORM.run_id == run_id)
        row = self._session.execute(stmt).scalars().first()
        return self._to_domain(row) if row is not None else None

    def list_active(self) -> list[CanonicalExplainer]:
        """Return all ACTIVE canonical explainers."""
        stmt = (
            select(CanonicalExplainerORM)
            .where(CanonicalExplainerORM.status == ExplainerStatus.ACTIVE.value)
            .order_by(CanonicalExplainerORM.approved_at.desc())
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def list_by_status(self, status: ExplainerStatus) -> list[CanonicalExplainer]:
        """Return canonical explainers matching a specific ExplainerStatus."""
        stmt = (
            select(CanonicalExplainerORM)
            .where(CanonicalExplainerORM.status == status.value)
            .order_by(CanonicalExplainerORM.approved_at.desc(), CanonicalExplainerORM.id.desc())
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def list_all(self) -> list[CanonicalExplainer]:
        """Return all canonical explainers ordered by approval timestamp and id."""
        stmt = select(CanonicalExplainerORM).order_by(
            CanonicalExplainerORM.approved_at.desc(),
            CanonicalExplainerORM.id.desc(),
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]
