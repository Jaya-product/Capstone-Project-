"""Admin-only operations router: corpus refresh, trace export, and timeout recovery."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from groww_ops.api.auth import AuthUser
from groww_ops.api.deps import get_db_session, get_settings_dep, get_tracer, require_admin
from groww_ops.api.schemas import (
    CorpusRefreshRequest,
    CorpusRefreshResponse,
    RefreshAlertResponse,
    TimeoutRecoveryResponse,
    TraceEventResponse,
    TraceExportResponse,
)
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.services.queue_service import QueueService
from groww_ops.services.sources_service import SourcesService

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.post("/corpus/refresh", response_model=CorpusRefreshResponse)
def admin_refresh_corpus(
    request: Request,
    admin: Annotated[AuthUser, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
    payload: Annotated[CorpusRefreshRequest | None, Body()] = None,
) -> CorpusRefreshResponse:
    """Admin-only corpus freshness refresh flagging stale explainers on hash change."""
    clock = getattr(request.app.state, "clock", None)
    embedder = getattr(request.app.state, "embedder", None) or LocalHashingEmbedder()
    http_get = getattr(request.app.state, "refresh_http_get", None)

    sources_service = SourcesService(
        SourceRepository(session),
        CorpusRepository(session),
        embedder=embedder,
        clock=clock,
    )
    sources_service.ensure_indexed()
    canonical_service = CanonicalService(
        ExplainerRepository(session),
        clock=clock,
    )
    report = sources_service.refresh_sources(
        http_get=http_get,
        source_ids=payload.source_ids if payload is not None else None,
        on_source_changed=lambda sid: canonical_service.mark_stale_for_source(sid),
    )
    tracer.record(
        "admin.corpus.refresh",
        status="OK",
        actor_role=admin.role.value,
        counts={
            "checked": report.checked_count,
            "unchanged": report.unchanged_count,
            "updated": report.updated_count,
            "failed": report.failed_count,
            "stale_explainers": len(report.stale_explainer_ids),
        },
    )
    return CorpusRefreshResponse(
        checked_count=report.checked_count,
        unchanged_count=report.unchanged_count,
        updated_count=report.updated_count,
        failed_count=report.failed_count,
        stale_explainer_ids=report.stale_explainer_ids,
        alerts=[
            RefreshAlertResponse(source_id=a.source_id, url=a.url, reason=a.reason)
            for a in report.alerts
        ],
    )


@router.get("/traces", response_model=TraceExportResponse)
def admin_export_traces(
    _admin: Annotated[AuthUser, Depends(require_admin)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> TraceExportResponse:
    """Admin-only ID-and-count trace export (zero user/review free text)."""
    events = tracer.list_events(limit=limit)
    return TraceExportResponse(
        total=len(events),
        events=[TraceEventResponse(**ev.model_dump()) for ev in events],
    )


@router.post("/queue/recover-timeouts", response_model=TimeoutRecoveryResponse)
def admin_recover_queue_timeouts(
    request: Request,
    admin: Annotated[AuthUser, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
    timeout_seconds: Annotated[int | None, Query(ge=1, le=86400)] = None,
) -> TimeoutRecoveryResponse:
    """Admin-only recovery transitioning timed-out PROCESSING queue items to ERROR."""
    effective_timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else settings.QUEUE_PROCESSING_TIMEOUT_SECONDS
    )
    service = QueueService(
        session,
        llm=getattr(request.app.state, "llm", None),
        embedder=getattr(request.app.state, "embedder", None),
        clock=getattr(request.app.state, "clock", None),
        settings=settings,
    )
    recovered_ids = service.recover_stale_processing(timeout_seconds=effective_timeout)
    tracer.record(
        "admin.queue.recover_timeouts",
        status="OK",
        actor_role=admin.role.value,
        counts={"recovered": len(recovered_ids), "timeout_seconds": effective_timeout},
    )
    return TimeoutRecoveryResponse(
        recovered_count=len(recovered_ids),
        recovered_question_ids=recovered_ids,
        timeout_seconds=effective_timeout,
    )
