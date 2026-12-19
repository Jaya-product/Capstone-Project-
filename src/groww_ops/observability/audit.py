"""Content-free observability audit helpers (Phase 1)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from groww_ops.domain.models import PIIRefusalEvent
from groww_ops.domain.ports import AuditRepositoryPort, ClockPort


def record_pii_refusal(
    repo: AuditRepositoryPort,
    *,
    loop: str,
    categories: list[str] | tuple[str, ...],
    clock: ClockPort | None = None,
) -> PIIRefusalEvent:
    """Create and persist a strictly content-free PIIRefusalEvent (D1)."""
    occurred_at = clock.now() if clock is not None else datetime.now(UTC)
    cat_str = ",".join(sorted({c.strip().upper() for c in categories if c.strip()}))
    category_str = cat_str or "UNKNOWN"
    event = PIIRefusalEvent(
        id=f"pii-{uuid4().hex[:8]}",
        loop=loop,
        category=category_str,
        occurred_at=occurred_at,
    )
    repo.record_pii_refusal(event)
    return event
