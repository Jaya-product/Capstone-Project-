"""Deterministic top-3 theme ranking with low-rating tiebreaker (Phase 4)."""

from __future__ import annotations

from groww_ops.domain.models import Review, Theme


def _low_rating_score(theme: Theme, reviews_by_id: dict[str, Review]) -> float:
    """Compute severity tiebreaker from 1-2 star share and inverse average rating."""
    matched = [reviews_by_id[rid] for rid in theme.review_ids if rid in reviews_by_id]
    if not matched:
        return 0.0
    low_star_share = sum(1 for r in matched if r.rating <= 2) / len(matched)
    avg_rating = sum(r.rating for r in matched) / len(matched)
    # Higher score when more 1-2 star reviews and lower average rating
    return low_star_share + (5.0 - avg_rating) / 4.0


def rank_themes(
    themes: list[Theme],
    reviews_by_id: dict[str, Review],
    *,
    top_n: int = 3,
) -> tuple[list[Theme], list[Theme]]:
    """Deterministically rank all clustered themes and return (all_ranked, top_n).

    Primary sort: `review_count` descending.
    Tiebreaker: low-rating severity descending, then `theme_name` ascending.
    """
    ordered = sorted(
        themes,
        key=lambda t: (
            -t.review_count,
            -round(_low_rating_score(t, reviews_by_id), 6),
            t.theme_name.lower(),
        ),
    )
    ranked = [
        theme.model_copy(update={"rank": idx})
        for idx, theme in enumerate(ordered, start=1)
    ]
    return ranked, ranked[:top_n]
