"""Generate data/data_quality_report.md with counts-only QA checks (zero review text)."""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from groww_ops.config import MIN_REVIEW_CHARS

REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEWS_CSV = REPO_ROOT / "data" / "raw" / "reviews" / "groww_reviews_clean.csv"
MANIFEST_YAML = REPO_ROOT / "data" / "raw" / "sources" / "manifest.yaml"
SNAPSHOTS_DIR = REPO_ROOT / "data" / "raw" / "sources" / "snapshots"
SEED_QUESTIONS_CSV = REPO_ROOT / "data" / "raw" / "questions" / "seed_questions.csv"
RETRIEVAL_LABELS_CSV = REPO_ROOT / "data" / "raw" / "eval" / "retrieval_labels.csv"
REPORT_OUT = REPO_ROOT / "data" / "data_quality_report.md"

ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
REDACTED_TOKEN_RE = re.compile(r"\[REDACTED_[A-Z_]+\]")

# PII scan patterns
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UPI_RE = re.compile(
    r"\b[A-Za-z0-9._-]{2,}@(?:ok(?:axis|icici|hdfcbank|sbi)|ybl|ibl|axl|paytm|upi|apl|waicici|fbl|kotak|indus|federal)\b",
    re.IGNORECASE,
)
PAN_RE = re.compile(r"\b[A-Z]{5}[\s-]*\d{4}[\s-]*[A-Z]\b")
AADHAAR_RE = re.compile(
    r"(?<!\d)(?:\d{4}[\s-]*\d{4}[\s-]*\d{4}|[Xx*]{4}[\s-]*[Xx*]{4}[\s-]*\d{4})(?!\d)"
)
LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{9,18}(?!\d)")

# Key answer phrases expected on each target page for retrieval_labels.csv
TOPIC_KEY_PHRASES: dict[str, tuple[str, ...]] = {
    "expense_ratio": ("expense ratio", "total expense ratio", "ter"),
    "exit_load": ("exit load",),
    "benchmark": ("benchmark",),
    "lock_in": ("lock-in", "lock in", "3 years", "three years"),
    "KYC": ("kyc", "know your customer"),
    "statements": ("consolidated account statement", "capital gains statement", "statement"),
    "payments": ("autopay", "mandate", "otp"),
    "withdrawals": ("redeem", "redemption", "withdraw", "withdrawal"),
}


def normalize_for_scan(text: str) -> str:
    text = REDACTED_TOKEN_RE.sub(" ", text)
    text = unicodedata.normalize("NFKC", text)
    text = ZERO_WIDTH_RE.sub("", text)
    return text.translate(DEVANAGARI_DIGITS)


def classify_script(text: str) -> str:
    has_ascii_alpha = False
    has_devanagari = False
    has_other_alpha = False

    for ch in text:
        if not ch.isalpha():
            continue
        code = ord(ch)
        if ch.isascii():
            has_ascii_alpha = True
        elif 0x0900 <= code <= 0x097F:
            has_devanagari = True
        else:
            has_other_alpha = True

    if not (has_ascii_alpha or has_devanagari or has_other_alpha):
        return "Emoji / Symbol / Numeric Only"
    if has_ascii_alpha and not has_devanagari and not has_other_alpha:
        return "Latin / ASCII (English / Hinglish)"
    if has_devanagari and not has_ascii_alpha and not has_other_alpha:
        return "Devanagari (Hindi)"
    if has_ascii_alpha and (has_devanagari or has_other_alpha):
        return "Mixed Script (Latin + Indic/Other)"
    return "Other Non-Latin Script"


def inspect_reviews(failures: list[str]) -> list[str]:
    with REVIEWS_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    total = len(rows)
    seen_ids: set[str] = set()
    dup_ids = 0
    seen_texts: Counter[str] = Counter()
    short_count = 0
    script_counts: Counter[str] = Counter()
    pii_row_hits: Counter[str] = Counter()
    redacted_marker_counts: Counter[str] = Counter()
    parsed_rows: list[tuple[datetime, dict[str, str]]] = []

    for row in rows:
        rid = (row.get("review_id") or "").strip()
        if rid in seen_ids:
            dup_ids += 1
        seen_ids.add(rid)

        text = row.get("review_text") or ""
        seen_texts[text.strip().lower()] += 1
        if len(text) < MIN_REVIEW_CHARS:
            short_count += 1

        script_counts[classify_script(text)] += 1

        for marker in REDACTED_TOKEN_RE.findall(text):
            redacted_marker_counts[marker] += 1

        scanned = normalize_for_scan(text)
        if PHONE_RE.search(scanned):
            pii_row_hits["phone"] += 1
        if EMAIL_RE.search(scanned):
            pii_row_hits["email"] += 1
        if UPI_RE.search(scanned):
            pii_row_hits["upi"] += 1
        if PAN_RE.search(scanned):
            pii_row_hits["pan"] += 1
        if AADHAAR_RE.search(scanned):
            pii_row_hits["aadhaar"] += 1
        if LONG_DIGITS_RE.search(scanned):
            pii_row_hits["long_digit_strings"] += 1

        dt = datetime.fromisoformat(row["created_at"])
        parsed_rows.append((dt, row))

    exact_text_dups = sum(cnt - 1 for cnt in seen_texts.values() if cnt > 1)
    short_pct = (short_count / total * 100) if total else 0.0

    if dup_ids > 0:
        failures.append(f"Reviews: {dup_ids} duplicate review_id rows found in clean CSV")
    for pii_cat in ("phone", "email", "upi", "pan", "aadhaar", "long_digit_strings"):
        if pii_row_hits[pii_cat] > 0:
            failures.append(
                f"Reviews PII leak: {pii_row_hits[pii_cat]} rows matched '{pii_cat}' in clean CSV"
            )

    max_dt = max(dt for dt, _ in parsed_rows)
    min_dt = min(dt for dt, _ in parsed_rows)
    week_counts: dict[str, int] = defaultdict(int)
    for dt, _ in parsed_rows:
        days_from_end = (max_dt.date() - dt.date()).days
        week_idx_from_end = min(11, max(0, days_from_end // 7))
        week_num = 12 - week_idx_from_end
        week_counts[f"W{week_num:02d}"] += 1

    lines = [
        "## 1. Play Store Reviews (`groww_reviews_clean.csv`)",
        "",
        "*Aggregate counts only — zero review text included.*",
        "",
        f"- **Total clean reviews:** {total}",
        f"- **Date range:** `{min_dt.strftime('%Y-%m-%d')}` to `{max_dt.strftime('%Y-%m-%d')}`",
        f"- **Duplicate `review_id` count:** {dup_ids}",
        f"- **Repeated identical normalized text rows:** {exact_text_dups}",
        (
            f"- **Under minimum length (`< {MIN_REVIEW_CHARS}` chars):** "
            f"{short_count} ({short_pct:.1f}%)"
        ),
        "",
        "### Reviews per Week (`W01–W12`)",
        "| Week | Start Date | End Date | Review Count |",
        "| :--- | :--- | :--- | ---: |",
    ]
    for w in range(1, 13):
        label = f"W{w:02d}"
        days_back_end = (12 - w) * 7
        days_back_start = days_back_end + 6
        w_end = max_dt.date() - timedelta(days=days_back_end)
        w_start = max_dt.date() - timedelta(days=days_back_start)
        lines.append(
            f"| {label} | {w_start.isoformat()} | {w_end.isoformat()} | {week_counts[label]} |"
        )

    lines.extend(
        [
            "",
            "### Language / Script Mix",
            "| Script Category | Row Count | Share |",
            "| :--- | ---: | ---: |",
        ]
    )
    for cat, cnt in script_counts.most_common():
        pct = (cnt / total * 100) if total else 0.0
        lines.append(f"| {cat} | {cnt} | {pct:.1f}% |")

    lines.extend(
        [
            "",
            "### PII Scan on Clean Reviews",
            "| PII Pattern | Unredacted Hits (Rows) | Pre-Scrubbed Markers Found |",
            "| :--- | ---: | ---: |",
        ]
    )
    marker_map = {
        "phone": "[REDACTED_PHONE]",
        "email": "[REDACTED_EMAIL]",
        "upi": "[REDACTED_UPI]",
        "pan": "[REDACTED_PAN]",
        "aadhaar": "[REDACTED_AADHAAR]",
        "long_digit_strings": "[REDACTED_NUMBER]",
    }
    for cat in ("phone", "email", "upi", "pan", "aadhaar", "long_digit_strings"):
        lines.append(
            f"| `{cat}` | {pii_row_hits[cat]} | {redacted_marker_counts[marker_map[cat]]} |"
        )

    return lines


def inspect_snapshots(failures: list[str]) -> list[str]:
    manifest = yaml.safe_load(MANIFEST_YAML.read_text(encoding="utf-8"))
    sources = manifest.get("sources", [])

    lines = [
        "",
        "## 2. Official Page Snapshots (`data/raw/sources/snapshots/`)",
        "",
        f"- **Total manifest sources:** {len(sources)}",
        "",
        (
            "| Source ID | Category | Required | HTML Size (B) | Text Size (B) | "
            "Readable Text | `exit load` | `expense ratio` | `benchmark` |"
        ),
        "| :--- | :--- | :---: | ---: | ---: | :---: | :---: | :---: | :---: |",
    ]

    for entry in sources:
        sid = entry["id"]
        cat = entry["category"]
        req = bool(entry.get("required", False))
        html_path = SNAPSHOTS_DIR / f"{sid}.html"
        txt_path = SNAPSHOTS_DIR / f"{sid}.txt"

        html_size = html_path.stat().st_size if html_path.exists() else 0
        txt_size = txt_path.stat().st_size if txt_path.exists() else 0
        txt_lower = txt_path.read_text(encoding="utf-8").lower() if txt_path.exists() else ""

        readable = bool(
            txt_size >= 300
            and "access denied" not in txt_lower[:300]
            and "404 not found" not in txt_lower[:300]
        )
        has_exit = "exit load" in txt_lower
        has_ter = "expense ratio" in txt_lower
        has_bench = "benchmark" in txt_lower

        if not readable:
            failures.append(f"Snapshot '{sid}' missing or lacks readable text ({txt_size} B)")
        if req and not (has_exit and has_ter and has_bench):
            missing = [
                label
                for label, ok in (
                    ("exit load", has_exit),
                    ("expense ratio", has_ter),
                    ("benchmark", has_bench),
                )
                if not ok
            ]
            failures.append(f"Required HDFC snapshot '{sid}' missing phrases: {missing}")

        lines.append(
            f"| `{sid}` | {cat} | {'Yes' if req else 'No'} | {html_size:,} | {txt_size:,} | "
            f"{'Yes' if readable else 'NO'} | {'Yes' if has_exit else 'No'} | "
            f"{'Yes' if has_ter else 'No'} | {'Yes' if has_bench else 'No'} |"
        )

    return lines


def inspect_seed_questions(failures: list[str]) -> list[str]:
    with SEED_QUESTIONS_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    cat_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    blank_outcomes: list[str] = []

    for r in rows:
        qid = (r.get("question_id") or "").strip()
        cat = (r.get("category") or "").strip()
        route = (r.get("expected_route") or "").strip()
        status = (r.get("expected_status") or "").strip()
        qtext = (r.get("question_text") or "").strip()

        cat_counts[cat or "<BLANK>"] += 1
        route_counts[route or "<BLANK>"] += 1
        status_counts[status or "<BLANK>"] += 1

        if not cat or not route or not status or not qtext:
            blank_outcomes.append(qid or "<UNKNOWN_ID>")
            failures.append(
                f"Seed question '{qid}' has blank required field(s): "
                f"category={cat!r}, expected_route={route!r}, expected_status={status!r}"
            )

    lines = [
        "",
        "## 3. Seed Questions (`seed_questions.csv`)",
        "",
        f"- **Total seed questions:** {len(rows)}",
        f"- **Rows with blank expected outcomes / fields:** {len(blank_outcomes)}",
        "",
        "### Counts per Category",
        "| Category | Count |",
        "| :--- | ---: |",
    ]
    for cat, cnt in sorted(cat_counts.items()):
        lines.append(f"| `{cat}` | {cnt} |")

    lines.extend(
        [
            "",
            "### Counts per Expected Route & Status",
            "| Expected Route | Count | Expected Status | Count |",
            "| :--- | ---: | :--- | ---: |",
        ]
    )
    route_items = sorted(route_counts.items())
    status_items = sorted(status_counts.items())
    for i in range(max(len(route_items), len(status_items))):
        r_col = f"`{route_items[i][0]}` | {route_items[i][1]}" if i < len(route_items) else " | "
        s_col = f"`{status_items[i][0]}` | {status_items[i][1]}" if i < len(status_items) else " | "
        lines.append(f"| {r_col} | {s_col} |")

    return lines


def inspect_retrieval_labels(failures: list[str]) -> list[str]:
    manifest = yaml.safe_load(MANIFEST_YAML.read_text(encoding="utf-8"))
    manifest_titles = {s["id"]: s["title"] for s in manifest.get("sources", [])}

    with RETRIEVAL_LABELS_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    if len(rows) != 20:
        failures.append(f"Retrieval labels expected 20 rows, found {len(rows)}")

    lines = [
        "",
        "## 4. 20-Question Retrieval Answer Key (`retrieval_labels.csv`)",
        "",
        f"- **Total answer-key rows:** {len(rows)}",
        "",
        "| Eval ID | Target Source | Topic | Key Phrases Checked | Matched Phrase | Status |",
        "| :--- | :--- | :--- | :--- | :--- | :---: |",
    ]

    for r in rows:
        eid = r["eval_id"]
        sid = r["expected_source_id"]
        topic = r["topic"]
        txt_path = SNAPSHOTS_DIR / f"{sid}.txt"

        if not txt_path.exists():
            failures.append(f"Answer key {eid}: target snapshot '{sid}.txt' missing")
            lines.append(f"| {eid} | `{sid}` | `{topic}` | — | — | FAIL |")
            continue

        txt_lower = txt_path.read_text(encoding="utf-8").lower()
        candidates = list(TOPIC_KEY_PHRASES.get(topic, (topic.replace("_", " ").lower(),)))

        # Also require scheme identity match when pointing to an HDFC fund page
        scheme_ok = True
        if sid.startswith("hdfc_"):
            title_words = [
                w.lower()
                for w in manifest_titles.get(sid, "").split()
                if w.lower() not in {"hdfc", "fund", "(direct", "plan)", "and", "of"}
            ]
            scheme_ok = "hdfc" in txt_lower and all(w in txt_lower for w in title_words[:2])

        matched = next((p for p in candidates if p in txt_lower), None)
        passed = bool(matched and scheme_ok)

        if not passed:
            failures.append(
                f"Answer key {eid} (`{sid}`): missing expected phrase from {candidates} "
                f"or scheme identity mismatch (scheme_ok={scheme_ok})"
            )

        lines.append(
            f"| {eid} | `{sid}` | `{topic}` | {', '.join(f'`{c}`' for c in candidates)} | "
            f"{f'`{matched}`' if matched else '—'} | {'PASS' if passed else 'FAIL'} |"
        )

    return lines


def generate_report() -> Path:
    failures: list[str] = []
    sections: list[str] = [
        "# Phase 0 Data Quality Report",
        "",
        (
            "Generated by `scripts/data_quality_report.py`. "
            "Contains counts, metrics, and pass/fail checks only (**zero review text**)."
        ),
        "",
    ]
    sections.extend(inspect_reviews(failures))
    sections.extend(inspect_snapshots(failures))
    sections.extend(inspect_seed_questions(failures))
    sections.extend(inspect_retrieval_labels(failures))

    sections.extend(["", "## 5. Failures", ""])
    if failures:
        for item in failures:
            sections.append(f"- **FAIL:** {item}")
    else:
        sections.append("- None (**0 failures** across all checks).")

    REPORT_OUT.write_text("\n".join(sections) + "\n", encoding="utf-8")
    print(f"Wrote {REPORT_OUT.relative_to(REPO_ROOT)} (failures={len(failures)})")
    return REPORT_OUT


if __name__ == "__main__":
    generate_report()
