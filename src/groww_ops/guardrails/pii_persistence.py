"""Persistence and state-checkpointer write hooks preventing PII storage (Phase 1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from groww_ops.domain.errors import PIIDetected
from groww_ops.guardrails.pii import detect_pii

_GUARDED_SESSIONS: set[int] = set()


def scan_payload_for_pii(payload: Any, *, loop: str = "persistence") -> None:
    """Recursively inspect serialized payloads and raise PIIDetected on any PII hit."""
    categories: set[str] = set()

    def _walk(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, str):
            verdict = detect_pii(value)
            if verdict.has_pii:
                categories.update(verdict.categories)
            return
        if isinstance(value, BaseModel):
            _walk(value.model_dump())
            return
        if isinstance(value, dict):
            for k, v in value.items():
                _walk(k)
                _walk(v)
            return
        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                _walk(item)
            return

    _walk(payload)
    if categories:
        raise PIIDetected(categories=sorted(categories), loop=loop)


def _scan_orm_instance(instance: object, *, loop: str = "persistence") -> None:
    mapper = inspect(instance.__class__)
    values = {
        attr.key: getattr(instance, attr.key)
        for attr in mapper.column_attrs
    }
    scan_payload_for_pii(values, loop=loop)


def _before_flush_pii_guard(
    session: Session, flush_context: Any, instances: Any  # noqa: ARG001
) -> None:
    for obj in (*session.new, *session.dirty):
        _scan_orm_instance(obj, loop="persistence")


def register_session_pii_guard(target: type[Session] | Session = Session) -> None:
    """Register the SQLAlchemy before_flush PII scan hook idempotently."""
    target_id = id(target)
    if target_id in _GUARDED_SESSIONS:
        return
    event.listen(target, "before_flush", _before_flush_pii_guard)
    _GUARDED_SESSIONS.add(target_id)


class PIIGuardedMixin:
    """Mixin for repositories and checkpointers enforcing pre-write PII scanning."""

    pii_loop: str = "persistence"

    def assert_no_pii(self, payload: Any) -> None:
        """Scan any model, dict, or primitive before writing to storage."""
        scan_payload_for_pii(payload, loop=self.pii_loop)
