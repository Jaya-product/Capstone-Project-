"""ID-and-count-only observability tracing (Phase 7): zero free text ever exported."""

from __future__ import annotations

import json
import re
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace as otel_trace
from pydantic import BaseModel, ConfigDict, Field, field_validator

from groww_ops.domain.ports import ClockPort
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii import detect_pii

_SAFE_ID_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_SAFE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,48}$")
_SAFE_EVENT_RE = re.compile(r"^[a-z][a-z0-9_.]{1,64}$")
_SAFE_STATUS_RE = re.compile(r"^[A-Za-z0-9_:-]{1,48}$")


def _assert_safe_token(value: str, *, pattern: re.Pattern[str], field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or not pattern.match(cleaned):
        raise ValueError(
            f"Unsafe or free-text value rejected for trace field '{field_name}'"
        )
    verdict = detect_pii(cleaned)
    if verdict.has_pii:
        raise ValueError(f"PII detected in trace field '{field_name}'")
    return cleaned


class SafeTraceEvent(BaseModel):
    """Strict trace record carrying only safe IDs, enum statuses, and integer counts."""

    model_config = ConfigDict(extra="forbid")

    trace_id: str = Field(default_factory=lambda: generate_safe_id("TR"))
    event_name: str
    occurred_at: datetime
    status: str | None = None
    actor_role: str | None = None
    ids: dict[str, str] = Field(default_factory=dict)
    counts: dict[str, int] = Field(default_factory=dict)

    @field_validator("trace_id")
    @classmethod
    def _validate_trace_id(cls, value: str) -> str:
        return _assert_safe_token(value, pattern=_SAFE_ID_VALUE_RE, field_name="trace_id")

    @field_validator("event_name")
    @classmethod
    def _validate_event_name(cls, value: str) -> str:
        return _assert_safe_token(value, pattern=_SAFE_EVENT_RE, field_name="event_name")

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _assert_safe_token(value, pattern=_SAFE_STATUS_RE, field_name="status")

    @field_validator("actor_role")
    @classmethod
    def _validate_actor_role(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _assert_safe_token(value, pattern=_SAFE_STATUS_RE, field_name="actor_role")

    @field_validator("ids")
    @classmethod
    def _validate_ids(cls, value: dict[str, str]) -> dict[str, str]:
        sanitized: dict[str, str] = {}
        for k, v in value.items():
            safe_k = _assert_safe_token(str(k), pattern=_SAFE_KEY_RE, field_name="ids.key")
            safe_v = _assert_safe_token(
                str(v), pattern=_SAFE_ID_VALUE_RE, field_name=f"ids.{safe_k}"
            )
            sanitized[safe_k] = safe_v
        return sanitized

    @field_validator("counts")
    @classmethod
    def _validate_counts(cls, value: dict[str, int]) -> dict[str, int]:
        sanitized: dict[str, int] = {}
        for k, v in value.items():
            safe_k = _assert_safe_token(str(k), pattern=_SAFE_KEY_RE, field_name="counts.key")
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"Trace count '{safe_k}' must be an integer")
            sanitized[safe_k] = v
        return sanitized


class TraceRecorder:
    """Thread-safe bounded recorder emitting IDs and counts only (zero user/review text)."""

    def __init__(self, *, max_events: int = 500, clock: ClockPort | None = None) -> None:
        self._max_events = max(1, max_events)
        self._clock = clock
        self._events: deque[SafeTraceEvent] = deque(maxlen=self._max_events)
        self._lock = threading.Lock()
        self._tracer = otel_trace.get_tracer("groww_ops")

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(UTC)

    def record(
        self,
        event_name: str,
        *,
        status: str | None = None,
        actor_role: str | None = None,
        ids: dict[str, str] | None = None,
        counts: dict[str, int] | None = None,
        occurred_at: datetime | None = None,
    ) -> SafeTraceEvent:
        """Validate, emit an OTel span with IDs/counts only, and append to the ring buffer."""
        event = SafeTraceEvent(
            event_name=event_name,
            occurred_at=occurred_at or self._now(),
            status=status,
            actor_role=actor_role,
            ids=ids or {},
            counts=counts or {},
        )

        attrs: dict[str, str | int] = {"trace.id": event.trace_id}
        if event.status:
            attrs["status"] = event.status
        if event.actor_role:
            attrs["actor.role"] = event.actor_role
        for k, v in event.ids.items():
            attrs[f"id.{k}"] = v
        for k, v in event.counts.items():
            attrs[f"count.{k}"] = v

        with self._tracer.start_as_current_span(event.event_name) as span:
            for attr_k, attr_v in attrs.items():
                span.set_attribute(attr_k, attr_v)

        with self._lock:
            self._events.append(event)
        return event

    def list_events(self, *, limit: int = 100) -> list[SafeTraceEvent]:
        """Return newest trace events first, capped at `limit`."""
        with self._lock:
            items = list(self._events)
        items.reverse()
        return items[: max(1, limit)]

    def export_dicts(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Export JSON-serializable trace dicts containing IDs and counts only."""
        return [ev.model_dump(mode="json") for ev in self.list_events(limit=limit)]

    def export_jsonl(self, *, limit: int = 100) -> str:
        """Export newline-delimited JSON traces containing IDs and counts only."""
        return "\n".join(
            json.dumps(item, sort_keys=True) for item in self.export_dicts(limit=limit)
        )

    def clear(self) -> None:
        """Reset buffered trace events (intended for isolated test runs)."""
        with self._lock:
            self._events.clear()
