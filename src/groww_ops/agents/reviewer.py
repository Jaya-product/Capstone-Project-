"""Reviewer agent: SEBI/AMFI compliance audit + deterministic scope, validator, and grounding."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from groww_ops.agents.prompts import load_prompt
from groww_ops.domain.models import QuestionRoute
from groww_ops.domain.ports import LLMPort
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.scope import check_draft_scope
from groww_ops.guardrails.validators import (
    ValidationResult,
    validate_fallback,
    validate_refusal,
    validate_reply_draft,
)


class ReviewerAuditOutput(BaseModel):
    """Structured LLM compliance audit verdict."""

    verdict: Literal["PASS", "FLAGGED"] = "PASS"
    flags: list[str] = Field(default_factory=list)


class ReviewResult(BaseModel):
    """Combined deterministic + LLM compliance review outcome."""

    verdict: Literal["PASS", "FLAGGED"]
    flags: list[str] = Field(default_factory=list)
    structural_valid: bool = True
    structural_errors: list[str] = Field(default_factory=list)
    grounding_ok: bool = True
    pii_detected: bool = False


class ReviewerAgent:
    """Audits generated drafts for SEBI/AMFI compliance, grounding, and structural caps."""

    def __init__(
        self,
        *,
        allowlist: AllowlistRegistry,
        llm: LLMPort | None = None,
    ) -> None:
        self._allowlist = allowlist
        self._llm = llm
        self._system_prompt = load_prompt("reviewer_v1.txt")

    def review(
        self,
        *,
        question: str,
        route: QuestionRoute,
        covered: bool,
        draft_text: str,
        citation_url: str | None,
        footer: str,
        routing_note: str,
        evidence_texts: list[str],
        attempted_docs: list[str] | None = None,
        initial_flags: list[str] | None = None,
    ) -> ReviewResult:
        """Run deterministic PII/scope/validator/grounding gates + LLM compliance check."""
        flags: list[str] = list(initial_flags or [])
        structural_errors: list[str] = []
        pii_hit = False

        # 1. Deterministic PII scan across all rendered draft fields
        for label, value in (
            ("draft_text", draft_text),
            ("footer", footer),
            ("routing_note", routing_note),
        ):
            pii = detect_pii(value)
            if pii.has_pii:
                pii_hit = True
                structural_errors.append(
                    f"PII detected in {label}: {', '.join(pii.categories)}"
                )
                flags.append(f"Flagged: PII detected in {label}")

        # 2. Deterministic post-generation scope lexicon check
        scope_ok, scope_flags = check_draft_scope(draft_text)
        if not scope_ok:
            for sf in scope_flags:
                flag_msg = sf if sf.startswith("Flagged:") else f"Flagged: {sf}"
                if flag_msg not in flags:
                    flags.append(flag_msg)

        # 3. Deterministic structural validator gate
        val: ValidationResult
        if route in {
            QuestionRoute.OUT_OF_SCOPE,
            QuestionRoute.OFF_TOPIC,
            QuestionRoute.ACCOUNT_HANDOFF,
        }:
            val = validate_refusal(
                draft_text,
                allowlist=self._allowlist,
                citation_url=citation_url,
            )
        elif not covered:
            val = validate_fallback(
                draft_text,
                attempted_docs=attempted_docs,
            )
        else:
            val = validate_reply_draft(
                draft_text,
                allowlist=self._allowlist,
                footer=footer,
                routing_note=routing_note,
                citation_url=citation_url,
            )

        if not val.valid:
            structural_errors.extend(val.reasons)
            for reason in val.reasons:
                msg = f"Flagged: {reason}"
                if msg not in flags:
                    flags.append(msg)

        # 4. Deterministic numeric/percentage/date grounding on covered FACTUAL drafts
        grounding_ok = True
        if route == QuestionRoute.FACTUAL and covered:
            grounding = verify_grounding(
                draft_text,
                evidence_texts,
                footer_text=footer,
            )
            if not grounding.grounded:
                grounding_ok = False
                msg = (
                    "Flagged: Ungrounded numeric/date tokens: "
                    + ", ".join(grounding.missing_tokens)
                )
                if msg not in flags:
                    flags.append(msg)

        # 5. Independent LLM SEBI/AMFI & semantic compliance audit (for FACTUAL covered drafts)
        if route == QuestionRoute.FACTUAL and covered and self._llm is not None:
            ev_summary = "\n".join(f"- {t[:400]}" for t in evidence_texts[:4])
            prompt = (
                f"Question: {question}\n"
                f"Draft: {draft_text}\n"
                f"Evidence:\n{ev_summary}"
            )
            audit = self._llm.generate_structured(
                prompt,
                ReviewerAuditOutput,
                system=self._system_prompt,
                temperature=0.0,
            )
            if audit.verdict == "FLAGGED" or audit.flags:
                for f in audit.flags or ["Compliance audit flagged draft"]:
                    msg = f if f.startswith("Flagged:") else f"Flagged: {f}"
                    if msg not in flags:
                        flags.append(msg)

        verdict: Literal["PASS", "FLAGGED"] = (
            "FLAGGED" if (flags or not val.valid or not grounding_ok or pii_hit) else "PASS"
        )
        return ReviewResult(
            verdict=verdict,
            flags=flags,
            structural_valid=val.valid,
            structural_errors=structural_errors,
            grounding_ok=grounding_ok,
            pii_detected=pii_hit,
        )
