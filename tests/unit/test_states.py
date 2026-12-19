"""Unit tests for domain state machines and illegal state transitions."""

from __future__ import annotations

import pytest

from groww_ops.domain.errors import IllegalStateTransitionError
from groww_ops.domain.states import (
    ApprovalActionStatus,
    DraftStatus,
    ExplainerStatus,
    QuestionStatus,
    WeeklyRunStatus,
    validate_approval_transition,
    validate_draft_transition,
    validate_explainer_transition,
    validate_question_transition,
    validate_weekly_run_transition,
)


def test_question_legal_transitions() -> None:
    assert (
        validate_question_transition(QuestionStatus.QUEUED, QuestionStatus.PROCESSING)
        == QuestionStatus.PROCESSING
    )
    assert (
        validate_question_transition(QuestionStatus.PROCESSING, QuestionStatus.DRAFT_READY)
        == QuestionStatus.DRAFT_READY
    )
    for reviewable in (
        QuestionStatus.DRAFT_READY,
        QuestionStatus.REFUSED_OUT_OF_SCOPE,
        QuestionStatus.NOT_COVERED,
        QuestionStatus.ACCOUNT_HANDOFF,
    ):
        assert (
            validate_question_transition(reviewable, QuestionStatus.EDITED) == QuestionStatus.EDITED
        )
        assert (
            validate_question_transition(reviewable, QuestionStatus.APPROVED)
            == QuestionStatus.APPROVED
        )
        assert (
            validate_question_transition(reviewable, QuestionStatus.REJECTED)
            == QuestionStatus.REJECTED
        )


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (QuestionStatus.QUEUED, QuestionStatus.APPROVED),
        (QuestionStatus.QUEUED, QuestionStatus.DRAFT_READY),
        (QuestionStatus.APPROVED, QuestionStatus.REJECTED),
        (QuestionStatus.REJECTED, QuestionStatus.APPROVED),
        (QuestionStatus.ERROR, QuestionStatus.PROCESSING),
    ],
)
def test_question_illegal_transitions_raise(
    current: QuestionStatus, target: QuestionStatus
) -> None:
    with pytest.raises(IllegalStateTransitionError):
        validate_question_transition(current, target)


def test_draft_illegal_transitions_raise() -> None:
    assert (
        validate_draft_transition(DraftStatus.DRAFT_READY, DraftStatus.EDITED)
        == DraftStatus.EDITED
    )
    assert (
        validate_draft_transition(DraftStatus.EDITED, DraftStatus.APPROVED) == DraftStatus.APPROVED
    )
    with pytest.raises(IllegalStateTransitionError):
        validate_draft_transition(DraftStatus.APPROVED, DraftStatus.REJECTED)
    with pytest.raises(IllegalStateTransitionError):
        validate_draft_transition(DraftStatus.REJECTED, DraftStatus.APPROVED)


def test_weekly_run_transitions() -> None:
    assert (
        validate_weekly_run_transition(WeeklyRunStatus.PENDING, WeeklyRunStatus.RUNNING)
        == WeeklyRunStatus.RUNNING
    )
    assert (
        validate_weekly_run_transition(
            WeeklyRunStatus.RUNNING, WeeklyRunStatus.AWAITING_APPROVAL
        )
        == WeeklyRunStatus.AWAITING_APPROVAL
    )
    assert (
        validate_weekly_run_transition(
            WeeklyRunStatus.RUNNING, WeeklyRunStatus.NO_COVERAGE_PARTIAL
        )
        == WeeklyRunStatus.NO_COVERAGE_PARTIAL
    )
    with pytest.raises(IllegalStateTransitionError):
        validate_weekly_run_transition(
            WeeklyRunStatus.AWAITING_APPROVAL, WeeklyRunStatus.RUNNING
        )
    with pytest.raises(IllegalStateTransitionError):
        validate_weekly_run_transition(WeeklyRunStatus.PENDING, WeeklyRunStatus.AWAITING_APPROVAL)


def test_approval_action_transitions() -> None:
    assert (
        validate_approval_transition(ApprovalActionStatus.PENDING, ApprovalActionStatus.APPROVED)
        == ApprovalActionStatus.APPROVED
    )
    assert (
        validate_approval_transition(
            ApprovalActionStatus.APPROVED, ApprovalActionStatus.EXECUTING
        )
        == ApprovalActionStatus.EXECUTING
    )
    assert (
        validate_approval_transition(ApprovalActionStatus.FAILED, ApprovalActionStatus.EXECUTING)
        == ApprovalActionStatus.EXECUTING
    )
    with pytest.raises(IllegalStateTransitionError):
        validate_approval_transition(ApprovalActionStatus.PENDING, ApprovalActionStatus.EXECUTED)
    with pytest.raises(IllegalStateTransitionError):
        validate_approval_transition(ApprovalActionStatus.EXECUTED, ApprovalActionStatus.APPROVED)
    with pytest.raises(IllegalStateTransitionError):
        validate_approval_transition(ApprovalActionStatus.REJECTED, ApprovalActionStatus.APPROVED)


def test_explainer_transitions() -> None:
    assert (
        validate_explainer_transition(ExplainerStatus.STAGED, ExplainerStatus.ACTIVE)
        == ExplainerStatus.ACTIVE
    )
    assert (
        validate_explainer_transition(ExplainerStatus.ACTIVE, ExplainerStatus.STALE)
        == ExplainerStatus.STALE
    )
    with pytest.raises(IllegalStateTransitionError):
        validate_explainer_transition(ExplainerStatus.STALE, ExplainerStatus.ACTIVE)
    with pytest.raises(IllegalStateTransitionError):
        validate_explainer_transition(ExplainerStatus.SUPERSEDED, ExplainerStatus.ACTIVE)
