"""Typed Weekly Loop state graph: Load -> Sanitize -> Cluster -> Rank -> Pulse -> Explainer."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from groww_ops.agents.explainer_agent import ExplainerAgent, ExplainerRunResult
from groww_ops.agents.pulse_agent import PulseAgent
from groww_ops.approvals.payloads import stage_weekly_actions
from groww_ops.config import MIN_REVIEW_CHARS
from groww_ops.domain.models import (
    ApprovalAction,
    CanonicalExplainer,
    CorpusChunk,
    OfficialSource,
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
from groww_ops.guardrails.pii_persistence import scan_payload_for_pii
from groww_ops.reviews.clustering import cluster_reviews
from groww_ops.reviews.loader import load_week_batch
from groww_ops.reviews.ranking import rank_themes
from groww_ops.reviews.sanitizer import sanitize_reviews, sanitize_stored_reviews
from groww_ops.reviews.trends import compute_theme_trends


class WeeklyGraphState(BaseModel):
    """Typed state carried across Weekly Loop graph nodes (PII-scanned at checkpoints)."""

    run_id: str
    week_label: str
    batch_id: str
    file_hash: str = ""
    status: WeeklyRunStatus = WeeklyRunStatus.RUNNING
    total_reviews: int = 0
    clusterable_count: int = 0
    short_excluded_count: int = 0
    redacted_count: int = 0
    ranked_themes: list[Theme] = Field(default_factory=list)
    top_themes: list[Theme] = Field(default_factory=list)
    trends: list[ThemeTrend] = Field(default_factory=list)
    surfaced_questions: list[dict[str, object]] = Field(default_factory=list)
    pulse: WeeklyPulse | None = None
    explainer: CanonicalExplainer | None = None
    approval_actions: list[ApprovalAction] = Field(default_factory=list)
    tried_themes: list[str] = Field(default_factory=list)
    trace_nodes: list[str] = Field(default_factory=list)


class WeeklyGraphResult(BaseModel):
    """Complete output of WeeklyGraph.run() (never calls MCP)."""

    run: WeeklyRun
    batch_id: str
    file_hash: str
    reviews: list[Review]
    themes: list[Theme]
    trends: list[ThemeTrend]
    pulse: WeeklyPulse
    explainer: CanonicalExplainer | None = None
    approval_actions: list[ApprovalAction] = Field(default_factory=list)
    tried_themes: list[str] = Field(default_factory=list)
    trace_nodes: list[str] = Field(default_factory=list)
    total_reviews: int = 0
    clusterable_count: int = 0
    short_excluded_count: int = 0
    redacted_count: int = 0


class WeeklyGraph:
    """Executes the autonomous Phase 4 Weekly Loop stopping at AWAITING_APPROVAL."""

    def __init__(
        self,
        *,
        embedder: EmbedderPort,
        llm: LLMPort | None,
        allowlist: AllowlistRegistry,
        sources: list[OfficialSource],
        chunks: list[CorpusChunk],
        clock: ClockPort | None = None,
        seed: int = 42,
        csv_path: Path | str | None = None,
        frequency_at_threshold: Callable[[], list[tuple[str, int]]] | None = None,
        doc_id: str = "",
        gmail_user_id: str = "me",
    ) -> None:
        self._embedder = embedder
        self._llm = llm
        self._allowlist = allowlist
        self._sources = sources
        self._chunks = chunks
        self._clock = clock
        self._seed = seed
        self._csv_path = csv_path
        self._frequency_at_threshold = frequency_at_threshold
        self._doc_id = doc_id
        self._gmail_user_id = gmail_user_id

        self._pulse_agent = PulseAgent(llm=llm)
        self._explainer_agent = ExplainerAgent(
            sources=sources,
            chunks=chunks,
            allowlist=allowlist,
            embedder=embedder,
            llm=llm,
        )

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(UTC)

    @staticmethod
    def _checkpoint(state: WeeklyGraphState, node_name: str) -> WeeklyGraphState:
        state.trace_nodes.append(node_name)
        scan_payload_for_pii(state, loop="weekly_graph_checkpoint")
        return state

    def run(
        self,
        week_label: str,
        *,
        run_id: str | None = None,
        batch_id: str | None = None,
        triggered_at: datetime | None = None,
        existing_reviews: list[Review] | None = None,
        existing_file_hash: str | None = None,
        previous_themes: list[Theme] | None = None,
        surfaced_questions: list[dict[str, object]] | None = None,
    ) -> WeeklyGraphResult:
        """Run LOAD -> SANITIZE -> CLUSTER -> RANK_TOP3 -> TREND -> PULSE -> EXPLAINER."""
        rid = run_id or generate_safe_id("WR")
        resolved_batch_id = batch_id or generate_safe_id("RB")
        start_time = triggered_at or self._now()

        run = WeeklyRun(
            id=rid,
            week_label=week_label.strip().upper(),
            status=WeeklyRunStatus.PENDING,
            triggered_at=start_time,
        )
        run = run.model_copy(
            update={"status": validate_weekly_run_transition(run.status, WeeklyRunStatus.RUNNING)}
        )

        # 1. LOAD_WEEK + SANITIZE
        if existing_reviews is not None:
            sanitized = sanitize_stored_reviews(existing_reviews, min_chars=MIN_REVIEW_CHARS)
            file_hash = existing_file_hash or ""
            if existing_reviews:
                resolved_batch_id = existing_reviews[0].batch_id
        else:
            loaded = load_week_batch(run.week_label, csv_path=self._csv_path)
            file_hash = loaded.file_hash
            sanitized = sanitize_reviews(
                loaded.rows,
                batch_id=resolved_batch_id,
                min_chars=MIN_REVIEW_CHARS,
            )

        state = WeeklyGraphState(
            run_id=rid,
            week_label=run.week_label,
            batch_id=resolved_batch_id,
            file_hash=file_hash,
            status=WeeklyRunStatus.RUNNING,
            total_reviews=sanitized.total_count,
            clusterable_count=len(sanitized.clusterable_reviews),
            short_excluded_count=sanitized.short_excluded_count,
            redacted_count=sanitized.redacted_count,
        )
        self._checkpoint(state, "LOAD_WEEK")
        self._checkpoint(state, "SANITIZE")

        reviews_by_id = {r.review_id: r for r in sanitized.reviews}

        # 2. CLUSTER (anchored <= 5 themes, fixed seed)
        clustered = cluster_reviews(
            sanitized.clusterable_reviews,
            run_id=rid,
            embedder=self._embedder,
            llm=self._llm,
            seed=self._seed,
        )
        self._checkpoint(state, "CLUSTER")

        # 3. RANK_TOP3
        ranked_themes, top_themes = rank_themes(clustered, reviews_by_id, top_n=3)
        state.ranked_themes = ranked_themes
        state.top_themes = top_themes
        self._checkpoint(state, "RANK_TOP3")

        # 4. TREND
        trends = compute_theme_trends(
            run_id=rid,
            current_themes=ranked_themes,
            previous_themes=previous_themes,
        )
        state.trends = trends
        self._checkpoint(state, "TREND")

        # 5. MERGE_FREQUENT_QUESTIONS (5x/7d rolling window against ClockPort.now())
        if surfaced_questions is not None:
            state.surfaced_questions = list(surfaced_questions)
        elif self._frequency_at_threshold is not None:
            state.surfaced_questions = [
                {"cluster_key": ck, "count": cnt}
                for ck, cnt in self._frequency_at_threshold()
            ]
        else:
            state.surfaced_questions = []
        self._checkpoint(state, "MERGE_FREQUENT_QUESTIONS")

        # 6. PULSE (<=250 words, 3 verbatim eligible quotes, 3 actions)
        pulse = self._pulse_agent.generate(
            run_id=rid,
            week_label=run.week_label,
            top_themes=top_themes,
            reviews_by_id=reviews_by_id,
            total_reviews=sanitized.total_count,
            analysed_reviews=len(sanitized.clusterable_reviews),
            trends=trends,
            surfaced_questions=state.surfaced_questions,
        )
        state.pulse = pulse
        self._checkpoint(state, "PULSE")

        # 7. EXPLAINER (<=6 bullets, 2 official sources; NO_COVERAGE fallback across ranked themes)
        explainer_res: ExplainerRunResult = self._explainer_agent.generate(
            run_id=rid,
            ranked_themes=ranked_themes,
        )
        state.explainer = explainer_res.explainer
        state.tried_themes = explainer_res.tried_themes
        self._checkpoint(state, "EXPLAINER")

        # 8. Terminal WeeklyRun state (AWAITING_APPROVAL or NO_COVERAGE_PARTIAL) + STAGE_5_ACTIONS
        target_status = (
            WeeklyRunStatus.AWAITING_APPROVAL
            if explainer_res.covered and explainer_res.explainer is not None
            else WeeklyRunStatus.NO_COVERAGE_PARTIAL
        )
        final_status = validate_weekly_run_transition(run.status, target_status)
        state.status = final_status

        completed_run = run.model_copy(
            update={
                "status": final_status,
                "completed_at": self._now(),
            }
        )
        staged_actions = stage_weekly_actions(
            run=completed_run,
            pulse=pulse,
            explainer=explainer_res.explainer,
            allowlist=self._allowlist,
            doc_id=self._doc_id,
            gmail_user_id=self._gmail_user_id,
        )
        state.approval_actions = staged_actions
        self._checkpoint(state, "STAGE_5_ACTIONS")
        self._checkpoint(state, final_status.value)

        return WeeklyGraphResult(
            run=completed_run,
            batch_id=resolved_batch_id,
            file_hash=file_hash,
            reviews=sanitized.reviews,
            themes=ranked_themes,
            trends=trends,
            pulse=pulse,
            explainer=explainer_res.explainer,
            approval_actions=staged_actions,
            tried_themes=explainer_res.tried_themes,
            trace_nodes=list(state.trace_nodes),
            total_reviews=sanitized.total_count,
            clusterable_count=len(sanitized.clusterable_reviews),
            short_excluded_count=sanitized.short_excluded_count,
            redacted_count=sanitized.redacted_count,
        )
