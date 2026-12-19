"""Canonical Explainer lifecycle service: promote, supersede, stale, and reuse count."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from groww_ops.domain.errors import GrowwOpsError
from groww_ops.domain.models import CanonicalExplainer
from groww_ops.domain.ports import ClockPort
from groww_ops.domain.states import ExplainerStatus, validate_explainer_transition
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository


class ExplainerNotFoundError(GrowwOpsError):
    """Raised when a requested CanonicalExplainer ID does not exist."""


class CanonicalExplainerView(BaseModel):
    """CanonicalExplainer enriched with allowlisted URLs and origin week metadata."""

    explainer: CanonicalExplainer
    origin_theme: str
    week_label: str | None = None
    source_urls: list[str] = Field(default_factory=list)


class CanonicalService:
    """Manages CanonicalExplainer promotion, supersession, staleness, and reuse metrics."""

    def __init__(
        self,
        explainer_repo: ExplainerRepository,
        *,
        weekly_repo: WeeklyRepository | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
    ) -> None:
        self._explainer_repo = explainer_repo
        self._weekly_repo = weekly_repo
        self._allowlist = allowlist
        self._clock = clock

    def _now(self) -> datetime:
        now = self._clock.now() if self._clock is not None else datetime.now(UTC)
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def promote(self, explainer_id: str, *, commit: bool = True) -> CanonicalExplainer:
        """Activate a STAGED explainer and supersede any prior ACTIVE explainer for that topic."""
        target = self._explainer_repo.get(explainer_id)
        if target is None:
            raise ExplainerNotFoundError(f"CanonicalExplainer '{explainer_id}' not found")

        next_status = validate_explainer_transition(target.status, ExplainerStatus.ACTIVE)

        norm_topic = target.topic.strip().lower()
        for existing in self._explainer_repo.list_active():
            if existing.id == target.id:
                continue
            if existing.topic.strip().lower() == norm_topic:
                superseded_status = validate_explainer_transition(
                    existing.status, ExplainerStatus.SUPERSEDED
                )
                self._explainer_repo.save(
                    existing.model_copy(update={"status": superseded_status}),
                    commit=False,
                )

        promoted = target.model_copy(
            update={
                "status": next_status,
                "approved_at": self._now(),
            }
        )
        self._explainer_repo.save(promoted, commit=commit)
        return promoted

    def mark_stale_for_source(self, source_id: str, *, commit: bool = True) -> list[str]:
        """Transition all ACTIVE explainers citing `source_id` to STALE."""
        stale_ids: list[str] = []
        for active in self._explainer_repo.list_active():
            if source_id not in active.source_ids:
                continue
            stale_status = validate_explainer_transition(active.status, ExplainerStatus.STALE)
            self._explainer_repo.save(
                active.model_copy(update={"status": stale_status}),
                commit=False,
            )
            stale_ids.append(active.id)

        if commit and stale_ids:
            # Flush pending stale updates through repository save on last item or session commit.
            self._explainer_repo._session.commit()
        return stale_ids

    def increment_reuse(self, explainer_id: str, *, commit: bool = True) -> CanonicalExplainer:
        """Increment reuse_count by 1 when Tier 1 serves a staged Response Loop draft."""
        explainer = self._explainer_repo.get(explainer_id)
        if explainer is None:
            raise ExplainerNotFoundError(f"CanonicalExplainer '{explainer_id}' not found")
        updated = explainer.model_copy(update={"reuse_count": explainer.reuse_count + 1})
        self._explainer_repo.save(updated, commit=commit)
        return updated

    def get_explainer(self, explainer_id: str) -> CanonicalExplainerView:
        """Return a single CanonicalExplainerView or raise ExplainerNotFoundError."""
        exp = self._explainer_repo.get(explainer_id)
        if exp is None:
            raise ExplainerNotFoundError(f"CanonicalExplainer '{explainer_id}' not found")
        return self._to_view(exp)

    def list_explainers(
        self,
        *,
        status: ExplainerStatus | None = None,
    ) -> list[CanonicalExplainerView]:
        """List explainers (optionally filtered by status), ordered ACTIVE-first then newest."""
        if status is not None:
            items = self._explainer_repo.list_by_status(status)
        else:
            items = self._explainer_repo.list_all()
            priority = {
                ExplainerStatus.ACTIVE: 0,
                ExplainerStatus.STAGED: 1,
                ExplainerStatus.STALE: 2,
                ExplainerStatus.SUPERSEDED: 3,
            }
            items.sort(
                key=lambda e: (
                    priority.get(e.status, 9),
                    -(e.approved_at.timestamp() if e.approved_at else 0.0),
                    e.id,
                )
            )
        return [self._to_view(exp) for exp in items]

    def _to_view(self, exp: CanonicalExplainer) -> CanonicalExplainerView:
        registry = self._allowlist or AllowlistRegistry.from_manifest()
        urls = [registry.resolve_url(sid) for sid in exp.source_ids]
        week_label: str | None = None
        if self._weekly_repo is not None:
            run = self._weekly_repo.get(exp.run_id)
            if run is not None:
                week_label = run.week_label
        return CanonicalExplainerView(
            explainer=exp,
            origin_theme=exp.topic,
            week_label=week_label,
            source_urls=urls,
        )
