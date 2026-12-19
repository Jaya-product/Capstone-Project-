"""Anchored embedding clustering into the 5 fixed themes (Phase 4, D11)."""

from __future__ import annotations

import math
import random
import re
from collections import Counter

from pydantic import BaseModel, Field

from groww_ops.config import FIXED_THEMES, MAX_THEMES
from groww_ops.domain.models import Review, Theme
from groww_ops.domain.ports import EmbedderPort, LLMPort
from groww_ops.domain.text import generate_safe_id, tokenize_bm25
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.sentences import split_sentences

# Rich English + Hinglish anchor descriptions for the 5 fixed themes (D11).
THEME_ANCHORS: dict[str, str] = {
    "onboarding": (
        "account opening onboarding signup register login biometric pin demat "
        "app crash open update interface customer care support helpdesk khata shuru chalu"
    ),
    "KYC": (
        "kyc know your customer ckyc kra pan aadhaar aadhar verification video kyc "
        "rekyc document upload approve pending rejected identity"
    ),
    "payments": (
        "payment payments upi autopay mandate sip failed money deducted bank debit "
        "gpay phonepe paytm transaction order charge brokerage fee paisa paise kat kata ruk"
    ),
    "statements": (
        "statement statements cas consolidated account statement capital gains tax report "
        "pnl ledger portfolio download pdf history holdings accuracy hisab"
    ),
    "withdrawals": (
        "withdrawal withdraw withdrawals redeem redemption sell payout bank credit pending "
        "delay instant withdrawal groww balance refund settlement nikalna nikaal nikal"
    ),
}

_THEME_LEXICON: dict[str, tuple[str, ...]] = {
    "onboarding": (
        "open",
        "opening",
        "onboarding",
        "signup",
        "register",
        "login",
        "biometric",
        "demat",
        "crash",
        "crashing",
        "hanging",
        "slow",
        "update",
        "customer care",
        "customer support",
        "support",
        "interface",
        "beginner",
        "understand",
        "khata",
        "shuru",
        "chalu",
    ),
    "KYC": (
        "kyc",
        "ckyc",
        "kra",
        "pan",
        "aadhaar",
        "aadhar",
        "verification",
        "verify",
        "rekyc",
        "document",
    ),
    "payments": (
        "payment",
        "payments",
        "upi",
        "autopay",
        "mandate",
        "sip",
        "deducted",
        "debit",
        "gpay",
        "phonepe",
        "paytm",
        "brokerage",
        "charges",
        "charge",
        "fee",
        "paisa",
        "paise",
        "kat",
        "kata",
        "failed",
    ),
    "statements": (
        "statement",
        "statements",
        "cas",
        "capital gains",
        "tax",
        "report",
        "pnl",
        "p&l",
        "ledger",
        "portfolio",
        "history",
        "download",
        "hisab",
        "chart",
    ),
    "withdrawals": (
        "withdraw",
        "withdrawal",
        "withdrawals",
        "redeem",
        "redemption",
        "payout",
        "bank credit",
        "groww balance",
        "refund",
        "settlement",
        "instant withdrawal",
        "delay",
        "nikalna",
        "nikaal",
        "nikal",
    ),
}


class ThemeConfusionOutput(BaseModel):
    """Structured LLM output for theme confusion summary only (never assigns themes)."""

    confusion_summary: str = Field(default="")


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _lexicon_boost(text: str, theme: str) -> float:
    low = text.lower()
    hits = 0
    for kw in _THEME_LEXICON.get(theme, ()):
        if " " in kw:
            if kw in low:
                hits += 1
        elif re.search(rf"\b{re.escape(kw)}\b", low):
            hits += 1
    return min(0.60, hits * 0.22)


def _deterministic_confusion_summary(
    theme_name: str,
    theme_reviews: list[Review],
) -> str:
    if not theme_reviews:
        return f"No clusterable reviews were assigned to {theme_name} this week."

    low_star = sum(1 for r in theme_reviews if r.rating <= 2)
    avg_rating = sum(r.rating for r in theme_reviews) / len(theme_reviews)

    cue_counts: Counter[str] = Counter()
    kws = _THEME_LEXICON.get(theme_name, ())
    focus_reviews = [r for r in theme_reviews if r.rating <= 2] or theme_reviews
    for rev in focus_reviews:
        low = rev.sanitized_text.lower()
        toks = set(tokenize_bm25(low, expand_synonyms=False))
        for kw in kws:
            if (" " in kw and kw in low) or kw in toks:
                cue_counts[kw] += 1

    top_cues = [kw for kw, _ in cue_counts.most_common(3)]
    cue_phrase = ", ".join(top_cues) if top_cues else f"{theme_name} experience"
    return (
        f"Cluster '{theme_name}' contains {len(theme_reviews)} reviews "
        f"({low_star} low-rating 1-2 star, avg {avg_rating:.1f}/5), "
        f"concentrated around {cue_phrase}."
    )


def _summarize_theme_confusion(
    theme_name: str,
    theme_reviews: list[Review],
    *,
    llm: LLMPort | None,
) -> str:
    fallback = _deterministic_confusion_summary(theme_name, theme_reviews)
    if llm is None or not theme_reviews:
        return fallback

    # Provide only anonymized low-star snippets; never copy raw quotes or PII into summary.
    sample_pool = sorted(
        theme_reviews,
        key=lambda r: (r.rating, -len(r.sanitized_text), r.review_id),
    )
    samples = [r.sanitized_text[:180] for r in sample_pool[:6] if r.quote_eligible]
    if not samples:
        return fallback

    prompt = (
        f"Theme: {theme_name}\n"
        f"Review count: {len(theme_reviews)}\n"
        "Summarize the core user confusion/friction in 1 concise complete sentence "
        "(under 22 words, no PII, no invented numbers, no direct quotes):\n"
        + "\n".join(f"- {s}" for s in samples)
    )
    out = llm.generate_structured(
        prompt,
        ThemeConfusionOutput,
        system="You summarize Play Store feedback themes in one complete sentence.",
        temperature=0.0,
    )
    candidate = " ".join(out.confusion_summary.split()).strip()
    if candidate and not detect_pii(candidate).has_pii:
        sents = [s.strip() for s in split_sentences(candidate) if s.strip()]
        kept: list[str] = []
        for sent in sents:
            joined = " ".join([*kept, sent])
            if len(joined) <= 240:
                kept.append(sent)
            else:
                break
        if kept:
            final = " ".join(kept)
            return final if final[-1] in ".!?" else f"{final}."
        # Single sentence exceeded 240 chars: trim at whole-word boundary and end sentence.
        words = candidate.split()
        clipped_words: list[str] = []
        for w in words:
            if len(" ".join([*clipped_words, w])) > 235:
                break
            clipped_words.append(w)
        if clipped_words:
            return " ".join(clipped_words).rstrip(",;:-") + "."
    return fallback


def cluster_reviews(
    reviews: list[Review],
    *,
    run_id: str,
    embedder: EmbedderPort,
    llm: LLMPort | None = None,
    seed: int = 42,
    anchors: tuple[str, ...] = FIXED_THEMES,
) -> list[Theme]:
    """Deterministically assign clusterable reviews into <= MAX_THEMES fixed anchors (D11).

    Identical review list + embedder + seed always yields identical theme assignments.
    """
    active_anchors = tuple(anchors[:MAX_THEMES])
    if not active_anchors:
        return []

    ordered_reviews = sorted(reviews, key=lambda r: (r.review_date, r.review_id))
    anchor_texts = [THEME_ANCHORS.get(name, name) for name in active_anchors]
    anchor_vecs = embedder.embed_texts(anchor_texts)

    review_vecs = (
        embedder.embed_texts([r.sanitized_text for r in ordered_reviews])
        if ordered_reviews
        else []
    )

    rng = random.Random(seed)
    grouped: dict[str, list[Review]] = {name: [] for name in active_anchors}

    for rev, rvec in zip(ordered_reviews, review_vecs, strict=True):
        scored: list[tuple[float, float, str]] = []
        for idx, name in enumerate(active_anchors):
            sim = _cosine_similarity(rvec, anchor_vecs[idx])
            boost = _lexicon_boost(rev.sanitized_text, name)
            total = sim + boost
            # Deterministic tiny jitter keyed by seed only to break exact numerical ties.
            tie = rng.random() * 1e-9
            scored.append((round(total, 8), tie, name))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        chosen_theme = scored[0][2]
        grouped[chosen_theme].append(rev)

    themes: list[Theme] = []
    for idx, name in enumerate(active_anchors, start=1):
        assigned = grouped[name]
        if not assigned:
            continue
        summary = _summarize_theme_confusion(name, assigned, llm=llm)
        themes.append(
            Theme(
                id=generate_safe_id("TH"),
                run_id=run_id,
                theme_name=name,
                rank=idx,
                review_count=len(assigned),
                review_ids=[r.review_id for r in assigned],
                confusion_summary=summary,
            )
        )

    return themes[:MAX_THEMES]
