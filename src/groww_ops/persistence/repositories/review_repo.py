"""Repository for sanitized Play Store reviews and weekly batches (Phase 4)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import Review, ReviewBatch
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import PlayStoreReviewORM, ReviewBatchORM


class ReviewRepository(PIIGuardedMixin):
    """Persists sanitized PlayStoreReview batches with file_hash dedupe and PII enforcement."""

    pii_loop = "weekly_reviews"

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _batch_to_domain(row: ReviewBatchORM) -> ReviewBatch:
        return ReviewBatch(
            id=row.id,
            week_label=row.week_label,
            file_hash=row.file_hash,
            loaded_at=row.loaded_at,
            row_count=row.row_count,
        )

    @staticmethod
    def _review_to_domain(row: PlayStoreReviewORM) -> Review:
        return Review(
            review_id=row.review_id,
            batch_id=row.batch_id,
            rating=row.rating,
            sanitized_text=row.sanitized_text,
            review_date=row.review_date,
            quote_eligible=row.quote_eligible,
        )

    def get_batch_by_hash(self, week_label: str, file_hash: str) -> ReviewBatch | None:
        """Return existing ReviewBatch for (week_label, file_hash) if already loaded."""
        stmt = select(ReviewBatchORM).where(
            ReviewBatchORM.week_label == week_label,
            ReviewBatchORM.file_hash == file_hash,
        )
        row = self._session.execute(stmt).scalar_one_or_none()
        return self._batch_to_domain(row) if row is not None else None

    def get_latest_batch_for_week(self, week_label: str) -> ReviewBatch | None:
        """Return the most recently loaded ReviewBatch for week_label."""
        stmt = (
            select(ReviewBatchORM)
            .where(ReviewBatchORM.week_label == week_label)
            .order_by(ReviewBatchORM.loaded_at.desc())
        )
        row = self._session.execute(stmt).scalars().first()
        return self._batch_to_domain(row) if row is not None else None

    def get_batch(self, batch_id: str) -> ReviewBatch | None:
        """Return ReviewBatch by id."""
        row = self._session.get(ReviewBatchORM, batch_id)
        return self._batch_to_domain(row) if row is not None else None

    def save_batch(
        self,
        week_label: str,
        file_hash: str,
        reviews: list[Review],
        *,
        batch_id: str | None = None,
        loaded_at: datetime | None = None,
        commit: bool = True,
    ) -> bool:
        """Persist a weekly review batch if (week_label, file_hash) is not already loaded.

        Returns True when a new batch is stored, False when deduplicated by file_hash.
        Also skips any review_id already present in play_store_reviews so re-runs
        never duplicate review rows.
        """
        self.assert_no_pii({"week_label": week_label, "file_hash": file_hash, "reviews": reviews})

        existing_batch = self.get_batch_by_hash(week_label, file_hash)
        if existing_batch is not None:
            return False

        resolved_batch_id = batch_id or (
            reviews[0].batch_id if reviews else generate_safe_id("RB")
        )
        batch_row = ReviewBatchORM(
            id=resolved_batch_id,
            week_label=week_label,
            file_hash=file_hash,
            loaded_at=loaded_at or datetime.now(UTC),
            row_count=len(reviews),
        )
        self._session.add(batch_row)

        if reviews:
            candidate_ids = [r.review_id for r in reviews]
            existing_ids: set[str] = set()
            # Chunk IN queries so SQLite parameter limits are never exceeded on large weeks.
            for idx in range(0, len(candidate_ids), 500):
                chunk = candidate_ids[idx : idx + 500]
                rows = self._session.execute(
                    select(PlayStoreReviewORM.review_id).where(
                        PlayStoreReviewORM.review_id.in_(chunk)
                    )
                ).scalars()
                existing_ids.update(rows)

            for rev in reviews:
                if rev.review_id in existing_ids:
                    continue
                self._session.add(
                    PlayStoreReviewORM(
                        review_id=rev.review_id,
                        batch_id=resolved_batch_id,
                        rating=rev.rating,
                        sanitized_text=rev.sanitized_text,
                        review_date=rev.review_date,
                        quote_eligible=rev.quote_eligible,
                    )
                )

        if commit:
            self._session.commit()
        return True

    def get(self, review_id: str) -> Review | None:
        """Return a single Play Store review by review_id or None."""
        row = self._session.get(PlayStoreReviewORM, review_id)
        return self._review_to_domain(row) if row is not None else None

    def list_by_batch(self, batch_id: str) -> list[Review]:
        """Return all reviews in a batch ordered deterministically by review_date, review_id."""
        stmt = (
            select(PlayStoreReviewORM)
            .where(PlayStoreReviewORM.batch_id == batch_id)
            .order_by(PlayStoreReviewORM.review_date.asc(), PlayStoreReviewORM.review_id.asc())
        )
        return [self._review_to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def list_by_week(self, week_label: str) -> list[Review]:
        """Return reviews for the latest batch of week_label."""
        batch = self.get_latest_batch_for_week(week_label)
        if batch is None:
            return []
        return self.list_by_batch(batch.id)

    def count_all(self) -> int:
        """Return total number of stored play_store_reviews rows."""
        return len(self._session.execute(select(PlayStoreReviewORM.review_id)).scalars().all())
