"""Week-over-week theme trend calculation (Phase 4/5)."""

from __future__ import annotations

from groww_ops.config import TREND_DELTA_THRESHOLD
from groww_ops.domain.models import Theme, ThemeTrend, TrendLabel


def compute_theme_trends(
    *,
    run_id: str,
    current_themes: list[Theme],
    previous_themes: list[Theme] | None,
    delta_threshold: float = TREND_DELTA_THRESHOLD,
) -> list[ThemeTrend]:
    """Compare current week themes against previous week counts and share.

    First week (`previous_themes` empty/None) has no trend (`[]`).
    """
    if not previous_themes or not current_themes:
        return []

    prev_by_name = {t.theme_name: t.review_count for t in previous_themes}
    total_curr = sum(t.review_count for t in current_themes) or 1
    total_prev = sum(t.review_count for t in previous_themes) or 1

    trends: list[ThemeTrend] = []
    for theme in current_themes:
        curr_count = theme.review_count
        prev_count = prev_by_name.get(theme.theme_name, 0)
        delta = curr_count - prev_count

        if prev_count == 0 and curr_count > 0:
            label = TrendLabel.NEW
        elif curr_count == 0 and prev_count > 0:
            label = TrendLabel.DOWN
        elif curr_count == 0 and prev_count == 0:
            label = TrendLabel.FLAT
        else:
            curr_share = curr_count / total_curr
            prev_share = prev_count / total_prev
            share_delta = curr_share - prev_share
            if share_delta >= delta_threshold:
                label = TrendLabel.UP
            elif share_delta <= -delta_threshold:
                label = TrendLabel.DOWN
            else:
                label = TrendLabel.FLAT

        trends.append(
            ThemeTrend(
                run_id=run_id,
                theme_name=theme.theme_name,
                prev_count=prev_count,
                count=curr_count,
                delta=delta,
                label=label,
            )
        )
    return trends
