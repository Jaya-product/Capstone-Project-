"""Repository for WeeklyRun, WeeklyTheme, ThemeTrend, and WeeklyPulse (Phase 4)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from groww_ops.domain.models import Theme, ThemeTrend, TrendLabel, WeeklyPulse, WeeklyRun
from groww_ops.domain.states import WeeklyRunStatus
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii_persistence import PIIGuardedMixin
from groww_ops.persistence.orm import ThemeTrendORM, WeeklyPulseORM, WeeklyRunORM, WeeklyThemeORM


class WeeklyRepository(PIIGuardedMixin):
    """Persists Weekly Loop runs, themes, trends, and pulses with PII scanning."""

    pii_loop = "weekly_loop"

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _run_to_domain(row: WeeklyRunORM) -> WeeklyRun:
        return WeeklyRun(
            id=row.id,
            week_label=row.week_label,
            status=WeeklyRunStatus(row.status),
            triggered_at=row.triggered_at,
            completed_at=row.completed_at,
            error=row.error,
        )

    @staticmethod
    def _theme_to_domain(row: WeeklyThemeORM) -> Theme:
        return Theme(
            id=row.id,
            run_id=row.run_id,
            theme_name=row.theme_name,
            rank=row.rank,
            review_count=row.review_count,
            review_ids=json.loads(row.review_ids_json or "[]"),
            confusion_summary=row.confusion_summary,
        )

    @staticmethod
    def _trend_to_domain(row: ThemeTrendORM) -> ThemeTrend:
        return ThemeTrend(
            run_id=row.run_id,
            theme_name=row.theme_name,
            prev_count=row.prev_count,
            count=row.count,
            delta=row.delta,
            label=TrendLabel(row.label),
        )

    @staticmethod
    def _pulse_to_domain(row: WeeklyPulseORM) -> WeeklyPulse:
        return WeeklyPulse(
            id=row.id,
            run_id=row.run_id,
            markdown=row.markdown,
            word_count=row.word_count,
            quotes=json.loads(row.quotes_json or "[]"),
            actions=json.loads(row.actions_json or "[]"),
            surfaced_questions=json.loads(row.surfaced_questions_json or "[]"),
        )

    def save(self, run: WeeklyRun, *, commit: bool = True) -> None:
        """Insert or update a WeeklyRun record."""
        self.assert_no_pii(run)
        existing = self._session.get(WeeklyRunORM, run.id)
        if existing is None:
            self._session.add(
                WeeklyRunORM(
                    id=run.id,
                    week_label=run.week_label,
                    status=run.status.value,
                    triggered_at=run.triggered_at,
                    completed_at=run.completed_at,
                    error=run.error,
                )
            )
        else:
            existing.week_label = run.week_label
            existing.status = run.status.value
            existing.triggered_at = run.triggered_at
            existing.completed_at = run.completed_at
            existing.error = run.error
        if commit:
            self._session.commit()

    def get(self, run_id: str) -> WeeklyRun | None:
        """Return WeeklyRun by id or None."""
        row = self._session.get(WeeklyRunORM, run_id)
        return self._run_to_domain(row) if row is not None else None

    def get_active_running(self) -> WeeklyRun | None:
        """Return any WeeklyRun currently in PENDING or RUNNING status (run lock check)."""
        stmt = (
            select(WeeklyRunORM)
            .where(
                WeeklyRunORM.status.in_(
                    [WeeklyRunStatus.PENDING.value, WeeklyRunStatus.RUNNING.value]
                )
            )
            .order_by(WeeklyRunORM.triggered_at.desc())
        )
        row = self._session.execute(stmt).scalars().first()
        return self._run_to_domain(row) if row is not None else None

    def get_latest(self) -> WeeklyRun | None:
        """Return the most recent WeeklyRun (preferring finished runs, falling back to latest)."""
        stmt = select(WeeklyRunORM).order_by(
            WeeklyRunORM.triggered_at.desc(),
            WeeklyRunORM.completed_at.desc(),
            WeeklyRunORM.week_label.desc(),
            WeeklyRunORM.id.desc(),
        )
        rows = self._session.execute(stmt).scalars().all()
        for r in rows:
            if r.status in {
                WeeklyRunStatus.AWAITING_APPROVAL.value,
                WeeklyRunStatus.NO_COVERAGE_PARTIAL.value,
            }:
                return self._run_to_domain(r)
        return self._run_to_domain(rows[0]) if rows else None

    def list_runs(self) -> list[WeeklyRun]:
        """Return all WeeklyRuns ordered newest first."""
        stmt = select(WeeklyRunORM).order_by(
            WeeklyRunORM.triggered_at.desc(),
            WeeklyRunORM.completed_at.desc(),
            WeeklyRunORM.week_label.desc(),
            WeeklyRunORM.id.desc(),
        )
        return [self._run_to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def get_previous_week_themes(
        self, current_week_label: str, *, exclude_run_id: str
    ) -> list[Theme]:
        """Return themes from the most recent completed run for an earlier week."""
        stmt = (
            select(WeeklyRunORM)
            .where(
                WeeklyRunORM.id != exclude_run_id,
                WeeklyRunORM.week_label < current_week_label,
                WeeklyRunORM.status.in_(
                    [
                        WeeklyRunStatus.AWAITING_APPROVAL.value,
                        WeeklyRunStatus.NO_COVERAGE_PARTIAL.value,
                    ]
                ),
            )
            .order_by(WeeklyRunORM.week_label.desc(), WeeklyRunORM.triggered_at.desc())
        )
        prev_run = self._session.execute(stmt).scalars().first()
        if prev_run is None:
            return []
        return self.list_themes(prev_run.id)

    def save_themes(self, themes: list[Theme], *, commit: bool = True) -> None:
        """Persist ranked WeeklyTheme records for a run."""
        self.assert_no_pii(themes)
        for theme in themes:
            self._session.add(
                WeeklyThemeORM(
                    id=theme.id,
                    run_id=theme.run_id,
                    theme_name=theme.theme_name,
                    rank=theme.rank,
                    review_count=theme.review_count,
                    review_ids_json=json.dumps(theme.review_ids),
                    confusion_summary=theme.confusion_summary,
                )
            )
        if commit:
            self._session.commit()

    def list_themes(self, run_id: str) -> list[Theme]:
        """Return themes for run_id ordered by rank ascending."""
        stmt = (
            select(WeeklyThemeORM)
            .where(WeeklyThemeORM.run_id == run_id)
            .order_by(WeeklyThemeORM.rank.asc())
        )
        return [self._theme_to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def save_trends(self, trends: list[ThemeTrend], *, commit: bool = True) -> None:
        """Persist ThemeTrend records for a run."""
        self.assert_no_pii(trends)
        for tr in trends:
            self._session.add(
                ThemeTrendORM(
                    id=generate_safe_id("TT"),
                    run_id=tr.run_id,
                    theme_name=tr.theme_name,
                    prev_count=tr.prev_count,
                    count=tr.count,
                    delta=tr.delta,
                    label=tr.label.value,
                )
            )
        if commit:
            self._session.commit()

    def list_trends(self, run_id: str) -> list[ThemeTrend]:
        """Return trends for run_id."""
        stmt = select(ThemeTrendORM).where(ThemeTrendORM.run_id == run_id)
        return [self._trend_to_domain(r) for r in self._session.execute(stmt).scalars().all()]

    def save_pulse(self, pulse: WeeklyPulse, *, commit: bool = True) -> None:
        """Persist WeeklyPulse for a run."""
        self.assert_no_pii(pulse)
        self._session.add(
            WeeklyPulseORM(
                id=pulse.id,
                run_id=pulse.run_id,
                markdown=pulse.markdown,
                word_count=pulse.word_count,
                quotes_json=json.dumps(pulse.quotes),
                actions_json=json.dumps(pulse.actions),
                surfaced_questions_json=json.dumps(pulse.surfaced_questions),
            )
        )
        if commit:
            self._session.commit()

    def get_pulse_by_run(self, run_id: str) -> WeeklyPulse | None:
        """Return WeeklyPulse for run_id or None."""
        stmt = select(WeeklyPulseORM).where(WeeklyPulseORM.run_id == run_id)
        row = self._session.execute(stmt).scalar_one_or_none()
        return self._pulse_to_domain(row) if row is not None else None
