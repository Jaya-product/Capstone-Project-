"""Weekly Loop and Review Trace API routers (Phase 4)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from groww_ops.api.auth import AuthUser
from groww_ops.api.deps import get_db_session, get_tracer, require_cron_or_admin
from groww_ops.api.schemas import (
    CanonicalExplainerResponse,
    ExplainerEvidenceResponse,
    ReviewTraceResponse,
    ThemeTrendResponse,
    WeeklyBatchStatsResponse,
    WeeklyPulseResponse,
    WeeklyRunDetailResponse,
    WeeklyRunResponse,
    WeeklyRunsListResponse,
    WeeklyRunTriggerRequest,
    WeeklyRunTriggerResponse,
    WeeklyThemeResponse,
)
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.services.weekly_service import (
    InvalidWeekError,
    RunAlreadyInProgressError,
    RunNotFoundError,
    WeeklyRunBundle,
    WeeklyService,
)

router = APIRouter(prefix="/api/weekly", tags=["weekly"])
reviews_router = APIRouter(prefix="/api/reviews", tags=["reviews"])


def _get_weekly_service(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> WeeklyService:
    return WeeklyService(
        session,
        llm=getattr(request.app.state, "llm", None),
        embedder=getattr(request.app.state, "embedder", None),
        clock=getattr(request.app.state, "clock", None),
        csv_path=getattr(request.app.state, "reviews_csv_path", None),
        settings=getattr(request.app.state, "settings", None),
    )


def _bundle_to_response(bundle: WeeklyRunBundle) -> WeeklyRunDetailResponse:
    explainer_resp: CanonicalExplainerResponse | None = None
    if bundle.explainer is not None:
        explainer_resp = CanonicalExplainerResponse(
            id=bundle.explainer.id,
            run_id=bundle.explainer.run_id,
            topic=bundle.explainer.topic,
            origin_theme=bundle.explainer.topic,
            week_label=bundle.run.week_label,
            entities=bundle.explainer.entities,
            bullets=bundle.explainer.bullets,
            source_ids=bundle.explainer.source_ids,
            source_urls=bundle.explainer_source_urls,
            evidence=[
                ExplainerEvidenceResponse(**ev.model_dump()) for ev in bundle.explainer.evidence
            ],
            status=bundle.explainer.status,
            approved_at=bundle.explainer.approved_at,
            reuse_count=bundle.explainer.reuse_count,
        )

    return WeeklyRunDetailResponse(
        run=WeeklyRunResponse(**bundle.run.model_dump()),
        batch_stats=(
            WeeklyBatchStatsResponse(**bundle.batch_stats.model_dump())
            if bundle.batch_stats is not None
            else None
        ),
        themes=[WeeklyThemeResponse(**t.model_dump()) for t in bundle.themes],
        trends=[ThemeTrendResponse(**tr.model_dump()) for tr in bundle.trends],
        pulse=(
            WeeklyPulseResponse(**bundle.pulse.model_dump())
            if bundle.pulse is not None
            else None
        ),
        explainer=explainer_resp,
    )


@router.post(
    "/run",
    response_model=WeeklyRunTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_weekly_run(
    request: Request,
    background_tasks: BackgroundTasks,
    actor: Annotated[AuthUser, Depends(require_cron_or_admin)],
    service: Annotated[WeeklyService, Depends(_get_weekly_service)],
    tracer: Annotated[TraceRecorder, Depends(get_tracer)],
    payload: Annotated[WeeklyRunTriggerRequest | None, Body()] = None,
) -> WeeklyRunTriggerResponse:
    """Trigger an autonomous Weekly Loop run with a run lock; returns 202 + run_id."""
    req = payload or WeeklyRunTriggerRequest()
    try:
        pending = service.create_pending_run(req.week_label)
    except InvalidWeekError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RunAlreadyInProgressError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    tracer.record(
        "weekly.run.triggered",
        status=pending.status.value,
        actor_role=actor.role.value,
        ids={"run_id": pending.id, "week_label": pending.week_label},
    )

    background_tasks.add_task(
        WeeklyService.execute_run_background,
        request.app.state.session_factory,
        pending.id,
        seed=req.seed,
        llm=getattr(request.app.state, "llm", None),
        embedder=getattr(request.app.state, "embedder", None),
        clock=getattr(request.app.state, "clock", None),
        csv_path=getattr(request.app.state, "reviews_csv_path", None),
        settings=getattr(request.app.state, "settings", None),
        tracer=tracer,
    )
    return WeeklyRunTriggerResponse(
        run_id=pending.id,
        week_label=pending.week_label,
        status=pending.status,
    )


@router.get("/runs", response_model=WeeklyRunsListResponse)
def list_weekly_runs(
    service: Annotated[WeeklyService, Depends(_get_weekly_service)],
) -> WeeklyRunsListResponse:
    """List weekly runs and available CSV batch labels (W01-W12)."""
    runs = service.list_runs()
    weeks = service.get_available_weeks()
    return WeeklyRunsListResponse(
        total=len(runs),
        available_weeks=weeks,
        runs=[WeeklyRunResponse(**r.model_dump()) for r in runs],
    )


@router.get("/latest", response_model=WeeklyRunDetailResponse)
def get_latest_weekly_run(
    service: Annotated[WeeklyService, Depends(_get_weekly_service)],
) -> WeeklyRunDetailResponse:
    """Return the most recent WeeklyRun with themes, pulse, and explainer."""
    try:
        return _bundle_to_response(service.get_latest_run())
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/runs/{run_id}", response_model=WeeklyRunDetailResponse)
def get_weekly_run(
    run_id: str,
    service: Annotated[WeeklyService, Depends(_get_weekly_service)],
) -> WeeklyRunDetailResponse:
    """Return details for a specific WeeklyRun by run_id."""
    try:
        return _bundle_to_response(service.get_run(run_id))
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@reviews_router.get("/{review_id}", response_model=ReviewTraceResponse)
def get_review_trace(
    review_id: str,
    service: Annotated[WeeklyService, Depends(_get_weekly_service)],
) -> ReviewTraceResponse:
    """Return sanitized Play Store review trace for clickable quote provenance."""
    try:
        trace = service.get_review_trace(review_id)
        return ReviewTraceResponse(**trace.model_dump())
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
