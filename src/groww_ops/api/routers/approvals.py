"""Isolated Weekly Approval Gate API router (Phase 6)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from groww_ops.api.auth import AuthUser
from groww_ops.api.deps import get_db_session, get_tracer, require_reviewer_or_admin
from groww_ops.api.schemas import ApprovalActionResponse, ApprovalsListResponse
from groww_ops.approvals.service import (
    ApprovalNotFoundError,
    ApprovalService,
    MCPExecutionError,
)
from groww_ops.domain.errors import (
    IllegalStateTransitionError,
    LiveMCPNotConfiguredError,
    PayloadTamperedError,
)
from groww_ops.domain.states import ApprovalActionStatus
from groww_ops.observability.tracing import TraceRecorder

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


def _get_approval_service(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> ApprovalService:
    return ApprovalService(
        session,
        mcp_client=getattr(request.app.state, "mcp_client", None),
        clock=getattr(request.app.state, "clock", None),
        settings=getattr(request.app.state, "settings", None),
    )


@router.get("", response_model=ApprovalsListResponse)
def list_approvals(
    service: Annotated[ApprovalService, Depends(_get_approval_service)],
    run_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[ApprovalActionStatus | None, Query(alias="status")] = None,
) -> ApprovalsListResponse:
    """List pending and decided approval actions with exact payload previews and MCP mode."""
    overview = service.list_actions(run_id=run_id, status=status_filter)
    return ApprovalsListResponse(
        mcp_mode=overview.mcp_mode,
        google_doc_id_configured=overview.google_doc_id_configured,
        latest_run_id=overview.latest_run_id,
        latest_run_week=overview.latest_run_week,
        latest_run_status=overview.latest_run_status,
        total=overview.total,
        pending_count=overview.pending_count,
        actions=[ApprovalActionResponse(**a.model_dump()) for a in overview.actions],
    )


@router.post("/{action_id}/approve", response_model=ApprovalActionResponse)
def approve_action(
    action_id: str,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    service: Annotated[ApprovalService, Depends(_get_approval_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> ApprovalActionResponse:
    """Approve and execute ONLY this single action (or retry if FAILED)."""
    try:
        action = service.approve(action_id, decided_by=user.username)
        tracer.record(
            "approvals.action.approve",
            status=action.status.value,
            actor_role=user.role.value,
            ids={
                "action_id": action.id,
                "run_id": action.run_id,
                "entity_id": action.entity_id,
                "action_type": action.action_type.value,
            },
        )
        return ApprovalActionResponse(**action.model_dump())
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PayloadTamperedError, IllegalStateTransitionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LiveMCPNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MCPExecutionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/{action_id}/reject", response_model=ApprovalActionResponse)
def reject_action(
    action_id: str,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    service: Annotated[ApprovalService, Depends(_get_approval_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> ApprovalActionResponse:
    """Reject a single PENDING approval action without calling MCP."""
    try:
        action = service.reject(action_id, decided_by=user.username)
        tracer.record(
            "approvals.action.reject",
            status=action.status.value,
            actor_role=user.role.value,
            ids={
                "action_id": action.id,
                "run_id": action.run_id,
                "entity_id": action.entity_id,
                "action_type": action.action_type.value,
            },
        )
        return ApprovalActionResponse(**action.model_dump())
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IllegalStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
