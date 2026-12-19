"""Repository for Phase 6 ApprovalAction records with PII pre-write enforcement."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import ActionType, ApprovalAction
from groww_ops.domain.states import ApprovalActionStatus, validate_approval_transition
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import ApprovalActionORM, WeeklyRunORM


class ApprovalRepository(PIIGuardedMixin):
    """Persists isolated ApprovalAction records with pre-write PII scanning."""

    pii_loop = "approval_actions"

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _to_domain(row: ApprovalActionORM) -> ApprovalAction:
        return ApprovalAction(
            id=row.id,
            run_id=row.run_id,
            action_type=ActionType(row.action_type),
            entity_id=row.entity_id,
            target_label=row.target_label,
            payload_preview=row.payload_preview,
            payload_hash=row.payload_hash,
            idempotency_key=row.idempotency_key,
            status=ApprovalActionStatus(row.status),
            error=row.error,
            decided_by=row.decided_by,
            decided_at=row.decided_at,
            executed_at=row.executed_at,
        )

    def save(self, action: ApprovalAction, *, commit: bool = True) -> None:
        """Insert or update a single ApprovalAction record."""
        self.assert_no_pii(action)
        existing = self._session.get(ApprovalActionORM, action.id)
        if existing is None:
            self._session.add(
                ApprovalActionORM(
                    id=action.id,
                    run_id=action.run_id,
                    action_type=action.action_type.value,
                    entity_id=action.entity_id,
                    target_label=action.target_label,
                    payload_preview=action.payload_preview,
                    payload_hash=action.payload_hash,
                    idempotency_key=action.idempotency_key,
                    status=action.status.value,
                    error=action.error,
                    decided_by=action.decided_by,
                    decided_at=action.decided_at,
                    executed_at=action.executed_at,
                )
            )
        else:
            existing.run_id = action.run_id
            existing.action_type = action.action_type.value
            existing.entity_id = action.entity_id
            existing.target_label = action.target_label
            existing.payload_preview = action.payload_preview
            existing.payload_hash = action.payload_hash
            existing.idempotency_key = action.idempotency_key
            existing.status = action.status.value
            existing.error = action.error
            existing.decided_by = action.decided_by
            existing.decided_at = action.decided_at
            existing.executed_at = action.executed_at
        if commit:
            self._session.commit()

    def save_many(self, actions: list[ApprovalAction], *, commit: bool = True) -> None:
        """Persist multiple ApprovalAction records atomically."""
        for action in actions:
            self.save(action, commit=False)
        if commit:
            self._session.commit()

    def get(self, action_id: str) -> ApprovalAction | None:
        """Return ApprovalAction by id or None."""
        row = self._session.get(ApprovalActionORM, action_id)
        return self._to_domain(row) if row is not None else None

    def list_by_run(self, run_id: str) -> list[ApprovalAction]:
        """Return all ApprovalActions belonging to run_id."""
        stmt = (
            select(ApprovalActionORM)
            .where(ApprovalActionORM.run_id == run_id)
            .order_by(ApprovalActionORM.id.asc())
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def list_all(
        self,
        *,
        run_id: str | None = None,
        status: ApprovalActionStatus | None = None,
    ) -> list[ApprovalAction]:
        """Return approval actions optionally filtered by run_id and/or status."""
        stmt = select(ApprovalActionORM).join(
            WeeklyRunORM, ApprovalActionORM.run_id == WeeklyRunORM.id
        )
        if run_id is not None:
            stmt = stmt.where(ApprovalActionORM.run_id == run_id)
        if status is not None:
            stmt = stmt.where(ApprovalActionORM.status == status.value)
        stmt = stmt.order_by(
            WeeklyRunORM.triggered_at.desc(),
            ApprovalActionORM.run_id.desc(),
            ApprovalActionORM.id.asc(),
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def supersede_pending_for_week(
        self,
        week_label: str,
        *,
        exclude_run_id: str,
        decided_at: datetime | None = None,
        commit: bool = True,
    ) -> list[str]:
        """Mark prior PENDING actions for `week_label` as SUPERSEDED when a week is re-run."""
        stmt = (
            select(ApprovalActionORM)
            .join(WeeklyRunORM, ApprovalActionORM.run_id == WeeklyRunORM.id)
            .where(
                WeeklyRunORM.week_label == week_label,
                ApprovalActionORM.run_id != exclude_run_id,
                ApprovalActionORM.status == ApprovalActionStatus.PENDING.value,
            )
        )
        rows = self._session.execute(stmt).scalars().all()
        superseded_ids: list[str] = []
        for row in rows:
            current = ApprovalActionStatus(row.status)
            next_status = validate_approval_transition(current, ApprovalActionStatus.SUPERSEDED)
            row.status = next_status.value
            row.decided_by = "system:week_rerun"
            if decided_at is not None:
                row.decided_at = decided_at
            superseded_ids.append(row.id)
        if commit and superseded_ids:
            self._session.commit()
        return superseded_ids
