"""Abbreviation-safe and decimal-safe sentence splitter (Phase 1)."""

from __future__ import annotations

import re

_DOT_PLACEHOLDER = "<DOT>"

# Multi-part dotted abbreviations (e.g., e.g., i.e., w.e.f., u.s.)
_MULTI_DOT_ABBREV_RE = re.compile(
    r"\b(?:e\.g\.|i\.e\.|w\.e\.f\.|u\.s\.|p\.a\.|a\.m\.|p\.m\.)",
    re.IGNORECASE,
)

# Common single-dot abbreviations in Indian MF / financial / legal prose.
_SINGLE_DOT_ABBREV_RE = re.compile(
    r"\b(?:Rs|Re|Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|No|Nos|Fig|Ref|"
    r"Approx|Etc|Vs|Ltd|Pvt|Inc|Co|AMC|Cr|Min|Max)\.",
    re.IGNORECASE,
)

# Dotted dates like 01.04.2026 or 1.4.26
_DOTTED_DATE_RE = re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b")

# Decimal numbers like 5,000.50 or 1.5 (including before %)
_DECIMAL_RE = re.compile(r"(?<=\d)\.(?=\d)")

# Numbered list markers at line start like "1. " or "2) "
_LIST_INDEX_RE = re.compile(r"(?m)^(\s*\d+)\.(?=\s)")

# Ellipsis "..."
_ELLIPSIS_RE = re.compile(r"\.{3}")


def _mask_non_boundaries(text: str) -> str:
    def _replace_dots(match: re.Match[str]) -> str:
        return match.group(0).replace(".", _DOT_PLACEHOLDER)

    masked = _ELLIPSIS_RE.sub(_DOT_PLACEHOLDER * 3, text)
    masked = _MULTI_DOT_ABBREV_RE.sub(_replace_dots, masked)
    masked = _DOTTED_DATE_RE.sub(_replace_dots, masked)
    masked = _DECIMAL_RE.sub(_DOT_PLACEHOLDER, masked)
    masked = _LIST_INDEX_RE.sub(lambda m: f"{m.group(1)}{_DOT_PLACEHOLDER}", masked)
    masked = _SINGLE_DOT_ABBREV_RE.sub(_replace_dots, masked)
    return masked


def split_sentences(text: str) -> list[str]:
    """Split text into sentences without breaking on abbreviations, decimals, or dates."""
    if not text or not text.strip():
        return []

    masked = _mask_non_boundaries(text.strip())
    raw_parts = re.split(r"(?<=[.!?])\s+|\n+", masked)
    sentences: list[str] = []
    for part in raw_parts:
        restored = part.replace(_DOT_PLACEHOLDER, ".").strip()
        if restored:
            sentences.append(restored)
    return sentences


def count_sentences(text: str) -> int:
    """Return the number of sentences in text using abbreviation-safe splitting."""
    return len(split_sentences(text))
