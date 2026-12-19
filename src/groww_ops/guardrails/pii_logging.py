"""Logging filter and formatter stripping any PII from log records (Phase 1)."""

from __future__ import annotations

import logging

from groww_ops.guardrails.pii import redact_pii


def _sanitize_arg(value: object) -> object:
    if isinstance(value, str):
        redacted, _ = redact_pii(value)
        return redacted
    if isinstance(value, dict):
        return {k: _sanitize_arg(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_sanitize_arg(v) for v in value)
    if isinstance(value, list):
        return [_sanitize_arg(v) for v in value]
    return value


class PIIRedactingFilter(logging.Filter):
    """Logging filter that redacts PII from message templates and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            redacted_msg, _ = redact_pii(record.msg)
            record.msg = redacted_msg
        if record.args:
            record.args = _sanitize_arg(record.args)  # type: ignore[assignment]
        return True


class PIISafeFormatter(logging.Formatter):
    """Formatter guaranteeing formatted log lines and tracebacks contain zero PII."""

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        redacted, _ = redact_pii(formatted)
        return redacted


def install_pii_logging(target_logger: logging.Logger | None = None) -> None:
    """Attach PIIRedactingFilter and PIISafeFormatter idempotently to the target/root logger."""
    logger = target_logger or logging.getLogger()

    if not any(isinstance(f, PIIRedactingFilter) for f in logger.filters):
        logger.addFilter(PIIRedactingFilter())

    for handler in logger.handlers:
        if not any(isinstance(f, PIIRedactingFilter) for f in handler.filters):
            handler.addFilter(PIIRedactingFilter())
        if not isinstance(handler.formatter, PIISafeFormatter):
            fmt = (
                handler.formatter._fmt
                if handler.formatter
                else "%(levelname)s %(name)s: %(message)s"
            )
            datefmt = handler.formatter.datefmt if handler.formatter else None
            handler.setFormatter(PIISafeFormatter(fmt=fmt, datefmt=datefmt))
