"""Orchestrator agent: normalizes, classifies scope, routes, and builds refusal templates."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from groww_ops.agents.planner import PlannerAgent, QueryPlan
from groww_ops.domain.models import OfficialSource, QuestionRoute, ScopeCategory
from groww_ops.domain.ports import ClockPort, LLMPort
from groww_ops.domain.states import QuestionStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.normalize import normalize_text
from groww_ops.guardrails.scope import ScopeVerdict, classify_scope


class OrchestratorDecision(BaseModel):
    """Routing decision and optional templated refusal/handoff payload."""

    normalized_question: str
    route: QuestionRoute
    scope_category: ScopeCategory
    cluster_key: str
    plan: QueryPlan
    initial_terminal_status: QuestionStatus | None = None
    reviewer_flags: list[str] = Field(default_factory=list)
    compliance_verdict: str = "PASS"
    templated_body: str | None = None
    source_id: str | None = None
    citation_url: str | None = None
    footer: str | None = None
    routing_note: str | None = None
    frequency_recorded: bool = False


def _pick_educational_source(
    allowlist: AllowlistRegistry, preferred_ids: tuple[str, ...]
) -> OfficialSource:
    edu = allowlist.educational_sources()
    edu_by_id = {s.id: s for s in edu}
    for sid in preferred_ids:
        if sid in edu_by_id:
            return edu_by_id[sid]
    return edu[0]


def _format_footer(source: OfficialSource, clock: ClockPort | None = None) -> str:
    if source.last_checked_at is not None:
        return f"Last updated: {source.last_checked_at.strftime('%Y-%m-%d')}"
    now = clock.now() if clock is not None else datetime.now(UTC)
    return f"Last updated: {now.strftime('%Y-%m-%d')}"


class OrchestratorAgent:
    """Routes incoming sanitized questions and records FACTUAL frequency events only."""

    def __init__(
        self,
        *,
        allowlist: AllowlistRegistry,
        llm: LLMPort | None = None,
        planner: PlannerAgent | None = None,
        clock: ClockPort | None = None,
        frequency_recorder: Callable[[str], object] | None = None,
    ) -> None:
        self._allowlist = allowlist
        self._llm = llm
        self._planner = planner or PlannerAgent(llm=llm)
        self._clock = clock
        self._frequency_recorder = frequency_recorder

    def route(
        self,
        question: str,
        *,
        sources_by_id: dict[str, OfficialSource] | None = None,
        record_frequency: bool = True,
    ) -> OrchestratorDecision:
        """Classify scope, build QueryPlan, record FACTUAL frequency, or prepare refusal."""
        norm = " ".join(normalize_text(question).split()).strip()
        scope: ScopeVerdict = classify_scope(norm, llm=self._llm)
        plan = self._planner.plan(norm)

        if scope.category == ScopeCategory.FACTUAL:
            recorded = False
            if record_frequency and self._frequency_recorder is not None:
                self._frequency_recorder(plan.cluster_key)
                recorded = True
            return OrchestratorDecision(
                normalized_question=norm,
                route=QuestionRoute.FACTUAL,
                scope_category=scope.category,
                cluster_key=plan.cluster_key,
                plan=plan,
                frequency_recorded=recorded,
            )

        # Non-factual routes never record into frequency tracker (P3-01).
        if scope.category == ScopeCategory.ACCOUNT_SPECIFIC:
            route = QuestionRoute.ACCOUNT_HANDOFF
            status = QuestionStatus.ACCOUNT_HANDOFF
            src = _pick_educational_source(
                self._allowlist, ("sebi_investor_support", "amfi_investor_corner")
            )
            body = (
                "I cannot access personal Groww account, folio, bank mandate, or transaction "
                "records here. Please reach out through Groww in-app Help & Support for "
                "account-specific assistance."
            )
        elif scope.category == ScopeCategory.OFF_TOPIC:
            route = QuestionRoute.OFF_TOPIC
            status = QuestionStatus.REFUSED_OUT_OF_SCOPE
            src = _pick_educational_source(
                self._allowlist, ("amfi_awareness", "sebi_investor_charter")
            )
            body = (
                "I can only answer factual mutual fund and Groww platform support questions "
                "based on verified official documentation. For general investor education, "
                "please refer to the official resource linked below."
            )
        else:
            route = QuestionRoute.OUT_OF_SCOPE
            status = QuestionStatus.REFUSED_OUT_OF_SCOPE
            preferred = (
                ("amfi_awareness", "groww_sip_guide", "sebi_investor_charter")
                if scope.category != ScopeCategory.RETURN_CALC
                else ("groww_sip_guide", "amfi_awareness", "sebi_investor_charter")
            )
            src = _pick_educational_source(self._allowlist, preferred)
            if scope.category == ScopeCategory.COMPARISON:
                body = (
                    "I cannot compare mutual funds or recommend which scheme performs better, "
                    "as I provide facts-only support. Please review official AMFI/SEBI "
                    "investor education resources or consult a SEBI-registered adviser."
                )
            elif scope.category == ScopeCategory.RETURN_CALC:
                body = (
                    "I cannot calculate projected returns or future corpus figures, as this "
                    "assistant is limited to verified factual disclosures. Please consult "
                    "official investor education material for general investment concepts."
                )
            else:
                body = (
                    "I cannot provide investment advice or fund buy/sell recommendations, as "
                    "responses are strictly facts-only. Please consult a SEBI-registered "
                    "investment adviser or review the official investor education link below."
                )

        hydrated_src = (sources_by_id or {}).get(src.id, src)
        flags = list(scope.reviewer_flags) or [f"Flagged: {scope.reason}"]
        return OrchestratorDecision(
            normalized_question=norm,
            route=route,
            scope_category=scope.category,
            cluster_key=plan.cluster_key,
            plan=plan,
            initial_terminal_status=status,
            reviewer_flags=flags,
            compliance_verdict="FLAGGED",
            templated_body=body,
            source_id=hydrated_src.id,
            citation_url=self._allowlist.resolve_url(hydrated_src.id),
            footer=_format_footer(hydrated_src, self._clock),
            routing_note=(
                f"Routing: {route.value} ({scope.category.value}) — "
                f"{'; '.join(flags)}"
            ),
            frequency_recorded=False,
        )
