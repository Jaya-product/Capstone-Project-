"""Domain exceptions for code-enforced guardrails and state invariants."""

from __future__ import annotations


class GrowwOpsError(Exception):
    """Base exception for all domain errors."""


class DisallowedSourceError(GrowwOpsError):
    """Raised when a URL or source_id is not in the official allowlist."""


class PIIDetected(GrowwOpsError):
    """Raised when PII is detected in a protected write or ingest path.

    Never stores or formats raw PII values in the exception message.
    """

    def __init__(self, categories: list[str] | tuple[str, ...], loop: str = "unknown") -> None:
        self.categories = tuple(sorted(set(categories)))
        self.loop = loop
        cats = ", ".join(self.categories) if self.categories else "unknown"
        super().__init__(f"PII detected in {loop} (categories: {cats})")


class ValidationFailed(GrowwOpsError):
    """Raised when generated or edited content fails hard structural/grounding rules."""

    def __init__(self, reasons: list[str] | tuple[str, ...]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("; ".join(self.reasons) if self.reasons else "Validation failed")


class IllegalStateTransitionError(GrowwOpsError):
    """Raised when an entity attempts a disallowed state machine transition."""

    def __init__(self, entity: str, current: str, target: str) -> None:
        self.entity = entity
        self.current = current
        self.target = target
        super().__init__(f"Illegal {entity} state transition: {current} -> {target}")


class PayloadTamperedError(GrowwOpsError):
    """Raised when an ApprovalAction payload hash no longer matches its staged content."""


class LiveMCPNotConfiguredError(GrowwOpsError):
    """Raised when MCP_MODE=live is selected before real Google MCP adapters are configured."""
