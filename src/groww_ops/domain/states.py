"""Explicit state machines and legal transition validators."""

from __future__ import annotations

from enum import StrEnum
from typing import TypeVar

from groww_ops.domain.errors import IllegalStateTransitionError

_E = TypeVar("_E", bound=StrEnum)


class QuestionStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    DRAFT_READY = "DRAFT_READY"
    REFUSED_OUT_OF_SCOPE = "REFUSED_OUT_OF_SCOPE"
    NOT_COVERED = "NOT_COVERED"
    ACCOUNT_HANDOFF = "ACCOUNT_HANDOFF"
    ERROR = "ERROR"
    EDITED = "EDITED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DraftStatus(StrEnum):
    DRAFT_READY = "DRAFT_READY"
    EDITED = "EDITED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class WeeklyRunStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    FAILED = "FAILED"
    NO_COVERAGE_PARTIAL = "NO_COVERAGE_PARTIAL"


class ApprovalActionStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"


class ExplainerStatus(StrEnum):
    STAGED = "STAGED"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    STALE = "STALE"


QUESTION_TRANSITIONS: dict[QuestionStatus, frozenset[QuestionStatus]] = {
    QuestionStatus.QUEUED: frozenset({QuestionStatus.PROCESSING}),
    QuestionStatus.PROCESSING: frozenset(
        {
            QuestionStatus.DRAFT_READY,
            QuestionStatus.REFUSED_OUT_OF_SCOPE,
            QuestionStatus.NOT_COVERED,
            QuestionStatus.ACCOUNT_HANDOFF,
            QuestionStatus.ERROR,
        }
    ),
    QuestionStatus.DRAFT_READY: frozenset(
        {QuestionStatus.EDITED, QuestionStatus.APPROVED, QuestionStatus.REJECTED}
    ),
    QuestionStatus.REFUSED_OUT_OF_SCOPE: frozenset(
        {QuestionStatus.EDITED, QuestionStatus.APPROVED, QuestionStatus.REJECTED}
    ),
    QuestionStatus.NOT_COVERED: frozenset(
        {QuestionStatus.EDITED, QuestionStatus.APPROVED, QuestionStatus.REJECTED}
    ),
    QuestionStatus.ACCOUNT_HANDOFF: frozenset(
        {QuestionStatus.EDITED, QuestionStatus.APPROVED, QuestionStatus.REJECTED}
    ),
    QuestionStatus.EDITED: frozenset(
        {QuestionStatus.EDITED, QuestionStatus.APPROVED, QuestionStatus.REJECTED}
    ),
    QuestionStatus.APPROVED: frozenset(),
    QuestionStatus.REJECTED: frozenset(),
    QuestionStatus.ERROR: frozenset(),
}

DRAFT_TRANSITIONS: dict[DraftStatus, frozenset[DraftStatus]] = {
    DraftStatus.DRAFT_READY: frozenset(
        {DraftStatus.EDITED, DraftStatus.APPROVED, DraftStatus.REJECTED}
    ),
    DraftStatus.EDITED: frozenset(
        {DraftStatus.EDITED, DraftStatus.APPROVED, DraftStatus.REJECTED}
    ),
    DraftStatus.APPROVED: frozenset(),
    DraftStatus.REJECTED: frozenset(),
}

WEEKLY_RUN_TRANSITIONS: dict[WeeklyRunStatus, frozenset[WeeklyRunStatus]] = {
    WeeklyRunStatus.PENDING: frozenset({WeeklyRunStatus.RUNNING}),
    WeeklyRunStatus.RUNNING: frozenset(
        {
            WeeklyRunStatus.AWAITING_APPROVAL,
            WeeklyRunStatus.FAILED,
            WeeklyRunStatus.NO_COVERAGE_PARTIAL,
        }
    ),
    WeeklyRunStatus.AWAITING_APPROVAL: frozenset(),
    WeeklyRunStatus.FAILED: frozenset(),
    WeeklyRunStatus.NO_COVERAGE_PARTIAL: frozenset(),
}

APPROVAL_ACTION_TRANSITIONS: dict[ApprovalActionStatus, frozenset[ApprovalActionStatus]] = {
    ApprovalActionStatus.PENDING: frozenset(
        {
            ApprovalActionStatus.APPROVED,
            ApprovalActionStatus.REJECTED,
            ApprovalActionStatus.SUPERSEDED,
        }
    ),
    ApprovalActionStatus.APPROVED: frozenset({ApprovalActionStatus.EXECUTING}),
    ApprovalActionStatus.EXECUTING: frozenset(
        {ApprovalActionStatus.EXECUTED, ApprovalActionStatus.FAILED}
    ),
    ApprovalActionStatus.FAILED: frozenset({ApprovalActionStatus.EXECUTING}),
    ApprovalActionStatus.EXECUTED: frozenset(),
    ApprovalActionStatus.REJECTED: frozenset(),
    ApprovalActionStatus.SUPERSEDED: frozenset(),
}

EXPLAINER_TRANSITIONS: dict[ExplainerStatus, frozenset[ExplainerStatus]] = {
    ExplainerStatus.STAGED: frozenset({ExplainerStatus.ACTIVE, ExplainerStatus.SUPERSEDED}),
    ExplainerStatus.ACTIVE: frozenset({ExplainerStatus.SUPERSEDED, ExplainerStatus.STALE}),
    ExplainerStatus.SUPERSEDED: frozenset(),
    ExplainerStatus.STALE: frozenset(),
}


def _validate_transition(
    entity: str,
    table: dict[_E, frozenset[_E]],
    current: _E,
    target: _E,
) -> _E:
    allowed = table.get(current, frozenset())
    if target not in allowed:
        raise IllegalStateTransitionError(entity=entity, current=str(current), target=str(target))
    return target


def validate_question_transition(current: QuestionStatus, target: QuestionStatus) -> QuestionStatus:
    """Validate and return the next QuestionStatus or raise IllegalStateTransitionError."""
    return _validate_transition("Question", QUESTION_TRANSITIONS, current, target)


def validate_draft_transition(current: DraftStatus, target: DraftStatus) -> DraftStatus:
    """Validate and return the next DraftStatus or raise IllegalStateTransitionError."""
    return _validate_transition("ReplyDraft", DRAFT_TRANSITIONS, current, target)


def validate_weekly_run_transition(
    current: WeeklyRunStatus, target: WeeklyRunStatus
) -> WeeklyRunStatus:
    """Validate and return the next WeeklyRunStatus or raise IllegalStateTransitionError."""
    return _validate_transition("WeeklyRun", WEEKLY_RUN_TRANSITIONS, current, target)


def validate_approval_transition(
    current: ApprovalActionStatus, target: ApprovalActionStatus
) -> ApprovalActionStatus:
    """Validate and return the next ApprovalActionStatus or raise IllegalStateTransitionError."""
    return _validate_transition("ApprovalAction", APPROVAL_ACTION_TRANSITIONS, current, target)


def validate_explainer_transition(
    current: ExplainerStatus, target: ExplainerStatus
) -> ExplainerStatus:
    """Validate and return the next ExplainerStatus or raise IllegalStateTransitionError."""
    return _validate_transition("Explainer", EXPLAINER_TRANSITIONS, current, target)
