"""Sources API router (registry view + claim-level provenance)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from groww_ops.api.schemas import (
    ClaimEvidenceResponse,
    ClaimProvenanceResponse,
    SourceItemResponse,
    SourcesListResponse,
)
from groww_ops.domain.models import SourceCategory
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.draft_repo import DraftRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.services.sources_service import SourcesService

router = APIRouter(prefix="/api/sources", tags=["sources"])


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


@router.get("", response_model=SourcesListResponse)
def list_official_sources(
    request: Request,
    session: Annotated[Session, Depends(_get_db_session)],
    category: Annotated[SourceCategory | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> SourcesListResponse:
    """Return all allowlisted official sources with freshness and chunk counts."""
    service = SourcesService(
        SourceRepository(session),
        CorpusRepository(session),
        clock=getattr(request.app.state, "clock", None),
    )
    items = service.list_sources(category=category, query=q)
    return SourcesListResponse(
        total=len(items),
        sources=[SourceItemResponse(**item.model_dump()) for item in items],
    )


@router.get("/claims/{draft_id}", response_model=ClaimProvenanceResponse)
def get_claim_provenance(
    draft_id: str,
    request: Request,
    session: Annotated[Session, Depends(_get_db_session)],
) -> ClaimProvenanceResponse:
    """Return claim-level official evidence chunks and URL provenance for a reply draft."""
    service = SourcesService(
        SourceRepository(session),
        CorpusRepository(session),
        clock=getattr(request.app.state, "clock", None),
    )
    provenance = service.get_claim_provenance(
        draft_id,
        draft_repo=DraftRepository(session),
    )
    if provenance is None:
        raise HTTPException(status_code=404, detail=f"Draft '{draft_id}' not found")
    return ClaimProvenanceResponse(
        draft_id=provenance.draft_id,
        question_id=provenance.question_id,
        draft_text=provenance.draft_text,
        source_id=provenance.source_id,
        source_title=provenance.source_title,
        citation_url=provenance.citation_url,
        category=provenance.category,
        last_checked_at=provenance.last_checked_at,
        retrieval_mode=provenance.retrieval_mode,
        attempted_docs=provenance.attempted_docs,
        evidence=[ClaimEvidenceResponse(**ev.model_dump()) for ev in provenance.evidence],
    )
