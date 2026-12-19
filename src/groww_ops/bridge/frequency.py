"""Rolling-window factual question frequency tracker (Phase 3 event recording, Phase 5 bridge)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field

from groww_ops.config import FREQ_THRESHOLD, FREQ_WINDOW_DAYS
from groww_ops.domain.ports import ClockPort, FrequencyRepositoryPort


class FrequencyCount(BaseModel):
    """Single rolling-window frequency entry for a deterministic cluster_key."""

    cluster_key: str
    count: int
    meets_threshold: bool
    latest_occurred_at: datetime | None = None


class FrequencySummary(BaseModel):
    """Rolling-window frequency summary returned by GET /api/questions/frequency."""

    window_days: int
    threshold: int
    as_of: datetime
    counts: list[FrequencyCount] = Field(default_factory=list)
    threshold_hits: list[FrequencyCount] = Field(default_factory=list)


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class FrequencyTracker:
    """Tracks FACTUAL question cluster_key occurrences against ClockPort.now() (D16)."""

    def __init__(self, repo: FrequencyRepositoryPort, *, clock: ClockPort | None = None) -> None:
        self._repo = repo
        self._clock = clock

    def _now(self) -> datetime:
        now = self._clock.now() if self._clock is not None else datetime.now(UTC)
        return _to_utc(now)

    def record(self, cluster_key: str, *, occurred_at: datetime | None = None) -> datetime:
        """Record a single FACTUAL question occurrence at ClockPort.now() (or explicit time)."""
        clean_key = cluster_key.strip()
        if not clean_key:
            raise ValueError("cluster_key must be non-empty")
        ts = _to_utc(occurred_at) if occurred_at is not None else self._now()
        self._repo.record_event(clean_key, ts)
        return ts

    def count_recent(self, cluster_key: str, *, window_days: int = FREQ_WINDOW_DAYS) -> int:
        """Count occurrences of cluster_key within the trailing window_days."""
        since = self._now() - timedelta(days=window_days)
        return self._repo.count_since(cluster_key, since)

    def at_threshold(
        self,
        *,
        window_days: int = FREQ_WINDOW_DAYS,
        threshold: int = FREQ_THRESHOLD,
    ) -> list[tuple[str, int]]:
        """Return (cluster_key, count) pairs meeting or exceeding threshold in the window."""
        since = self._now() - timedelta(days=window_days)
        return self._repo.keys_at_threshold(since, threshold)

    def summary(
        self,
        *,
        window_days: int = FREQ_WINDOW_DAYS,
        threshold: int = FREQ_THRESHOLD,
    ) -> FrequencySummary:
        """Return full rolling counts and threshold hits as of ClockPort.now()."""
        as_of = self._now()
        since = as_of - timedelta(days=window_days)
        counts: list[FrequencyCount] = []
        if hasattr(self._repo, "list_counts_since"):
            raw = self._repo.list_counts_since(since)
            for key, count, latest in raw:
                counts.append(
                    FrequencyCount(
                        cluster_key=key,
                        count=count,
                        meets_threshold=count >= threshold,
                        latest_occurred_at=latest,
                    )
                )
        else:
            for key, count in self._repo.keys_at_threshold(since, 1):
                counts.append(
                    FrequencyCount(
                        cluster_key=key,
                        count=count,
                        meets_threshold=count >= threshold,
                        latest_occurred_at=None,
                    )
                )
        hits = [item for item in counts if item.meets_threshold]
        return FrequencySummary(
            window_days=window_days,
            threshold=threshold,
            as_of=as_of,
            counts=counts,
            threshold_hits=hits,
        )
