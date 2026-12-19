"""Application service for the Weekly Loop, run locks, and review traces (Phase 4)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from groww_ops.agents.llm import build_llm
from groww_ops.bridge.frequency import FrequencyTracker
from groww_ops.config import (
    FREQ_THRESHOLD,
    FREQ_WINDOW_DAYS,
    MIN_REVIEW_CHARS,
    Settings,
    get_settings,
)
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.domain.errors import GrowwOpsError
from groww_ops.domain.models import (
    ApprovalAction,
    CanonicalExplainer,
    Review,
    Theme,
    ThemeTrend,
    WeeklyPulse,
    WeeklyRun,
)
from groww_ops.domain.ports import ClockPort, EmbedderPort, LLMPort
from groww_ops.domain.states import WeeklyRunStatus, validate_weekly_run_transition
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.observability.tracing import TraceRecorder
from groww_ops.persistence.db import try_acquire_pg_advisory_xact_lock
from groww_ops.persistence.repositories.approval_repo import ApprovalRepository
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.explainer_repo import ExplainerRepository
from groww_ops.persistence.repositories.frequency_repo import FrequencyRepository
from groww_ops.persistence.repositories.review_repo import ReviewRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository
from groww_ops.pipelines.weekly_graph import WeeklyGraph
from groww_ops.reviews.loader import available_weeks, compute_file_hash, default_reviews_csv_path
from groww_ops.services.sources_service import SourcesService

_PROCESS_RUN_LOCK = threading.Lock()


class RunNotFoundError(GrowwOpsError):
    """Raised when a requested WeeklyRun or Review ID does not exist."""


class RunAlreadyInProgressError(GrowwOpsError):
    """Raised when a WeeklyRun is triggered while another run holds the run lock."""


class InvalidWeekError(GrowwOpsError):
    """Raised when an invalid week_label is requested."""


class WeeklyBatchStats(BaseModel):
    """Aggregate, text-free batch statistics for a WeeklyRun."""

    week_label: str
    total_reviews: int = 0
    clusterable_reviews: int = 0
    short_excluded_count: int = 0
    redacted_count: int = 0


class WeeklyRunBundle(BaseModel):
    """Full aggregated WeeklyRun payload returned by WeeklyService."""

    run: WeeklyRun
    batch_stats: WeeklyBatchStats | None = None
    themes: list[Theme] = Field(default_factory=list)
    trends: list[ThemeTrend] = Field(default_factory=list)
    pulse: WeeklyPulse | None = None
    explainer: CanonicalExplainer | None = None
    explainer_source_urls: list[str] = Field(default_factory=list)
    approval_actions: list[ApprovalAction] = Field(default_factory=list)


class ReviewTrace(BaseModel):
    """Sanitized Play Store review trace returned by GET /api/reviews/{review_id}."""

    review_id: str
    batch_id: str
    week_label: str | None = None
    rating: int
    sanitized_text: str
    review_date: str
    quote_eligible: bool


class WeeklyService:
    """Coordinates autonomous weekly runs, run locks, persistence, and quote traces."""

    def __init__(
        self,
        session: Session,
        *,
        llm: LLMPort | None = None,
        embedder: EmbedderPort | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
        settings: Settings | None = None,
        csv_path: Path | str | None = None,
        tracer: TraceRecorder | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._clock = clock
        self._allowlist = allowlist or AllowlistRegistry.from_manifest()
        self._embedder = embedder or LocalHashingEmbedder()
        self._llm = llm or build_llm(self._settings)
        self._csv_path = Path(csv_path) if csv_path is not None else default_reviews_csv_path()
        self._tracer = tracer

        self._source_repo = SourceRepository(session)
        self._corpus_repo = CorpusRepository(session)
        self._review_repo = ReviewRepository(session)
        self._weekly_repo = WeeklyRepository(session)
        self._explainer_repo = ExplainerRepository(session)
        self._frequency_repo = FrequencyRepository(session)
        self._approval_repo = ApprovalRepository(session)

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(UTC)

    def create_pending_run(self, week_label: str | None = None) -> WeeklyRun:
        """Acquire the weekly run lock and create a PENDING WeeklyRun record."""
        weeks = available_weeks(self._csv_path)
        resolved_week = (week_label or (weeks[-1] if weeks else "W12")).strip().upper()
        if resolved_week not in weeks:
            raise InvalidWeekError(
                f"Unknown week_label '{resolved_week}'. Available: {', '.join(weeks)}"
            )

        if not _PROCESS_RUN_LOCK.acquire(blocking=False):
            raise RunAlreadyInProgressError("Another weekly run is currently executing.")

        try:
            if not try_acquire_pg_advisory_xact_lock(self._session, 7001001):
                raise RunAlreadyInProgressError(
                    "Another worker holds the PostgreSQL weekly run advisory lock."
                )
            active = self._weekly_repo.get_active_running()
            if active is not None:
                _PROCESS_RUN_LOCK.release()
                raise RunAlreadyInProgressError(
                    f"Weekly run '{active.id}' ({active.week_label}) is already {active.status}."
                )

            run = WeeklyRun(
                id=generate_safe_id("WR"),
                week_label=resolved_week,
                status=WeeklyRunStatus.PENDING,
                triggered_at=self._now(),
            )
            self._weekly_repo.save(run)
            return run
        except Exception:
            if _PROCESS_RUN_LOCK.locked():
                _PROCESS_RUN_LOCK.release()
            raise

    def execute_run(self, run_id: str, *, seed: int = 42) -> WeeklyRunBundle:
        """Execute a previously staged PENDING run through WeeklyGraph to AWAITING_APPROVAL."""
        try:
            run = self._weekly_repo.get(run_id)
            if run is None:
                raise RunNotFoundError(f"WeeklyRun '{run_id}' not found")

            if run.status == WeeklyRunStatus.PENDING:
                run = run.model_copy(
                    update={
                        "status": validate_weekly_run_transition(
                            run.status, WeeklyRunStatus.RUNNING
                        )
                    }
                )
                self._weekly_repo.save(run)

            # Ensure official corpus is indexed so ExplainerAgent has verified official docs.
            sources_service = SourcesService(
                self._source_repo,
                self._corpus_repo,
                embedder=self._embedder,
                allowlist=self._allowlist,
                clock=self._clock,
            )
            sources_service.ensure_indexed()
            sources = self._source_repo.list_all()
            chunks = self._corpus_repo.list_chunks()

            file_hash = compute_file_hash(self._csv_path)
            existing_batch = self._review_repo.get_batch_by_hash(run.week_label, file_hash)
            existing_reviews: list[Review] | None = None
            batch_id: str | None = None
            if existing_batch is not None:
                batch_id = existing_batch.id
                existing_reviews = self._review_repo.list_by_batch(existing_batch.id)

            prev_themes = self._weekly_repo.get_previous_week_themes(
                run.week_label, exclude_run_id=run.id
            )
            freq_tracker = FrequencyTracker(self._frequency_repo, clock=self._clock)

            graph = WeeklyGraph(
                embedder=self._embedder,
                llm=self._llm,
                allowlist=self._allowlist,
                sources=sources,
                chunks=chunks,
                clock=self._clock,
                seed=seed,
                csv_path=self._csv_path,
                frequency_at_threshold=lambda: freq_tracker.at_threshold(
                    window_days=FREQ_WINDOW_DAYS,
                    threshold=FREQ_THRESHOLD,
                ),
                doc_id=self._settings.GOOGLE_DOC_ID,
                gmail_user_id=self._settings.GMAIL_USER_ID,
            )
            result = graph.run(
                run.week_label,
                run_id=run.id,
                batch_id=batch_id,
                triggered_at=run.triggered_at,
                existing_reviews=existing_reviews,
                existing_file_hash=file_hash,
                previous_themes=prev_themes,
            )

            if existing_batch is None:
                self._review_repo.save_batch(
                    run.week_label,
                    result.file_hash,
                    result.reviews,
                    batch_id=result.batch_id,
                    loaded_at=self._now(),
                    commit=False,
                )

            self._weekly_repo.save(result.run, commit=False)
            self._weekly_repo.save_themes(result.themes, commit=False)
            if result.trends:
                self._weekly_repo.save_trends(result.trends, commit=False)
            self._weekly_repo.save_pulse(result.pulse, commit=False)
            if result.explainer is not None:
                self._explainer_repo.save(result.explainer, commit=False)
            self._approval_repo.supersede_pending_for_week(
                run.week_label,
                exclude_run_id=result.run.id,
                decided_at=self._now(),
                commit=False,
            )
            if result.approval_actions:
                self._approval_repo.save_many(result.approval_actions, commit=False)
            self._session.commit()

            if self._tracer is not None:
                self._tracer.record(
                    "weekly.run.completed",
                    status=result.run.status.value,
                    ids={"run_id": result.run.id, "week_label": result.run.week_label},
                    counts={
                        "total_reviews": result.total_reviews,
                        "clusterable_reviews": result.clusterable_count,
                        "themes": len(result.themes),
                        "approval_actions": len(result.approval_actions),
                        "surfaced_questions": len(result.pulse.surfaced_questions),
                    },
                )

            return self.get_run(result.run.id)
        except Exception as exc:
            self._session.rollback()
            run = self._weekly_repo.get(run_id)
            if run is not None and run.status == WeeklyRunStatus.RUNNING:
                failed = run.model_copy(
                    update={
                        "status": validate_weekly_run_transition(
                            run.status, WeeklyRunStatus.FAILED
                        ),
                        "completed_at": self._now(),
                        "error": str(exc)[:400],
                    }
                )
                self._weekly_repo.save(failed)
            if self._tracer is not None:
                self._tracer.record(
                    "weekly.run.failed",
                    status="FAILED",
                    ids={"run_id": run_id},
                )
            raise
        finally:
            if _PROCESS_RUN_LOCK.locked():
                _PROCESS_RUN_LOCK.release()

    def run_week_sync(self, week_label: str | None = None, *, seed: int = 42) -> WeeklyRunBundle:
        """Convenience synchronous trigger+execute for tests and CLI."""
        pending = self.create_pending_run(week_label)
        return self.execute_run(pending.id, seed=seed)

    @staticmethod
    def execute_run_background(
        session_factory: sessionmaker[Session],
        run_id: str,
        *,
        seed: int = 42,
        llm: LLMPort | None = None,
        embedder: EmbedderPort | None = None,
        allowlist: AllowlistRegistry | None = None,
        clock: ClockPort | None = None,
        csv_path: Path | str | None = None,
        settings: Settings | None = None,
        tracer: TraceRecorder | None = None,
    ) -> None:
        """BackgroundTasks entrypoint running execute_run on an isolated DB session."""
        with session_factory() as session:
            svc = WeeklyService(
                session,
                llm=llm,
                embedder=embedder,
                allowlist=allowlist,
                clock=clock,
                csv_path=csv_path,
                settings=settings,
                tracer=tracer,
            )
            svc.execute_run(run_id, seed=seed)

    def _build_bundle(self, run: WeeklyRun) -> WeeklyRunBundle:
        themes = self._weekly_repo.list_themes(run.id)
        trends = self._weekly_repo.list_trends(run.id)
        pulse = self._weekly_repo.get_pulse_by_run(run.id)
        explainer = self._explainer_repo.get_by_run(run.id)
        source_urls: list[str] = []
        if explainer is not None:
            for sid in explainer.source_ids:
                source_urls.append(self._allowlist.resolve_url(sid))

        batch = self._review_repo.get_latest_batch_for_week(run.week_label)
        batch_stats: WeeklyBatchStats | None = None
        if batch is not None:
            reviews = self._review_repo.list_by_batch(batch.id)
            short_excl = sum(
                1 for r in reviews if len(r.sanitized_text.strip()) < MIN_REVIEW_CHARS
            )
            redacted = sum(1 for r in reviews if not r.quote_eligible)
            batch_stats = WeeklyBatchStats(
                week_label=run.week_label,
                total_reviews=len(reviews),
                clusterable_reviews=len(reviews) - short_excl,
                short_excluded_count=short_excl,
                redacted_count=redacted,
            )

        return WeeklyRunBundle(
            run=run,
            batch_stats=batch_stats,
            themes=themes,
            trends=trends,
            pulse=pulse,
            explainer=explainer,
            explainer_source_urls=source_urls,
            approval_actions=self._approval_repo.list_by_run(run.id),
        )

    def get_run(self, run_id: str) -> WeeklyRunBundle:
        """Fetch a WeeklyRun with themes, trends, pulse, and explainer."""
        run = self._weekly_repo.get(run_id)
        if run is None:
            raise RunNotFoundError(f"WeeklyRun '{run_id}' not found")
        return self._build_bundle(run)

    def get_latest_run(self) -> WeeklyRunBundle:
        """Fetch the latest WeeklyRun bundle or raise RunNotFoundError."""
        run = self._weekly_repo.get_latest()
        if run is None:
            raise RunNotFoundError("No weekly runs have been executed yet.")
        return self._build_bundle(run)

    def list_runs(self) -> list[WeeklyRun]:
        """List all WeeklyRun records newest first."""
        return self._weekly_repo.list_runs()

    def get_available_weeks(self) -> list[str]:
        """Return all non-empty week labels available in the reviews CSV."""
        return available_weeks(self._csv_path)

    def get_review_trace(self, review_id: str) -> ReviewTrace:
        """Return sanitized Play Store review trace for a clickable quote review_id."""
        review = self._review_repo.get(review_id)
        if review is None:
            raise RunNotFoundError(f"Review '{review_id}' not found")
        batch = self._review_repo.get_batch(review.batch_id)
        return ReviewTrace(
            review_id=review.review_id,
            batch_id=review.batch_id,
            week_label=batch.week_label if batch else None,
            rating=review.rating,
            sanitized_text=review.sanitized_text,
            review_date=review.review_date.isoformat(),
            quote_eligible=review.quote_eligible,
        )
