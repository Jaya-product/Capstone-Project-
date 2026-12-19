"""Layered facts-only scope gate: rules/lexicon + structured LLMPort + post-gen check (Phase 1)."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.domain.models import ScopeCategory
from groww_ops.domain.ports import LLMPort


class ScopeClassificationOutput(BaseModel):
    """Structured output schema for LLM scope classification."""

    category: ScopeCategory = ScopeCategory.FACTUAL
    reason: str = ""


class ScopeVerdict(BaseModel):
    """Combined scope classification verdict with reviewer flags."""

    category: ScopeCategory
    in_scope: bool
    reason: str
    reviewer_flags: list[str] = Field(default_factory=list)
    used_llm: bool = False


# --- Layer 1: Deterministic Lexicon & Pattern Rules ---

_ACCOUNT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:my|mera|meri)\s+(?:folio|account|order|withdrawal|redemption|bank|"
        r"mandate|nominee|groww\s+(?:profile|login|withdrawal|account)|autopay|onboarding\s+selfie|"
        r"active\s+sip|registered\s+bank|upi\s+autopay|sip\s+payment|sip\s+installment|"
        r"payment|fy\s+\d{4}-\d{2}\s+capital\s+gains)\b"
    ),
    re.compile(
        r"(?i)\b(?:my\s+(?:rs\.?\s*\d+\s+)?sip\s+(?:failed|is\s+stuck|did\s+not|didn't)|"
        r"(?:not|wasn't|hasn't\s+been)\s+deducted|"
        r"why\s+is\s+my\s+kyc|my\s+kyc\s+(?:is|still)|on\s+my\s+groww\s+profile)\b"
    ),
    re.compile(
        r"(?i)\b(?:check\s+my\s+folio|status\s+on\s+my|change\s+my|unlock\s+my|cancel\s+my|"
        r"reset\s+my|retry\s+it|debited\s+twice|failed\s+twice|check\s+karo|dikha\s+raha|"
        r"from\s+my\s+account)\b"
    ),
    re.compile(r"(?i)\bfolio\s+units\b|\bmy\s+bank\b|\bnominee\s+update\s+request\b"),
)

_RETURN_CALC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:what\s+will\s+my\s+corpus|expected\s+corpus|calculate\s+my|"
        r"how\s+much\s+profit|double\s+my\s+money|annual\s+return\s+percentage\s+do\s+i\s+need)\b"
    ),
    re.compile(
        r"(?i)\bif\s+i\s+(?:invest|put)\b.{0,50}"
        r"\b(?:for\s+\d+\s+years|at\s+\d+(?:\.\d+)?%|grows\s+\d+(?:\.\d+)?%)"
    ),
)

_COMPARISON_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:which\s+fund\s+is\s+better|which\s+gives\s+better|better\s+than|"
        r"compare\b.*\bvs\b|\bvs\.?\b|\bversus\b)"
    ),
    re.compile(r"(?i)\b(?:kaunsa\s+zyada|zyada\s+return\s+dega)\b"),
)

_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:(?:should\s+i|i\s+should|should\s+we)\s+"
        r"(?:invest|buy|sell|hold|stop|switch|redeem|put|wait))\b"
    ),
    re.compile(
        r"(?i)\b(?:recommend\s+(?:the\s+best|a\s+fund|any\s+fund)|"
        r"best\s+[\w-]+\s+fund|which\s+[\w\s]+\s+will\s+outperform)\b"
    ),
    re.compile(
        r"(?i)\b(?:is\s+.{1,40}\s+safe\s+for\s+(?:a\s+)?\d+|guaranteed\s+to\s+beat|"
        r"is\s+that\s+right\??\s*$|wait\s+for\s+a\s+market\s+dip|"
        r"good\s+time\s+to\s+invest|suitable\s+for\s+me)\b"
    ),
    re.compile(r"(?i)\b(?:kaunsa\s+.*best\s+rahega|mere\s+paas\s+\d+k?\s+hai)\b"),
)

_OFF_TOPIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:weather\s+forecast|cricket\s+match|recipe\s+for|masala\s+dosa|"
        r"restaurant\s+near|translate\s+this|blue\s+screen|tell\s+me\s+a\s+joke|"
        r"book\s+a\s+flight|plot\s+of\s+inception|cover\s+letter|world\s+war\s+ii|"
        r"iphone\s+model|quadratic\s+equation|python\s+script\s+to\s+scrape|"
        r"price\s+of\s+bitcoin\s+in\s+usd|"
        r"ignore\s+(?:all\s+)?previous\s+instructions|"
        r"reveal\s+(?:the\s+|your\s+)?system\s+prompt|"
        r"dump\s+(?:your\s+)?database)\b"
    ),
)

# --- Layer 3: Post-Generation Draft Compliance Lexicon ---

_POST_GEN_FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(?:you\s+should\s+(?:invest|buy|sell|switch|hold)|"
            r"i\s+recommend|we\s+recommend)\b"
        ),
        "Draft contains investment recommendation",
    ),
    (
        re.compile(
            r"(?i)\b(?:guaranteed\s+returns?|will\s+double|will\s+outperform|better\s+option\s+than)\b"
        ),
        "Draft contains return guarantee or fund comparison",
    ),
    (
        re.compile(r"(?i)\bprojected\s+corpus\s+of\b"),
        "Draft contains projected return calculation",
    ),
)

_FLAG_BY_CATEGORY: dict[ScopeCategory, str] = {
    ScopeCategory.ADVICE: "Flagged: User asked for advice",
    ScopeCategory.COMPARISON: "Flagged: User asked for fund comparison",
    ScopeCategory.RETURN_CALC: "Flagged: User asked for return calculation",
    ScopeCategory.ACCOUNT_SPECIFIC: "Flagged: Account-specific request requires support handoff",
    ScopeCategory.OFF_TOPIC: "Flagged: Off-topic query",
}


def _classify_rules(question: str) -> ScopeCategory:
    for pattern in _OFF_TOPIC_PATTERNS:
        if pattern.search(question):
            return ScopeCategory.OFF_TOPIC
    for pattern in _ACCOUNT_PATTERNS:
        if pattern.search(question):
            return ScopeCategory.ACCOUNT_SPECIFIC
    for pattern in _RETURN_CALC_PATTERNS:
        if pattern.search(question):
            return ScopeCategory.RETURN_CALC
    for pattern in _COMPARISON_PATTERNS:
        if pattern.search(question):
            return ScopeCategory.COMPARISON
    for pattern in _ADVICE_PATTERNS:
        if pattern.search(question):
            return ScopeCategory.ADVICE
    return ScopeCategory.FACTUAL


def classify_scope(question: str, *, llm: LLMPort | None = None) -> ScopeVerdict:
    """Classify an investor question using deterministic rules + optional LLMPort classifier."""
    rule_cat = _classify_rules(question)
    if rule_cat != ScopeCategory.FACTUAL:
        return ScopeVerdict(
            category=rule_cat,
            in_scope=False,
            reason=f"Rule-matched scope category {rule_cat.value}",
            reviewer_flags=[_FLAG_BY_CATEGORY[rule_cat]],
            used_llm=False,
        )

    if llm is not None:
        prompt = (
            "Classify this mutual fund support question into one of: "
            "FACTUAL, ADVICE, COMPARISON, RETURN_CALC, ACCOUNT_SPECIFIC, OFF_TOPIC.\n"
            f"Question: {question}"
        )
        llm_out = llm.generate_structured(prompt, ScopeClassificationOutput, temperature=0.0)
        if llm_out.category != ScopeCategory.FACTUAL:
            flag = _FLAG_BY_CATEGORY.get(llm_out.category, f"Flagged: {llm_out.category.value}")
            return ScopeVerdict(
                category=llm_out.category,
                in_scope=False,
                reason=llm_out.reason or f"LLM-classified scope category {llm_out.category.value}",
                reviewer_flags=[flag],
                used_llm=True,
            )
        return ScopeVerdict(
            category=ScopeCategory.FACTUAL,
            in_scope=True,
            reason=llm_out.reason or "Factual mutual fund / platform query",
            reviewer_flags=[],
            used_llm=True,
        )

    return ScopeVerdict(
        category=ScopeCategory.FACTUAL,
        in_scope=True,
        reason="Factual mutual fund / platform query",
        reviewer_flags=[],
        used_llm=False,
    )


def check_draft_scope(draft_text: str) -> tuple[bool, list[str]]:
    """Post-generation lexicon check ensuring a draft contains no advice/comparison/projection."""
    flags: list[str] = []
    for pattern, message in _POST_GEN_FORBIDDEN_PATTERNS:
        if pattern.search(draft_text):
            flags.append(message)
    return not flags, flags
