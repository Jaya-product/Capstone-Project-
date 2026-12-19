"""Hard deterministic output validators for both loops (Phase 1)."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.config import EXPLAINER_MAX_BULLETS, PULSE_MAX_WORDS, REPLY_MAX_SENTENCES
from groww_ops.domain.errors import DisallowedSourceError, ValidationFailed
from groww_ops.domain.models import Review
from groww_ops.guardrails.allowlist import AllowlistRegistry, extract_urls
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.sentences import count_sentences

_FOOTER_LINE_RE = re.compile(r"(?im)^\s*last\s+updated\s*:.*$")
_ROUTING_LINE_RE = re.compile(r"(?im)^\s*(?:routing(?:\s+note)?|note)\s*:.*$")
_SEARCHED_LINE_RE = re.compile(r"(?im)^\s*searched\s*:\s*(.+)$")
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


class ValidationResult(BaseModel):
    """Structured outcome of a deterministic output validator."""

    valid: bool
    reasons: list[str] = Field(default_factory=list)


def _strip_metadata_lines(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if (
            _FOOTER_LINE_RE.match(line)
            or _ROUTING_LINE_RE.match(line)
            or _SEARCHED_LINE_RE.match(line)
        ):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _check_disguised_sentence_packing(body: str, max_sentences: int) -> list[str]:
    reasons: list[str] = []
    sent_count = count_sentences(body)
    if sent_count > max_sentences:
        reasons.append(f"Sentence count {sent_count} exceeds max {max_sentences}")

    non_empty_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if len(non_empty_lines) > max_sentences:
        reasons.append(f"Line/bullet count {len(non_empty_lines)} exceeds max {max_sentences}")

    bullet_lines = [ln for ln in non_empty_lines if _BULLET_LINE_RE.match(ln)]
    if len(bullet_lines) > max_sentences:
        reasons.append(f"Bullet count {len(bullet_lines)} exceeds max {max_sentences}")

    # Semicolons joining independent clauses should not pack > max_sentences clauses.
    semicolon_clauses = [part.strip() for part in re.split(r";+", body) if part.strip()]
    if len(semicolon_clauses) > max_sentences:
        reasons.append(f"Clause count {len(semicolon_clauses)} exceeds max {max_sentences}")

    return reasons


def _collect_url_occurrences(
    texts: list[str], extra_url: str | None = None
) -> list[str]:
    urls: list[str] = []
    for txt in texts:
        urls.extend(extract_urls(txt))
    if extra_url and extra_url not in urls:
        urls.append(extra_url)
    return urls


def validate_reply_draft(
    draft_text: str,
    *,
    allowlist: AllowlistRegistry,
    footer: str | None = None,
    routing_note: str | None = None,
    citation_url: str | None = None,
) -> ValidationResult:
    """Validate a Response Loop factual reply draft (<=3 sentences, 1 URL, footer, routing)."""
    reasons: list[str] = []

    for label, val in (
        ("draft", draft_text),
        ("footer", footer or ""),
        ("routing_note", routing_note or ""),
    ):
        pii = detect_pii(val)
        if pii.has_pii:
            reasons.append(f"PII detected in {label}: {', '.join(pii.categories)}")

    body = _strip_metadata_lines(draft_text)
    if not body:
        reasons.append("Reply body cannot be empty")
    else:
        reasons.extend(_check_disguised_sentence_packing(body, REPLY_MAX_SENTENCES))

    # Footer check (explicit parameter or embedded in draft_text)
    has_footer = bool(
        (footer and "last updated" in footer.lower()) or _FOOTER_LINE_RE.search(draft_text)
    )
    if not has_footer:
        reasons.append("Missing 'Last updated' footer")

    # Check routing note
    has_routing = bool(
        (routing_note and routing_note.strip()) or _ROUTING_LINE_RE.search(draft_text)
    )
    if not has_routing:
        reasons.append("Missing routing note")

    # Exactly 1 allowlisted URL occurrence (rejects 0, >1, duplicates, or unknown URLs)
    urls = _collect_url_occurrences(
        [draft_text, footer or "", routing_note or ""], extra_url=citation_url
    )
    if len(urls) != 1:
        reasons.append(f"Reply draft must contain exactly 1 URL, found {len(urls)}")
    else:
        try:
            allowlist.validate_url(urls[0])
        except DisallowedSourceError as exc:
            reasons.append(str(exc))

    return ValidationResult(valid=not reasons, reasons=reasons)


def validate_refusal(
    text: str,
    *,
    allowlist: AllowlistRegistry,
    citation_url: str | None = None,
) -> ValidationResult:
    """Validate an out-of-scope / compliance refusal (polite text + 1 educational link)."""
    reasons: list[str] = []

    pii = detect_pii(text)
    if pii.has_pii:
        reasons.append(f"PII detected in refusal: {', '.join(pii.categories)}")

    body = _strip_metadata_lines(text)
    if not body:
        reasons.append("Refusal text cannot be empty")
    else:
        reasons.extend(_check_disguised_sentence_packing(body, REPLY_MAX_SENTENCES))

    urls = _collect_url_occurrences([text], extra_url=citation_url)
    if len(urls) != 1:
        reasons.append(f"Refusal must contain exactly 1 educational link, found {len(urls)}")
    else:
        try:
            src = allowlist.validate_url(urls[0])
            edu_ids = {s.id for s in allowlist.educational_sources()}
            if src.id not in edu_ids:
                reasons.append(f"Refusal link '{src.id}' is not an educational source")
        except DisallowedSourceError as exc:
            reasons.append(str(exc))

    return ValidationResult(valid=not reasons, reasons=reasons)


def validate_fallback(
    text: str,
    *,
    attempted_docs: list[str] | None = None,
) -> ValidationResult:
    """Validate a NOT_COVERED fallback (<=2 sentences + Searched: 3-5 docs, 0 extra links)."""
    reasons: list[str] = []

    pii = detect_pii(text)
    if pii.has_pii:
        reasons.append(f"PII detected in fallback: {', '.join(pii.categories)}")

    urls = extract_urls(text)
    if urls:
        reasons.append(f"Fallback must contain 0 links, found {len(urls)}")

    body = _strip_metadata_lines(text)
    if not body:
        reasons.append("Fallback body cannot be empty")
    else:
        reasons.extend(_check_disguised_sentence_packing(body, 2))

    searched_match = _SEARCHED_LINE_RE.search(text)
    if not searched_match:
        reasons.append("Fallback must include a 'Searched:' line naming 3-5 documents")
    else:
        docs_in_line = [
            d.strip() for d in re.split(r"[,;]+", searched_match.group(1)) if d.strip()
        ]
        if not (3 <= len(docs_in_line) <= 5):
            reasons.append(
                f"'Searched:' line must name 3-5 documents, found {len(docs_in_line)}"
            )

    if attempted_docs is not None and not (3 <= len(attempted_docs) <= 5):
        reasons.append(
            f"attempted_docs must contain 3-5 documents, found {len(attempted_docs)}"
        )

    return ValidationResult(valid=not reasons, reasons=reasons)


def validate_pulse(
    markdown: str,
    *,
    quotes: list[dict[str, str]],
    actions: list[str],
    reviews_by_id: dict[str, Review] | None = None,
) -> ValidationResult:
    """Validate Weekly Pulse (<=250 words, 3 verbatim eligible quotes, 3 actions, zero PII)."""
    reasons: list[str] = []

    pii = detect_pii(markdown)
    if pii.has_pii:
        reasons.append(f"PII detected in pulse markdown: {', '.join(pii.categories)}")

    words = markdown.split()
    if not words:
        reasons.append("Pulse markdown cannot be empty")
    elif len(words) > PULSE_MAX_WORDS:
        reasons.append(f"Pulse word count {len(words)} exceeds max {PULSE_MAX_WORDS}")

    if len(quotes) != 3:
        reasons.append(f"Pulse must contain exactly 3 quotes, found {len(quotes)}")
    else:
        for idx, q in enumerate(quotes, start=1):
            rid = q.get("review_id", "").strip()
            q_text = (q.get("text") or q.get("quote") or "").strip()
            if not rid or not q_text:
                reasons.append(f"Quote {idx} missing review_id or text")
                continue
            q_pii = detect_pii(q_text)
            if q_pii.has_pii:
                reasons.append(f"PII detected in quote {idx}")
            if reviews_by_id is not None:
                rev = reviews_by_id.get(rid)
                if rev is None:
                    reasons.append(f"Quote {idx} references unknown review_id '{rid}'")
                elif not rev.quote_eligible:
                    reasons.append(f"Quote {idx} references ineligible review_id '{rid}'")
                elif rev.rating > 2:
                    reasons.append(
                        f"Quote {idx} references review '{rid}' with rating {rev.rating} "
                        "(must be 1-2 stars)"
                    )
                elif q_text not in rev.sanitized_text:
                    reasons.append(f"Quote {idx} is not a verbatim substring of review '{rid}'")

    if len(actions) != 3 or any(not a.strip() for a in actions):
        reasons.append("Pulse must contain exactly 3 non-empty actions")
    else:
        for idx, action in enumerate(actions, start=1):
            a_pii = detect_pii(action)
            if a_pii.has_pii:
                reasons.append(f"PII detected in action {idx}")

    return ValidationResult(valid=not reasons, reasons=reasons)


def validate_explainer(
    bullets: list[str],
    urls_or_source_ids: list[str],
    *,
    allowlist: AllowlistRegistry,
) -> ValidationResult:
    """Validate Canonical Explainer (<=6 bullets, 2 distinct allowlisted links, zero PII)."""
    reasons: list[str] = []

    if not bullets:
        reasons.append("Explainer must contain at least 1 bullet")
    elif len(bullets) > EXPLAINER_MAX_BULLETS:
        reasons.append(f"Explainer bullet count {len(bullets)} exceeds max {EXPLAINER_MAX_BULLETS}")

    for idx, bullet in enumerate(bullets, start=1):
        if not bullet.strip():
            reasons.append(f"Explainer bullet {idx} is empty")
        b_pii = detect_pii(bullet)
        if b_pii.has_pii:
            reasons.append(f"PII detected in explainer bullet {idx}")

    resolved_urls: list[str] = []
    if len(urls_or_source_ids) != 2:
        reasons.append(
            f"Explainer must cite exactly 2 official links, found {len(urls_or_source_ids)}"
        )
    else:
        for item in urls_or_source_ids:
            try:
                if item.startswith("http://") or item.startswith("https://"):
                    src = allowlist.validate_url(item)
                else:
                    src = allowlist.resolve_source_id(item)
                resolved_urls.append(src.url)
            except DisallowedSourceError as exc:
                reasons.append(str(exc))

        if len(resolved_urls) == 2 and len(set(resolved_urls)) != 2:
            reasons.append("Explainer must cite 2 distinct official URLs")

    return ValidationResult(valid=not reasons, reasons=reasons)


def require_valid(result: ValidationResult) -> None:
    """Raise ValidationFailed if result.valid is False."""
    if not result.valid:
        raise ValidationFailed(result.reasons)
