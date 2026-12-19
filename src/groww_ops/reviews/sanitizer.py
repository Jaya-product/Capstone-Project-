"""Review PII sanitizer, quote-eligibility marker, and short-review filter (Phase 4)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from groww_ops.config import MIN_REVIEW_CHARS
from groww_ops.domain.models import Review
from groww_ops.guardrails.pii import redact_pii
from groww_ops.reviews.loader import RawReviewRow


class SanitizedBatchResult(BaseModel):
    """Output of sanitizing a weekly review batch (D2)."""

    reviews: list[Review]
    clusterable_reviews: list[Review]
    total_count: int
    redacted_count: int
    short_excluded_count: int
    redacted_categories: list[str] = Field(default_factory=list)


def sanitize_reviews(
    raw_rows: list[RawReviewRow],
    *,
    batch_id: str,
    min_chars: int = MIN_REVIEW_CHARS,
) -> SanitizedBatchResult:
    """Run guardrails/pii.py redaction on every review row (ignoring reviewer names).

    - Any row with detected PII or prior `[REDACTED_*]` marker gets `quote_eligible=False` (D2).
    - Rows shorter than `min_chars` remain in `reviews` (and `total_count`) but are excluded
      from `clusterable_reviews`.
    """
    reviews: list[Review] = []
    clusterable: list[Review] = []
    redacted_count = 0
    short_excluded = 0
    categories: set[str] = set()

    for row in raw_rows:
        redacted_text, verdict = redact_pii(row.review_text)
        clean_text = " ".join(redacted_text.split()).strip()
        prior_scrub_marker = "[REDACTED_" in clean_text
        was_redacted = verdict.has_pii or prior_scrub_marker
        if was_redacted:
            redacted_count += 1
            categories.update(verdict.categories)
            if prior_scrub_marker and not verdict.categories:
                categories.add("PRE_SCRUBBED")

        review = Review(
            review_id=row.review_id,
            batch_id=batch_id,
            rating=row.rating,
            sanitized_text=clean_text,
            review_date=row.review_date,
            quote_eligible=not was_redacted,
        )
        reviews.append(review)

        if len(clean_text) < min_chars:
            short_excluded += 1
        else:
            clusterable.append(review)

    return SanitizedBatchResult(
        reviews=reviews,
        clusterable_reviews=clusterable,
        total_count=len(reviews),
        redacted_count=redacted_count,
        short_excluded_count=short_excluded,
        redacted_categories=sorted(categories),
    )


def sanitize_stored_reviews(
    reviews: list[Review],
    *,
    min_chars: int = MIN_REVIEW_CHARS,
) -> SanitizedBatchResult:
    """Re-verify stored Review objects and split out clusterable reviews (>= min_chars)."""
    verified: list[Review] = []
    clusterable: list[Review] = []
    redacted_count = 0
    short_excluded = 0
    categories: set[str] = set()

    for rev in reviews:
        redacted_text, verdict = redact_pii(rev.sanitized_text)
        clean_text = " ".join(redacted_text.split()).strip()
        was_redacted = verdict.has_pii or ("[REDACTED_" in clean_text) or (not rev.quote_eligible)
        if verdict.has_pii:
            redacted_count += 1
            categories.update(verdict.categories)
        elif not rev.quote_eligible or "[REDACTED_" in clean_text:
            redacted_count += 1

        checked = rev.model_copy(
            update={
                "sanitized_text": clean_text,
                "quote_eligible": rev.quote_eligible and not was_redacted,
            }
        )
        verified.append(checked)
        if len(clean_text) < min_chars:
            short_excluded += 1
        else:
            clusterable.append(checked)

    return SanitizedBatchResult(
        reviews=verified,
        clusterable_reviews=clusterable,
        total_count=len(verified),
        redacted_count=redacted_count,
        short_excluded_count=short_excluded,
        redacted_categories=sorted(categories),
    )
