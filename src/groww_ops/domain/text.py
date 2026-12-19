"""Shared domain text tokenization helpers."""

from __future__ import annotations

import re
import uuid

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "my",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "via",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)

_TOKEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ter": ("expense", "ratio"),
    "expense": ("ter",),
    "cas": ("consolidated", "account", "statement"),
    "kyc": ("know", "customer"),
    "elss": ("tax", "saver", "lock"),
    "sip": ("systematic", "investment", "plan"),
    "redemption": ("redeem", "withdraw", "withdrawal"),
    "redeem": ("redemption", "withdraw", "withdrawal"),
    "withdraw": ("withdrawal", "redeem", "redemption"),
    "withdrawal": ("withdraw", "redeem", "redemption"),
    "autopay": ("mandate", "otp"),
    "nav": ("net", "asset", "value"),
    "grievance": ("complaint", "complaints", "redress", "redressal", "scores"),
    "complaint": ("grievance", "redress", "redressal"),
    "complaints": ("grievance", "redress", "redressal"),
    # Hinglish / Play Store review synonyms for anchored clustering
    "paisa": ("money", "payment", "payments", "withdraw", "withdrawal"),
    "paise": ("money", "payment", "payments", "withdraw", "withdrawal"),
    "nikalna": ("withdraw", "withdrawal", "redeem", "payout"),
    "nikaal": ("withdraw", "withdrawal", "redeem", "payout"),
    "nikal": ("withdraw", "withdrawal", "redeem"),
    "kat": ("deducted", "debit", "payment", "autopay"),
    "kata": ("deducted", "debit", "payment", "autopay"),
    "khata": ("account", "demat", "onboarding"),
    "shuru": ("start", "onboarding", "register", "open"),
    "chalu": ("start", "onboarding", "open"),
    "hisab": ("statement", "ledger", "report", "cas"),
    "ruk": ("stuck", "pending", "failed"),
    "upi": ("autopay", "mandate", "payments", "payment"),
    "gpay": ("upi", "payments", "payment"),
    "phonepe": ("upi", "payments", "payment"),
    "paytm": ("upi", "payments", "payment"),
    "aadhar": ("aadhaar", "kyc"),
    "ckyc": ("kyc",),
    "kra": ("kyc",),
}


def tokenize_bm25(text: str, *, expand_synonyms: bool = False) -> list[str]:
    """Tokenize text for BM25 indexing/querying with optional domain synonym expansion."""
    raw_tokens = re.findall(r"[a-z0-9]+(?:\.[a-z0-9]+)?", text.lower())
    tokens: list[str] = []
    for tok in raw_tokens:
        if len(tok) <= 1 or tok in _STOPWORDS:
            continue
        tokens.append(tok)
        if expand_synonyms and tok in _TOKEN_SYNONYMS:
            tokens.extend(_TOKEN_SYNONYMS[tok])
    return tokens


def generate_safe_id(prefix: str) -> str:
    """Generate a unique ID guaranteed not to collide with PAN/Aadhaar/Phone patterns."""
    raw = uuid.uuid4().hex
    return f"{prefix}-{raw[:3]}z{raw[3:6]}9q{raw[6:9]}"
