"""Canonical Explainers API router (Phase 5)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from groww_ops.api.schemas import (
    CanonicalExplainerResponse,
    ExplainerEvidenceResponse,
    ExplainersListResponse,
)
from groww_ops.bridge.canonical_service import (
    CanonicalExplainerView,
    CanonicalService,
    ExplainerNotFoundError,
)
from groww_ops.domain.states import ExplainerStatus
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository

router = APIRouter(prefix="/api/explainers", tags=["explainers"])


def _get_db_session(request: Request):
    session_factory = request.app.state.session_factory
    bind = session_factory.kw.get("bind")
    if bind is not None:
        Base.metadata.create_all(bind=bind, checkfirst=True)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _get_canonical_service(
    request: Request,
    session: Annotated[Session, Depends(_get_db_session)],
) -> CanonicalService:
    return CanonicalService(
        ExplainerRepository(session),
        weekly_repo=WeeklyRepository(session),
        clock=getattr(request.app.state, "clock", None),
    )


def _view_to_response(view: CanonicalExplainerView) -> CanonicalExplainerResponse:
    exp = view.explainer
    return CanonicalExplainerResponse(
        id=exp.id,
        run_id=exp.run_id,
        topic=exp.topic,
        origin_theme=view.origin_theme,
        week_label=view.week_label,
        entities=exp.entities,
        bullets=exp.bullets,
        source_ids=exp.source_ids,
        source_urls=view.source_urls,
        evidence=[ExplainerEvidenceResponse(**ev.model_dump()) for ev in exp.evidence],
        status=exp.status,
        approved_at=exp.approved_at,
        reuse_count=exp.reuse_count,
    )


@router.get("", response_model=ExplainersListResponse)
def list_explainers(
    service: Annotated[CanonicalService, Depends(_get_canonical_service)],
    status_filter: Annotated[ExplainerStatus | None, Query(alias="status")] = None,
) -> ExplainersListResponse:
    """List canonical explainers with official links, origin theme, approval time, reuse count."""
    views = service.list_explainers(status=status_filter)
    active_count = sum(1 for v in views if v.explainer.status == ExplainerStatus.ACTIVE)
    return ExplainersListResponse(
        total=len(views),
        active_count=active_count,
        explainers=[_view_to_response(v) for v in views],
    )


@router.get("/{explainer_id}", response_model=CanonicalExplainerResponse)
def get_explainer(
    explainer_id: str,
    service: Annotated[CanonicalService, Depends(_get_canonical_service)],
) -> CanonicalExplainerResponse:
    """Return a single CanonicalExplainer by id."""
    try:
        return _view_to_response(service.get_explainer(explainer_id))
    except ExplainerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
