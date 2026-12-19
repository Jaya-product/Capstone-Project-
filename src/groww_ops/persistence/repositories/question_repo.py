"""Repository for investor questions (Phase 3)."""

from __future__ import annotations

import random
import time
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from groww_ops.domain.models import InvestorQuestion, QuestionRoute
from groww_ops.domain.states import QuestionStatus, validate_question_transition
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.db import build_skip_locked_select, is_postgresql
from groww_ops.persistence.orm import InvestorQuestionORM


class QuestionRepository(PIIGuardedMixin):
    """Persists InvestorQuestion aggregates with PII pre-write enforcement."""

    pii_loop = "response_questions"

    def __init__(self, session: Session) -> None:
        self._session = session

    def _to_domain(self, row: InvestorQuestionORM) -> InvestorQuestion:
        return InvestorQuestion(
            id=row.id,
            sanitized_text=row.sanitized_text,
            cluster_key=row.cluster_key,
            route=QuestionRoute(row.route) if row.route else None,
            status=QuestionStatus(row.status),
            created_at=row.created_at,
            processing_started_at=row.processing_started_at,
            claimed_by=row.claimed_by,
        )

    def save(self, question: InvestorQuestion, *, commit: bool = True) -> None:
        """Insert or update an InvestorQuestion row."""
        self.assert_no_pii(question)
        existing = self._session.get(InvestorQuestionORM, question.id)
        if existing is None:
            self._session.add(
                InvestorQuestionORM(
                    id=question.id,
                    sanitized_text=question.sanitized_text,
                    cluster_key=question.cluster_key,
                    route=question.route.value if question.route else None,
                    status=question.status.value,
                    created_at=question.created_at,
                    processing_started_at=question.processing_started_at,
                    claimed_by=question.claimed_by,
                )
            )
        else:
            existing.sanitized_text = question.sanitized_text
            existing.cluster_key = question.cluster_key
            existing.route = question.route.value if question.route else None
            existing.status = question.status.value
            existing.created_at = question.created_at
            existing.processing_started_at = question.processing_started_at
            existing.claimed_by = question.claimed_by
        if commit:
            self._session.commit()

    def get(self, question_id: str) -> InvestorQuestion | None:
        """Return InvestorQuestion by id or None."""
        row = self._session.get(InvestorQuestionORM, question_id)
        return self._to_domain(row) if row is not None else None

    def list_all(self) -> list[InvestorQuestion]:
        """Return all investor questions ordered newest first."""
        stmt = select(InvestorQuestionORM).order_by(
            InvestorQuestionORM.created_at.desc(), InvestorQuestionORM.id.asc()
        )
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def claim_next_queued(
        self,
        *,
        worker_id: str,
        now: datetime,
    ) -> InvestorQuestion | None:
        """Claim oldest QUEUED question atomically via SKIP LOCKED (Postgres) or CAS (SQLite)."""
        if is_postgresql(self._session):
            stmt = build_skip_locked_select(
                select(InvestorQuestionORM)
                .where(InvestorQuestionORM.status == QuestionStatus.QUEUED.value)
                .order_by(InvestorQuestionORM.created_at.asc(), InvestorQuestionORM.id.asc())
                .limit(1)
            )
            row = self._session.execute(stmt).scalars().first()
            if row is None:
                return None
            next_status = validate_question_transition(
                QuestionStatus(row.status), QuestionStatus.PROCESSING
            )
            row.status = next_status.value
            row.processing_started_at = now
            row.claimed_by = worker_id
            self._session.commit()
            return self._to_domain(row)

        # SQLite fallback: atomic compare-and-swap on QUEUED -> PROCESSING with lock retry.
        for attempt in range(8):
            try:
                candidates = self._session.execute(
                    select(InvestorQuestionORM.id)
                    .where(InvestorQuestionORM.status == QuestionStatus.QUEUED.value)
                    .order_by(InvestorQuestionORM.created_at.asc(), InvestorQuestionORM.id.asc())
                    .limit(5)
                ).scalars().all()
                if not candidates:
                    return None
                claimed_any = False
                for qid in candidates:
                    res = self._session.execute(
                        update(InvestorQuestionORM)
                        .where(
                            InvestorQuestionORM.id == qid,
                            InvestorQuestionORM.status == QuestionStatus.QUEUED.value,
                        )
                        .values(
                            status=QuestionStatus.PROCESSING.value,
                            processing_started_at=now,
                            claimed_by=worker_id,
                        )
                    )
                    if res.rowcount == 1:
                        self._session.commit()
                        claimed = self.get(qid)
                        if claimed is not None:
                            return claimed
                        claimed_any = True
                        break
                self._session.rollback()
                if not claimed_any and attempt < 7:
                    time.sleep(0.005 + random.uniform(0.0, 0.01))
            except OperationalError:
                self._session.rollback()
                if attempt < 7:
                    time.sleep(0.01 + random.uniform(0.0, 0.02))
                    continue
                raise
        return None

    def find_stale_processing(self, *, cutoff: datetime) -> list[InvestorQuestion]:
        """Return PROCESSING questions whose processing_started_at (or created_at) <= cutoff."""
        stmt = (
            select(InvestorQuestionORM)
            .where(InvestorQuestionORM.status == QuestionStatus.PROCESSING.value)
            .order_by(InvestorQuestionORM.created_at.asc(), InvestorQuestionORM.id.asc())
        )
        rows = self._session.execute(stmt).scalars().all()
        stale: list[InvestorQuestion] = []
        for row in rows:
            started = row.processing_started_at or row.created_at
            started_cmp = (
                started.replace(tzinfo=cutoff.tzinfo) if started.tzinfo is None else started
            )
            if started_cmp <= cutoff:
                stale.append(self._to_domain(row))
        return stale
