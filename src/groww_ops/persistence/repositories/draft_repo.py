"""Repository for reply drafts and version history (Phase 3)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import DraftVersion, ReplyDraft, RetrievalMode
from groww_ops.domain.states import DraftStatus
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import DraftVersionORM, ReplyDraftORM


class DraftRepository(PIIGuardedMixin):
    """Persists ReplyDraft and DraftVersion records with PII pre-write enforcement."""

    pii_loop = "response_drafts"

    def __init__(self, session: Session) -> None:
        self._session = session

    def _to_domain(self, row: ReplyDraftORM) -> ReplyDraft:
        return ReplyDraft(
            id=row.id,
            question_id=row.question_id,
            status=DraftStatus(row.status),
            version=row.version,
            draft_text=row.draft_text,
            source_id=row.source_id,
            citation_url=row.citation_url,
            footer=row.footer,
            routing_note=row.routing_note,
            compliance_verdict=row.compliance_verdict,
            reviewer_flags=json.loads(row.reviewer_flags_json or "[]"),
            evidence_chunk_ids=json.loads(row.evidence_chunk_ids_json or "[]"),
            attempted_docs=json.loads(row.attempted_docs_json or "[]"),
            retrieval_mode=RetrievalMode(row.retrieval_mode),
            canonical_explainer_id=row.canonical_explainer_id,
        )

    def _version_to_domain(self, row: DraftVersionORM) -> DraftVersion:
        return DraftVersion(
            id=row.id,
            draft_id=row.draft_id,
            version=row.version,
            text=row.text,
            edited_by=row.edited_by,
            edited_at=row.edited_at,
        )

    def save(self, draft: ReplyDraft, *, commit: bool = True) -> None:
        """Insert or update a ReplyDraft row."""
        self.assert_no_pii(draft)
        existing = self._session.get(ReplyDraftORM, draft.id)
        if existing is None:
            self._session.add(
                ReplyDraftORM(
                    id=draft.id,
                    question_id=draft.question_id,
                    status=draft.status.value,
                    version=draft.version,
                    draft_text=draft.draft_text,
                    source_id=draft.source_id,
                    citation_url=draft.citation_url,
                    footer=draft.footer,
                    routing_note=draft.routing_note,
                    compliance_verdict=draft.compliance_verdict,
                    reviewer_flags_json=json.dumps(draft.reviewer_flags),
                    evidence_chunk_ids_json=json.dumps(draft.evidence_chunk_ids),
                    attempted_docs_json=json.dumps(draft.attempted_docs),
                    retrieval_mode=draft.retrieval_mode.value,
                    canonical_explainer_id=draft.canonical_explainer_id,
                )
            )
        else:
            existing.status = draft.status.value
            existing.version = draft.version
            existing.draft_text = draft.draft_text
            existing.source_id = draft.source_id
            existing.citation_url = draft.citation_url
            existing.footer = draft.footer
            existing.routing_note = draft.routing_note
            existing.compliance_verdict = draft.compliance_verdict
            existing.reviewer_flags_json = json.dumps(draft.reviewer_flags)
            existing.evidence_chunk_ids_json = json.dumps(draft.evidence_chunk_ids)
            existing.attempted_docs_json = json.dumps(draft.attempted_docs)
            existing.retrieval_mode = draft.retrieval_mode.value
            existing.canonical_explainer_id = draft.canonical_explainer_id
        if commit:
            self._session.commit()

    def get(self, draft_id: str) -> ReplyDraft | None:
        """Return ReplyDraft by draft id or None."""
        row = self._session.get(ReplyDraftORM, draft_id)
        return self._to_domain(row) if row is not None else None

    def get_by_question(self, question_id: str) -> ReplyDraft | None:
        """Return ReplyDraft for a given question_id or None."""
        stmt = select(ReplyDraftORM).where(ReplyDraftORM.question_id == question_id)
        row = self._session.execute(stmt).scalar_one_or_none()
        return self._to_domain(row) if row is not None else None

    def list_all(self) -> list[ReplyDraft]:
        """Return all drafts."""
        stmt = select(ReplyDraftORM).order_by(ReplyDraftORM.id.asc())
        return [self._to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def add_version(self, entry: DraftVersion, *, commit: bool = True) -> None:
        """Append an immutable DraftVersion row."""
        self.assert_no_pii(entry)
        self._session.add(
            DraftVersionORM(
                id=entry.id,
                draft_id=entry.draft_id,
                version=entry.version,
                text=entry.text,
                edited_by=entry.edited_by,
                edited_at=entry.edited_at,
            )
        )
        if commit:
            self._session.commit()

    def list_versions(self, draft_id: str) -> list[DraftVersion]:
        """Return ordered version history for a draft."""
        stmt = (
            select(DraftVersionORM)
            .where(DraftVersionORM.draft_id == draft_id)
            .order_by(DraftVersionORM.version.asc())
        )
        return [self._version_to_domain(r) for r in self._session.execute(stmt).scalars().all()]
