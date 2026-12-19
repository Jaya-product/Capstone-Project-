"""Deterministic numeric, percentage, and date grounding verification (Phase 1)."""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, Field

_FOOTER_LINE_RE = re.compile(r"(?im)^\s*last\s+updated\s*:.*$")
_LIST_INDEX_RE = re.compile(r"(?m)^\s*\d+[.)]\s+")

_MONTH_PATTERN = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)

_DATE_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), ("%Y-%m-%d",)),
    (re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b"), ("%d/%m/%Y", "%d-%m-%Y")),
    (re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{4}\b"), ("%d.%m.%Y",)),
    (
        re.compile(rf"\b\d{{1,2}}\s+{_MONTH_PATTERN}\s+\d{{4}}\b", re.IGNORECASE),
        ("%d %b %Y", "%d %B %Y"),
    ),
    (
        re.compile(rf"\b{_MONTH_PATTERN}\s+\d{{1,2}},?\s+\d{{4}}\b", re.IGNORECASE),
        ("%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y"),
    ),
)

_PERCENT_RE = re.compile(r"\b(\d+(?:,\d+)*(?:\.\d+)?)\s*%")
_NUMBER_RE = re.compile(r"(?:₹|\brs\.?\s*|\binr\s*)?(\d+(?:,\d+)*(?:\.\d+)?)\b", re.IGNORECASE)


class GroundingResult(BaseModel):
    """Result of deterministic token grounding against cited evidence."""

    grounded: bool
    missing_tokens: list[str] = Field(default_factory=list)
    matched_tokens: list[str] = Field(default_factory=list)


def _normalize_number_str(raw: str) -> str:
    clean = raw.replace(",", "").strip()
    if "." in clean:
        clean = clean.rstrip("0").rstrip(".")
    return clean or "0"


def _parse_date(raw: str, formats: tuple[str, ...]) -> str | None:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    for fmt in formats:
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _strip_non_claim_parts(text: str, footer_text: str | None = None) -> str:
    cleaned = text
    if footer_text:
        cleaned = cleaned.replace(footer_text, "")
    cleaned = _FOOTER_LINE_RE.sub("", cleaned)
    cleaned = _LIST_INDEX_RE.sub("", cleaned)
    return cleaned


def extract_fact_tokens(
    text: str, *, strip_metadata: bool = False, footer_text: str | None = None
) -> list[str]:
    """Extract normalized DATE:, PCT:, and NUM: tokens from text."""
    working = _strip_non_claim_parts(text, footer_text=footer_text) if strip_metadata else text
    consumed: list[tuple[int, int]] = []
    tokens: list[str] = []

    def _is_consumed(start: int, end: int) -> bool:
        return any(not (end <= cs or start >= ce) for cs, ce in consumed)

    # 1. Dates
    for pattern, fmts in _DATE_PATTERNS:
        for m in pattern.finditer(working):
            if _is_consumed(m.start(), m.end()):
                continue
            iso = _parse_date(m.group(0), fmts)
            if iso:
                consumed.append((m.start(), m.end()))
                tokens.append(f"DATE:{iso}")

    # 2. Percentages
    for m in _PERCENT_RE.finditer(working):
        if _is_consumed(m.start(), m.end()):
            continue
        consumed.append((m.start(), m.end()))
        tokens.append(f"PCT:{_normalize_number_str(m.group(1))}%")

    # 3. Numbers & currency amounts
    for m in _NUMBER_RE.finditer(working):
        if _is_consumed(m.start(), m.end()):
            continue
        consumed.append((m.start(), m.end()))
        tokens.append(f"NUM:{_normalize_number_str(m.group(1))}")

    return tokens


def verify_grounding(
    draft_or_bullets: str | list[str],
    evidence_texts: list[str],
    *,
    footer_text: str | None = None,
) -> GroundingResult:
    """Verify every number, percentage, and date in draft/bullets appears in cited evidence."""
    claim_text = (
        "\n".join(draft_or_bullets)
        if isinstance(draft_or_bullets, list)
        else draft_or_bullets
    )
    claim_tokens = extract_fact_tokens(claim_text, strip_metadata=True, footer_text=footer_text)

    evidence_tokens: set[str] = set()
    for ev in evidence_texts:
        evidence_tokens.update(extract_fact_tokens(ev, strip_metadata=False))

    # Also allow bare TER/ratio match without '%' (e.g. "0.73" vs "0.73%").
    evidence_nums = {
        tok.split(":", 1)[1].rstrip("%")
        for tok in evidence_tokens
        if tok.startswith(("NUM:", "PCT:"))
    }

    missing: list[str] = []
    matched: list[str] = []
    for tok in claim_tokens:
        if tok in evidence_tokens:
            matched.append(tok)
        elif tok.startswith("PCT:") and tok.split(":", 1)[1].rstrip("%") in evidence_nums:
            matched.append(tok)
        else:
            if tok not in missing:
                missing.append(tok)

    return GroundingResult(
        grounded=not missing,
        missing_tokens=missing,
        matched_tokens=matched,
    )
