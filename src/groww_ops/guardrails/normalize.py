"""Deterministic text normalization for zero-PII and guardrail checks."""

from __future__ import annotations

import re
import unicodedata

# Zero-width and invisible formatting characters commonly used for obfuscation.
_ZERO_WIDTH_CHARS: str = (
    "\u200b\u200c\u200d\u200e\u200f"
    "\ufeff\u2060\u00ad\u180e"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069"
)
_ZERO_WIDTH_RE = re.compile(f"[{re.escape(_ZERO_WIDTH_CHARS)}]")

# Unicode dash variants normalized to ASCII hyphen-minus.
_DASH_TRANSLATION = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
    }
)

# Indic and Arabic-Indic digit blocks folded to ASCII 0-9.
_DIGIT_RANGES: tuple[int, ...] = (
    0x0966,  # Devanagari
    0x09E6,  # Bengali
    0x0A66,  # Gurmukhi
    0x0AE6,  # Gujarati
    0x0B66,  # Oriya
    0x0BE6,  # Tamil
    0x0C66,  # Telugu
    0x0CE6,  # Kannada
    0x0D66,  # Malayalam
    0x0660,  # Arabic-Indic
    0x06F0,  # Extended Arabic-Indic
    0xFF10,  # Full-width ASCII digits
)
_DIGIT_TRANSLATION: dict[int, str] = {}
for _base in _DIGIT_RANGES:
    for _offset in range(10):
        _DIGIT_TRANSLATION[_base + _offset] = str(_offset)

# Collapses separators between single-character tokens (e.g., "A B 1 2" -> "AB12").
_SINGLE_CHAR_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z0-9][\s\-]+){2,}[A-Za-z0-9](?![A-Za-z0-9])"
)


def strip_zero_width(text: str) -> str:
    """Remove zero-width and invisible formatting characters."""
    return _ZERO_WIDTH_RE.sub("", text)


def fold_digits(text: str) -> str:
    """Fold non-ASCII decimal digits (Devanagari, regional Indic, Arabic-Indic) to ASCII 0-9."""
    return text.translate(_DIGIT_TRANSLATION)


def normalize_text(text: str) -> str:
    """Apply NFKC, zero-width stripping, dash normalization, and digit folding."""
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", text)
    cleaned = strip_zero_width(nfkc).translate(_DASH_TRANSLATION)
    return fold_digits(cleaned)


def collapse_separators(text: str) -> str:
    """Collapse runs of single-character tokens separated by spaces or hyphens."""
    normalized = normalize_text(text)

    def _compact(match: re.Match[str]) -> str:
        return re.sub(r"[\s\-]+", "", match.group(0))

    return _SINGLE_CHAR_RUN_RE.sub(_compact, normalized)
