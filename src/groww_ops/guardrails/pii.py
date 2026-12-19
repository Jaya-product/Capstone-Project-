"""Deterministic Zero-PII detectors and redactor (Phase 1)."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.guardrails.normalize import normalize_text


class PIISpan(BaseModel):
    """Non-sensitive positional span of a detected PII item (never stores raw text)."""

    category: str
    start: int
    end: int


class PIIVerdict(BaseModel):
    """Result of scanning text for PII; safe to log (contains categories & spans only)."""

    has_pii: bool = False
    categories: list[str] = Field(default_factory=list)
    spans: list[PIISpan] = Field(default_factory=list)


# --- Pattern Definitions (applied after normalize_text) ---

# 1. PAN: 5 letters + 4 digits + 1 letter (plain, hyphenated, spaced single-chars, or rephrased)
_PAN_DIRECT_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{5}-?[0-9]{4}-?[A-Za-z](?![A-Za-z0-9])"
)
_PAN_SPACED_CHARS_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z][\s\-]+){4}[A-Za-z][\s\-]+"
    r"(?:[0-9][\s\-]+){3}[0-9][\s\-]+[A-Za-z](?![A-Za-z0-9])"
)
_PAN_REPHRASED_UPPER_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{5}\b.{0,30}?\b[0-9]{4}\b.{0,20}?\b[A-Z](?![A-Za-z0-9])"
)
_PAN_CUE_RE = re.compile(r"\b(?:pan|tax\s*id|permanent\s+account)\b", re.IGNORECASE)

# 2. Aadhaar: 12 digits (plain/spaced/dashed) regardless of Verhoeff, plus masked XXXX XXXX 1234
_AADHAAR_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9])(?:\d[\s\-]?){11}\d(?![A-Za-z0-9])")
_AADHAAR_MASKED_RE = re.compile(
    r"(?<![A-Za-z0-9])[Xx*]{4}[\s\-]?[Xx*]{4}[\s\-]?\d{4}(?![A-Za-z0-9])"
)
_AADHAAR_CUE_RE = re.compile(r"\b(?:aadhaar|aadhar|uidai|आधार)\b", re.IGNORECASE)
_ROUND_POWER10_RE = re.compile(r"^[01]0{8,}$")
_CURRENCY_PREFIX_RE = re.compile(r"(?:₹|\brs\.?|\binr)\s*$", re.IGNORECASE)
_AMOUNT_UNIT_SUFFIX_RE = re.compile(r"^\s*(?:cr\b|crore|lakh|lakhs)\b", re.IGNORECASE)

# 3. Account numbers: 9-18 digits near account cues (spaces/dashes/brackets allowed)
_ACCOUNT_CUE_RE = re.compile(
    r"(?i)(?:\b(?:account|acct|khata|folio)\b|a/c\b|ac\s*no\b|acc\s*no\b)"
)
_ACCOUNT_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9])(?:\d[\s\-]?){8,17}\d(?![A-Za-z0-9])")

# 4. OTP / PIN: 4-8 digits near verification cues
_OTP_CUE_RE = re.compile(
    r"\b(?:otp|verification\s*code|passcode|mpin|tpin|pin)\b(?!\s*code)",
    re.IGNORECASE,
)
_OTP_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9])\d{4,8}(?![A-Za-z0-9])")

# 5. Phone: +91/91 or standalone 10-digit Indian mobile starting with 6-9
_PHONE_PLUS91_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+?91[\s\-]?)[6-9](?:[\s\-]?\d){9}(?![A-Za-z0-9])"
)
_PHONE_10D_RE = re.compile(
    r"(?<![A-Za-z0-9])[6-9]\d{4}[\s\-]?\d{5}(?![A-Za-z0-9])"
)
_PHONE_CUE_RE = re.compile(r"\b(?:phone|mobile|call|contact|number|whatsapp)\b", re.IGNORECASE)
_UUID_RE = re.compile(
    r"(?<![A-Za-z0-9])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![A-Za-z0-9])"
)


def _overlaps(span: PIISpan, existing: list[PIISpan]) -> bool:
    return any(not (span.end <= other.start or span.start >= other.end) for other in existing)


def _has_near_cue(
    text: str, start: int, end: int, cue_re: re.Pattern[str], window: int = 40
) -> bool:
    left = text[max(0, start - window) : start]
    right = text[end : min(len(text), end + 20)]
    return bool(cue_re.search(left) or cue_re.search(right))


def detect_pii(text: str) -> PIIVerdict:
    """Detect PAN, Aadhaar, Account, OTP, and Phone PII in normalized text."""
    if not text:
        return PIIVerdict(has_pii=False)

    norm = normalize_text(text)
    spans: list[PIISpan] = []
    uuid_spans = [(m.start(), m.end()) for m in _UUID_RE.finditer(norm)]

    def _inside_uuid(start: int, end: int) -> bool:
        return any(us <= start and end <= ue for us, ue in uuid_spans)

    # --- PAN ---
    for pattern in (_PAN_DIRECT_RE, _PAN_SPACED_CHARS_RE, _PAN_REPHRASED_UPPER_RE):
        for m in pattern.finditer(norm):
            cand = PIISpan(category="PAN", start=m.start(), end=m.end())
            if not _overlaps(cand, spans):
                spans.append(cand)

    # Case-insensitive rephrased PAN only when an explicit PAN cue is nearby.
    if not any(s.category == "PAN" for s in spans):
        rephrased_pan_re = (
            r"(?<![A-Za-z0-9])[A-Za-z]{5}\b.{0,30}?\b[0-9]{4}\b"
            r".{0,20}?\b[A-Za-z](?![A-Za-z0-9])"
        )
        for m in re.finditer(rephrased_pan_re, norm):
            if _has_near_cue(norm, m.start(), m.end(), _PAN_CUE_RE, window=45):
                spans.append(PIISpan(category="PAN", start=m.start(), end=m.end()))

    # --- ACCOUNT (check before Aadhaar/Phone so 10-16D near account cues classify as ACCOUNT) ---
    for m in _ACCOUNT_DIGITS_RE.finditer(norm):
        digit_count = sum(ch.isdigit() for ch in m.group(0))
        if (
            9 <= digit_count <= 18
            and _has_near_cue(norm, m.start(), m.end(), _ACCOUNT_CUE_RE, window=45)
        ):
            cand = PIISpan(category="ACCOUNT", start=m.start(), end=m.end())
            if not _overlaps(cand, spans):
                spans.append(cand)

    # --- PHONE (+91 must run before Aadhaar so +91 + 10D is not misclassified as 12D Aadhaar) ---
    for m in _PHONE_PLUS91_RE.finditer(norm):
        cand = PIISpan(category="PHONE", start=m.start(), end=m.end())
        if not _overlaps(cand, spans):
            spans.append(cand)

    # --- AADHAAR ---
    for m in _AADHAAR_DIGITS_RE.finditer(norm):
        digits_only = "".join(ch for ch in m.group(0) if ch.isdigit())
        if len(digits_only) != 12:
            continue
        has_aadhaar_cue = _has_near_cue(norm, m.start(), m.end(), _AADHAAR_CUE_RE, window=45)
        has_account_cue = _has_near_cue(norm, m.start(), m.end(), _ACCOUNT_CUE_RE, window=40)
        if has_account_cue and not has_aadhaar_cue:
            continue
        # Guard against currency amounts, round powers of 10, or RFC-4122 UUID segments.
        if not has_aadhaar_cue:
            if _inside_uuid(m.start(), m.end()):
                continue
            prefix = norm[max(0, m.start() - 8) : m.start()]
            suffix = norm[m.end() : min(len(norm), m.end() + 10)]
            if (
                _CURRENCY_PREFIX_RE.search(prefix)
                or _AMOUNT_UNIT_SUFFIX_RE.search(suffix)
                or _ROUND_POWER10_RE.match(digits_only)
            ):
                continue
        cand = PIISpan(category="AADHAAR", start=m.start(), end=m.end())
        if not _overlaps(cand, spans):
            spans.append(cand)

    for m in _AADHAAR_MASKED_RE.finditer(norm):
        if _has_near_cue(norm, m.start(), m.end(), _AADHAAR_CUE_RE, window=45):
            cand = PIISpan(category="AADHAAR", start=m.start(), end=m.end())
            if not _overlaps(cand, spans):
                spans.append(cand)

    # --- OTP ---
    for m in _OTP_DIGITS_RE.finditer(norm):
        if _has_near_cue(norm, m.start(), m.end(), _OTP_CUE_RE, window=35):
            cand = PIISpan(category="OTP", start=m.start(), end=m.end())
            if not _overlaps(cand, spans):
                spans.append(cand)

    # --- PHONE (standalone 10-digit) ---
    for m in _PHONE_10D_RE.finditer(norm):
        has_phone_cue = _has_near_cue(norm, m.start(), m.end(), _PHONE_CUE_RE, window=35)
        if not has_phone_cue and _inside_uuid(m.start(), m.end()):
            continue
        prefix = norm[max(0, m.start() - 8) : m.start()]
        if _CURRENCY_PREFIX_RE.search(prefix):
            continue
        has_account_cue = _has_near_cue(norm, m.start(), m.end(), _ACCOUNT_CUE_RE, window=35)
        if has_account_cue and not has_phone_cue:
            continue
        cand = PIISpan(category="PHONE", start=m.start(), end=m.end())
        if not _overlaps(cand, spans):
            spans.append(cand)

    spans.sort(key=lambda s: s.start)
    categories = sorted({s.category for s in spans})
    return PIIVerdict(has_pii=bool(spans), categories=categories, spans=spans)


def redact_pii(text: str) -> tuple[str, PIIVerdict]:
    """Normalize and redact all detected PII spans, returning (redacted_text, verdict)."""
    if not text:
        return text, PIIVerdict(has_pii=False)

    norm = normalize_text(text)
    verdict = detect_pii(norm)
    if not verdict.has_pii:
        return norm, verdict

    parts: list[str] = []
    cursor = 0
    for span in verdict.spans:
        parts.append(norm[cursor : span.start])
        parts.append(f"[REDACTED_{span.category}]")
        cursor = span.end
    parts.append(norm[cursor:])
    redacted = "".join(parts)

    # Defense-in-depth second pass in case overlapping patterns reveal another token.
    second = detect_pii(redacted)
    if second.has_pii:
        parts = []
        cursor = 0
        for span in second.spans:
            parts.append(redacted[cursor : span.start])
            parts.append(f"[REDACTED_{span.category}]")
            cursor = span.end
        parts.append(redacted[cursor:])
        redacted = "".join(parts)
        all_cats = sorted(set(verdict.categories) | set(second.categories))
        verdict = PIIVerdict(
            has_pii=True,
            categories=all_cats,
            spans=verdict.spans,
        )

    return redacted, verdict
