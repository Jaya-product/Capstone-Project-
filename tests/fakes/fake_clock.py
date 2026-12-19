"""Injectable FakeClock implementing ClockPort for deterministic time tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class FakeClock:
    """Mutable deterministic UTC clock."""

    def __init__(self, initial: datetime | None = None) -> None:
        self._now = initial or datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        self._now = self._now + timedelta(**kwargs)
        return self._now

    def set(self, dt: datetime) -> None:
        self._now = dt
