"""Investor Question Queue API router (Phase 3)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from groww_ops.api.auth import AuthUser
from groww_ops.api.deps import (
    enforce_ingest_rate_limit,
    get_db_session,
    get_tracer,
    require_reviewer_or_admin,
)
from groww_ops.api.schemas import (
    ApproveDraftRequest,
    DraftVersionResponse,
    EditDraftRequest,
    IngestQuestionRequest,
    QuestionFrequencyItemResponse,
    QuestionFrequencyResponse,
    QueueItemResponse,
    QueueListResponse,
    ReplyDraftResponse,
)
from groww_ops.bridge.frequency import FrequencyTracker
from groww_ops.config import FREQ_THRESHOLD, FREQ_WINDOW_DAYS
from groww_ops.domain.errors import (
    DisallowedSourceError,
    IllegalStateTransitionError,
    PIIDetected,
    ValidationFailed,
)
from groww_ops.domain.models import QuestionRoute
from groww_ops.domain.states import QuestionStatus
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.persistence.repositories.frequency_repo import FrequencyRepository
from groww_ops.services.queue_service import (
    ItemNotFoundError,
    OverrideRequiredError,
    QueueItem,
    QueueService,
    VersionConflictError,
)

router = APIRouter(prefix="/api/queue", tags=["queue"])
questions_router = APIRouter(prefix="/api/questions", tags=["questions"])


def _get_queue_service(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> QueueService:
    return QueueService(
        session,
        llm=getattr(request.app.state, "llm", None),
        embedder=getattr(request.app.state, "embedder", None),
        clock=getattr(request.app.state, "clock", None),
        settings=getattr(request.app.state, "settings", None),
    )


def _to_response(item: QueueItem) -> QueueItemResponse:
    return QueueItemResponse(
        id=item.question.id,
        question_id=item.question.id,
        sanitized_text=item.question.sanitized_text,
        cluster_key=item.question.cluster_key,
        route=item.question.route,
        status=item.question.status,
        created_at=item.question.created_at,
        draft=ReplyDraftResponse(**item.draft.model_dump()),
        versions=[DraftVersionResponse(**v.model_dump()) for v in item.versions],
    )


@router.get("", response_model=QueueListResponse)
def list_queue(
    service: Annotated[QueueService, Depends(_get_queue_service)],
    status_filter: Annotated[QuestionStatus | None, Query(alias="status")] = None,
    route: Annotated[QuestionRoute | None, Query()] = None,
    flagged_only: Annotated[bool, Query()] = False,
) -> QueueListResponse:
    """List investor questions and their reply drafts."""
    items = service.list_queue(
        status=status_filter,
        route=route,
        flagged_only=flagged_only,
    )
    return QueueListResponse(
        total=len(items),
        items=[_to_response(it) for it in items],
    )


@router.get("/{item_id}", response_model=QueueItemResponse)
def get_queue_item(
    item_id: str,
    service: Annotated[QueueService, Depends(_get_queue_service)],
) -> QueueItemResponse:
    """Retrieve a single investor question + reply draft + version history."""
    try:
        return _to_response(service.get_item(item_id))
    except ItemNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/ingest", response_model=QueueItemResponse, status_code=status.HTTP_201_CREATED)
def ingest_question(
    payload: IngestQuestionRequest,
    user: Annotated[AuthUser, Depends(enforce_ingest_rate_limit)],
    service: Annotated[QueueService, Depends(_get_queue_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
):
    """Ingest a retail investor question through PII gate and Response Loop."""
    try:
        item = service.ingest_question(
            payload.question_text,
            question_id=payload.question_id,
        )
        ids: dict[str, str] = {
            "question_id": item.question.id,
            "draft_id": item.draft.id,
        }
        if item.question.cluster_key:
            ids["cluster_key"] = item.question.cluster_key
        tracer.record(
            "response.ingest",
            status=item.question.status.value,
            actor_role=user.role.value,
            ids=ids,
            counts={
                "evidence_chunks": len(item.draft.evidence_chunk_ids),
                "attempted_docs": len(item.draft.attempted_docs),
            },
        )
        return _to_response(item)
    except PIIDetected as exc:
        tracer.record(
            "response.ingest.pii_refused",
            status="REFUSED_PII",
            actor_role=user.role.value,
            counts={"categories": len(exc.categories)},
        )
        return JSONResponse(
            status_code=400,
            content={
                "status": "REFUSED_PII",
                "detail": "Personal or sensitive information detected and refused.",
                "categories": list(exc.categories),
            },
        )


@router.patch("/{item_id}/draft", response_model=QueueItemResponse)
def edit_draft(
    item_id: str,
    payload: EditDraftRequest,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    service: Annotated[QueueService, Depends(_get_queue_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
):
    """Edit a single reply draft after full PII, validator, and grounding re-checks."""
    try:
        item = service.edit_draft(
            item_id,
            payload.draft_text,
            edited_by=user.username,
            expected_version=payload.expected_version,
        )
        tracer.record(
            "response.draft.edit",
            status=item.draft.status.value,
            actor_role=user.role.value,
            ids={"question_id": item.question.id, "draft_id": item.draft.id},
            counts={"version": item.draft.version},
        )
        return _to_response(item)
    except ItemNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PIIDetected as exc:
        return JSONResponse(
            status_code=400,
            content={
                "status": "REFUSED_PII",
                "detail": "Personal or sensitive information detected in draft edit and rejected.",
                "categories": list(exc.categories),
            },
        )
    except (VersionConflictError, IllegalStateTransitionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValidationFailed, DisallowedSourceError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{item_id}/approve", response_model=QueueItemResponse)
def approve_draft(
    item_id: str,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    service: Annotated[QueueService, Depends(_get_queue_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
    payload: Annotated[ApproveDraftRequest | None, Body()] = None,
) -> QueueItemResponse:
    """Approve a single reply draft (flagged drafts require override=true)."""
    req = payload or ApproveDraftRequest()
    try:
        item = service.approve_draft(item_id, override=req.override)
        tracer.record(
            "response.draft.approve",
            status=item.draft.status.value,
            actor_role=user.role.value,
            ids={"question_id": item.question.id, "draft_id": item.draft.id},
            counts={"version": item.draft.version, "override": int(req.override)},
        )
        return _to_response(item)
    except ItemNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OverrideRequiredError, IllegalStateTransitionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{item_id}/reject", response_model=QueueItemResponse)
def reject_draft(
    item_id: str,
    user: Annotated[AuthUser, Depends(require_reviewer_or_admin)],
    service: Annotated[QueueService, Depends(_get_queue_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
) -> QueueItemResponse:
    """Reject a single reply draft without affecting the rest of the queue."""
    try:
        item = service.reject_draft(item_id)
        tracer.record(
            "response.draft.reject",
            status=item.draft.status.value,
            actor_role=user.role.value,
            ids={"question_id": item.question.id, "draft_id": item.draft.id},
            counts={"version": item.draft.version},
        )
        return _to_response(item)
    except ItemNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IllegalStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@questions_router.get("/frequency", response_model=QuestionFrequencyResponse)
def get_question_frequency(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
    window_days: Annotated[int, Query(ge=1, le=90)] = FREQ_WINDOW_DAYS,
    threshold: Annotated[int, Query(ge=1, le=100)] = FREQ_THRESHOLD,
) -> QuestionFrequencyResponse:
    """Return rolling 7-day factual question counts and threshold hits (D5, D16)."""
    tracker = FrequencyTracker(
        FrequencyRepository(session),
        clock=getattr(request.app.state, "clock", None),
    )
    summary = tracker.summary(window_days=window_days, threshold=threshold)
    return QuestionFrequencyResponse(
        window_days=summary.window_days,
        threshold=summary.threshold,
        as_of=summary.as_of,
        counts=[QuestionFrequencyItemResponse(**c.model_dump()) for c in summary.counts],
        threshold_hits=[
            QuestionFrequencyItemResponse(**h.model_dump()) for h in summary.threshold_hits
        ],
    )
