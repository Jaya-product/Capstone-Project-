"""Human approval gate service: the ONLY caller of ApprovalExecutor and MCPPort."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from groww_ops.approvals.executor import ApprovalExecutor
from groww_ops.approvals.mcp_client import build_mcp_client
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.config import Settings, get_settings
from groww_ops.domain.errors import (
    GrowwOpsError,
    IllegalStateTransitionError,
    LiveMCPNotConfiguredError,
)
from groww_ops.domain.models import ApprovalAction, CanonicalExplainer, WeeklyPulse, WeeklyRun
from groww_ops.domain.ports import ClockPort, MCPPort
from groww_ops.domain.states import (
    ApprovalActionStatus,
    WeeklyRunStatus,
    validate_approval_transition,
)
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.repositories.approval_repo import ApprovalRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository


class ApprovalNotFoundError(GrowwOpsError):
    """Raised when a requested ApprovalAction ID does not exist."""


class MCPExecutionError(GrowwOpsError):
    """Raised when an approved MCP call fails after transitioning the action to FAILED."""

    def __init__(self, action_id: str, message: str) -> None:
        self.action_id = action_id
        super().__init__(message)


class ApprovalsOverview(BaseModel):
    """Summary returned by GET /api/approvals for the Approval Screen."""

    mcp_mode: Literal["dryrun", "live"]
    google_doc_id_configured: bool = False
    latest_run_id: str | None = None
    latest_run_week: str | None = None
    latest_run_status: WeeklyRunStatus | None = None
    total: int = 0
    pending_count: int = 0
    actions: list[ApprovalAction] = Field(default_factory=list)


class ApprovalService:
    """Coordinates isolated approval, rejection, payload-hash verification, and retries."""

    def __init__(
        self,
        session: Session,
        *,
        mcp_client: MCPPort | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._clock = clock
        self._allowlist = allowlist or AllowlistRegistry.from_manifest()
        self._mcp_override = mcp_client

        self._approval_repo = ApprovalRepository(session)
        self._weekly_repo = WeeklyRepository(session)
        self._explainer_repo = ExplainerRepository(session)
        self._canonical_service = CanonicalService(
            self._explainer_repo,
            weekly_repo=self._weekly_repo,
            allowlist=self._allowlist,
            clock=self._clock,
        )

    def _now(self) -> datetime:
        now = self._clock.now() if self._clock is not None else datetime.now(UTC)
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def _resolve_mcp(self) -> MCPPort:
        if self._mcp_override is not None:
            return self._mcp_override
        return build_mcp_client(self._settings)

    def _load_context(
        self, action: ApprovalAction
    ) -> tuple[WeeklyRun, WeeklyPulse, CanonicalExplainer | None]:
        run = self._weekly_repo.get(action.run_id)
        if run is None:
            raise ApprovalNotFoundError(f"WeeklyRun '{action.run_id}' not found for action")
        pulse = self._weekly_repo.get_pulse_by_run(run.id)
        if pulse is None:
            raise ApprovalNotFoundError(f"WeeklyPulse not found for run '{run.id}'")
        explainer = self._explainer_repo.get_by_run(run.id)
        return run, pulse, explainer

    def list_actions(
        self,
        *,
        run_id: str | None = None,
        status: ApprovalActionStatus | None = None,
    ) -> ApprovalsOverview:
        """List approval actions along with active MCP mode and run coverage metadata."""
        actions = self._approval_repo.list_all(run_id=run_id, status=status)
        all_actions = (
            actions
            if (run_id is None and status is None)
            else self._approval_repo.list_all(run_id=run_id)
        )
        pending_count = sum(
            1 for a in all_actions if a.status == ApprovalActionStatus.PENDING
        )

        target_run = (
            self._weekly_repo.get(run_id)
            if run_id is not None
            else self._weekly_repo.get_latest()
        )
        return ApprovalsOverview(
            mcp_mode=self._settings.MCP_MODE,
            google_doc_id_configured=bool(self._settings.GOOGLE_DOC_ID.strip()),
            latest_run_id=target_run.id if target_run else None,
            latest_run_week=target_run.week_label if target_run else None,
            latest_run_status=target_run.status if target_run else None,
            total=len(actions),
            pending_count=pending_count,
            actions=actions,
        )

    def get_action(self, action_id: str) -> ApprovalAction:
        """Return a single ApprovalAction or raise ApprovalNotFoundError."""
        action = self._approval_repo.get(action_id)
        if action is None:
            raise ApprovalNotFoundError(f"ApprovalAction '{action_id}' not found")
        return action

    def approve(
        self,
        action_id: str,
        *,
        decided_by: str = "reviewer",
    ) -> ApprovalAction:
        """Approve and execute ONLY this single action (or retry if FAILED)."""
        action = self.get_action(action_id)
        run, pulse, explainer = self._load_context(action)

        # Build executor using a placeholder/lazy check so payload integrity runs BEFORE transitions
        if action.status not in {
            ApprovalActionStatus.PENDING,
            ApprovalActionStatus.APPROVED,
            ApprovalActionStatus.FAILED,
        }:
            # Raises IllegalStateTransitionError for EXECUTED / EXECUTING / REJECTED / SUPERSEDED
            validate_approval_transition(action.status, ApprovalActionStatus.APPROVED)

        # Verify payload_hash unchanged BEFORE mutating state or calling MCP
        mcp_for_check = self._mcp_override
        checker = ApprovalExecutor(
            mcp_client=mcp_for_check if mcp_for_check is not None else _NoopMCP(),
            canonical_service=self._canonical_service,
            allowlist=self._allowlist,
            settings=self._settings,
        )
        checker.verify_integrity(action, run=run, pulse=pulse, explainer=explainer)

        now = self._now()
        current_action = action
        if current_action.status == ApprovalActionStatus.PENDING:
            approved_status = validate_approval_transition(
                current_action.status, ApprovalActionStatus.APPROVED
            )
            current_action = current_action.model_copy(
                update={
                    "status": approved_status,
                    "decided_by": decided_by,
                    "decided_at": now,
                    "error": None,
                }
            )
            self._approval_repo.save(current_action)

        # Transition APPROVED -> EXECUTING or FAILED -> EXECUTING (same idempotency_key)
        executing_status = validate_approval_transition(
            current_action.status, ApprovalActionStatus.EXECUTING
        )
        current_action = current_action.model_copy(
            update={
                "status": executing_status,
                "error": None,
            }
        )
        self._approval_repo.save(current_action)

        try:
            mcp_client = self._resolve_mcp()
            executor = ApprovalExecutor(
                mcp_client=mcp_client,
                canonical_service=self._canonical_service,
                allowlist=self._allowlist,
                settings=self._settings,
            )
            executor.execute_action(
                current_action,
                run=run,
                pulse=pulse,
                explainer=explainer,
            )
        except LiveMCPNotConfiguredError as exc:
            failed_status = validate_approval_transition(
                current_action.status, ApprovalActionStatus.FAILED
            )
            failed_action = current_action.model_copy(
                update={"status": failed_status, "error": str(exc)[:400]}
            )
            self._approval_repo.save(failed_action)
            raise
        except Exception as exc:
            self._session.rollback()
            refreshed = self._approval_repo.get(action_id) or current_action
            if refreshed.status == ApprovalActionStatus.EXECUTING:
                failed_status = validate_approval_transition(
                    refreshed.status, ApprovalActionStatus.FAILED
                )
                failed_action = refreshed.model_copy(
                    update={"status": failed_status, "error": str(exc)[:400]}
                )
                self._approval_repo.save(failed_action)
            raise MCPExecutionError(action_id, str(exc)[:400]) from exc

        executed_status = validate_approval_transition(
            current_action.status, ApprovalActionStatus.EXECUTED
        )
        done_action = current_action.model_copy(
            update={
                "status": executed_status,
                "executed_at": self._now(),
                "error": None,
            }
        )
        self._approval_repo.save(done_action, commit=False)
        self._session.commit()
        return done_action

    def reject(
        self,
        action_id: str,
        *,
        decided_by: str = "reviewer",
    ) -> ApprovalAction:
        """Reject a single PENDING ApprovalAction without calling MCP."""
        action = self.get_action(action_id)
        if action.status != ApprovalActionStatus.PENDING:
            validate_approval_transition(action.status, ApprovalActionStatus.REJECTED)
        next_status = validate_approval_transition(action.status, ApprovalActionStatus.REJECTED)
        rejected = action.model_copy(
            update={
                "status": next_status,
                "decided_by": decided_by,
                "decided_at": self._now(),
            }
        )
        self._approval_repo.save(rejected)
        return rejected


class _NoopMCP:
    """Placeholder never called during verify_integrity(); satisfies MCPPort typing."""

    def append_google_doc(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        raise IllegalStateTransitionError("MCP", "VERIFY", "EXECUTE")

    def create_gmail_draft(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        raise IllegalStateTransitionError("MCP", "VERIFY", "EXECUTE")
