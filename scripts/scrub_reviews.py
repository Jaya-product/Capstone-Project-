"""Pre-ingestion PII scrub and aggregate profiler for Play Store reviews (Step 0.4).

Reads data_private/reviews_original.csv, redacts PII (phone, email, UPI ID, PAN,
Aadhaar, account-like numbers, OTPs), deduplicates review_id, validates ratings,
writes data/raw/reviews/groww_reviews_clean.csv, and emits a text-free summary
to data/raw/reviews/reviews_profile.md.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

RAW_INPUT = Path("data_private/reviews_original.csv")
CLEAN_OUTPUT = Path("data/raw/reviews/groww_reviews_clean.csv")
PROFILE_OUTPUT = Path("data/raw/reviews/reviews_profile.md")
MIN_REVIEW_CHARS = 20

ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UPI_RE = re.compile(
    r"\b[A-Za-z0-9._-]{2,}@(?:ok(?:axis|icici|hdfcbank|sbi)|ybl|ibl|axl|paytm|upi|apl|waicici|fbl|kotak|indus|federal)\b",
    re.IGNORECASE,
)
PAN_RE = re.compile(r"\b[A-Z]{5}[\s-]*\d{4}[\s-]*[A-Z]\b")
AADHAAR_RE = re.compile(
    r"(?<!\d)(?:\d{4}[\s-]*\d{4}[\s-]*\d{4}|[Xx*]{4}[\s-]*[Xx*]{4}[\s-]*\d{4})(?!\d)"
)
ACCOUNT_CUE_RE = re.compile(
    r"(?i)\b(account|acct|a/c|ac\s*no|folio|demat|bank|khata)\b[^0-9]{0,20}(\d[\d\s-]{7,20}\d)"
)
LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{9,18}(?!\d)")
OTP_CUE_RE = re.compile(r"(?i)\b(otp|pin|verification\s*code|passcode)\b[^0-9]{0,15}(\d{4,8})\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = ZERO_WIDTH_RE.sub("", text)
    return text.translate(DEVANAGARI_DIGITS)


def scrub_pii(text: str) -> tuple[str, Counter[str]]:
    counts: Counter[str] = Counter()
    cleaned = normalize_text(text)

    for label, pattern in [
        ("EMAIL", EMAIL_RE),
        ("UPI", UPI_RE),
        ("PAN", PAN_RE),
        ("AADHAAR", AADHAAR_RE),
        ("PHONE", PHONE_RE),
    ]:
        cleaned, n = pattern.subn(f"[REDACTED_{label}]", cleaned)
        if n:
            counts[label] += n

    def _acct_sub(match: re.Match[str]) -> str:
        counts["ACCOUNT"] += 1
        return f"{match.group(1)} [REDACTED_ACCOUNT]"

    cleaned = ACCOUNT_CUE_RE.sub(_acct_sub, cleaned)

    def _otp_sub(match: re.Match[str]) -> str:
        counts["OTP"] += 1
        return f"{match.group(1)} [REDACTED_OTP]"

    cleaned = OTP_CUE_RE.sub(_otp_sub, cleaned)

    cleaned, n_long = LONG_DIGITS_RE.subn("[REDACTED_NUMBER]", cleaned)
    if n_long:
        counts["LONG_NUMBER"] += n_long

    return cleaned, counts


def is_non_english_heavy(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return True
    ascii_letters = sum(1 for ch in letters if ch.isascii())
    return (ascii_letters / len(letters)) < 0.7


def main() -> None:
    if not RAW_INPUT.exists():
        raise FileNotFoundError(f"Missing raw reviews file: {RAW_INPUT}")

    CLEAN_OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    seen_ids: set[str] = set()
    rows: list[dict[str, str]] = []
    redaction_totals: Counter[str] = Counter()
    redacted_rows = 0
    dropped_invalid = 0
    duplicates = 0

    with RAW_INPUT.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            rid = (raw.get("review_id") or "").strip()
            if not rid:
                dropped_invalid += 1
                continue
            if rid in seen_ids:
                duplicates += 1
                continue

            try:
                rating = int(str(raw.get("rating", "")).strip())
            except ValueError:
                dropped_invalid += 1
                continue
            if rating < 1 or rating > 5:
                dropped_invalid += 1
                continue

            raw_text = (raw.get("review_text") or "").strip()
            if not raw_text:
                dropped_invalid += 1
                continue

            dt_raw = (raw.get("created_at") or "").strip()
            try:
                dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
            except ValueError:
                dropped_invalid += 1
                continue

            seen_ids.add(rid)
            cleaned_text, row_counts = scrub_pii(raw_text)
            if row_counts:
                redacted_rows += 1
                redaction_totals.update(row_counts)

            rows.append(
                {
                    "review_id": rid,
                    "rating": str(rating),
                    "review_text": cleaned_text,
                    "created_at": dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "_dt": dt.isoformat(),
                }
            )

    rows.sort(key=lambda r: r["_dt"])

    with CLEAN_OUTPUT.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["review_id", "rating", "review_text", "created_at"]
        )
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "review_id": r["review_id"],
                    "rating": r["rating"],
                    "review_text": r["review_text"],
                    "created_at": r["created_at"],
                }
            )

    # Profile generation (aggregate counts & dates ONLY — zero review text)
    dts = [datetime.fromisoformat(r["_dt"]) for r in rows]
    max_dt = max(dts)
    min_dt = min(dts)
    # Partition latest 12 weeks ending at max_dt (W01 = oldest, W12 = newest)
    week_buckets: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        dt = datetime.fromisoformat(r["_dt"])
        days_from_end = (max_dt.date() - dt.date()).days
        week_idx_from_end = min(11, max(0, days_from_end // 7))
        week_num = 12 - week_idx_from_end
        week_buckets[f"W{week_num:02d}"].append(r)

    short_total = sum(1 for r in rows if len(r["review_text"]) < MIN_REVIEW_CHARS)
    non_en_total = sum(1 for r in rows if is_non_english_heavy(r["review_text"]))
    rating_dist = Counter(r["rating"] for r in rows)

    short_pct = (short_total / len(rows) * 100) if rows else 0.0
    non_en_pct = (non_en_total / len(rows) * 100) if rows else 0.0
    lines = [
        "# Groww Play Store Reviews Profile (Scrubbed Dataset)",
        "",
        "Aggregate statistics only. **Contains zero review text.**",
        "",
        "## Summary",
        f"- Clean rows committed: **{len(rows)}**",
        f"- Duplicates removed: **{duplicates}**",
        f"- Invalid rows dropped: **{dropped_invalid}**",
        f"- Date range: `{min_dt.strftime('%Y-%m-%d')}` to `{max_dt.strftime('%Y-%m-%d')}`",
        f"- Rows with PII redacted: **{redacted_rows}**",
        f"- Short rows (`< {MIN_REVIEW_CHARS}` chars): **{short_total}** ({short_pct:.1f}%)",
        f"- Non-English / symbol-heavy rows: **{non_en_total}** ({non_en_pct:.1f}%)",
        "",
        "## Rating Distribution",
        "| Rating | Count |",
        "| :---: | ---: |",
    ]
    for star in ("1", "2", "3", "4", "5"):
        lines.append(f"| {star}★ | {rating_dist.get(star, 0)} |")

    lines.extend(
        [
            "",
            "## Redaction Counts by Category",
            "| Category | Matches Redacted |",
            "| :--- | ---: |",
        ]
    )
    if redaction_totals:
        for cat, cnt in sorted(redaction_totals.items()):
            lines.append(f"| {cat} | {cnt} |")
    else:
        lines.append("| None | 0 |")

    lines.extend(
        [
            "",
            "## Weekly Buckets (W01–W12)",
            (
                f"| Week | Start Date | End Date | Total Rows | "
                f"Short (`<{MIN_REVIEW_CHARS}` chars) | Non-English/Emoji | 1–2★ Count |"
            ),
            "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
        ]
    )

    for w in range(1, 13):
        label = f"W{w:02d}"
        bucket = week_buckets.get(label, [])
        days_back_end = (12 - w) * 7
        days_back_start = days_back_end + 6
        w_end = max_dt.date() - timedelta(days=days_back_end)
        w_start = max_dt.date() - timedelta(days=days_back_start)
        short_w = sum(1 for r in bucket if len(r["review_text"]) < MIN_REVIEW_CHARS)
        non_en_w = sum(1 for r in bucket if is_non_english_heavy(r["review_text"]))
        low_star_w = sum(1 for r in bucket if int(r["rating"]) <= 2)
        lines.append(
            f"| {label} | {w_start.isoformat()} | {w_end.isoformat()} | "
            f"{len(bucket)} | {short_w} | {non_en_w} | {low_star_w} |"
        )

    PROFILE_OUTPUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {len(rows)} clean rows to {CLEAN_OUTPUT} and summary to {PROFILE_OUTPUT}")


if __name__ == "__main__":
    main()
