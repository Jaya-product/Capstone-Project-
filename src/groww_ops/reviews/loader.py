"""CSV review batch loader partitioning latest 12 weeks into W01-W12 (Phase 4)."""

from __future__ import annotations

import csv
import hashlib
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

_DEFAULT_REVIEWS_CANDIDATES: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "data" / "raw" / "reviews" / "groww_reviews_clean.csv",
    Path("data/raw/reviews/groww_reviews_clean.csv"),
)


class RawReviewRow(BaseModel):
    """Single validated row parsed from groww_reviews_clean.csv."""

    review_id: str
    rating: int = Field(ge=1, le=5)
    review_text: str
    created_at: datetime
    review_date: date
    week_label: str


class LoadedWeekBatch(BaseModel):
    """A single weekly review batch (W01-W12) with file SHA-256 hash."""

    week_label: str
    file_hash: str
    rows: list[RawReviewRow]
    start_date: date | None = None
    end_date: date | None = None


def default_reviews_csv_path() -> Path:
    """Return the default path to data/raw/reviews/groww_reviews_clean.csv."""
    for candidate in _DEFAULT_REVIEWS_CANDIDATES:
        if candidate.exists():
            return candidate
    return _DEFAULT_REVIEWS_CANDIDATES[0]


def compute_file_hash(path: Path) -> str:
    """Return SHA-256 hex digest of a CSV file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_reviews_csv(
    csv_path: Path | str | None = None,
) -> tuple[str, dict[str, LoadedWeekBatch]]:
    """Parse scrubbed Play Store CSV and partition the latest 12 weeks into W01-W12.

    Preserves original review dates (`review_date`, `created_at`) and deduplicates
    duplicate `review_id` rows within the CSV.
    """
    path = Path(csv_path) if csv_path is not None else default_reviews_csv_path()
    if not path.exists():
        raise FileNotFoundError(f"Reviews CSV not found: {path}")

    file_hash = compute_file_hash(path)
    parsed: list[tuple[str, int, str, datetime, date]] = []
    seen_ids: set[str] = set()

    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            rid = (raw.get("review_id") or "").strip()
            if not rid or rid in seen_ids:
                continue
            try:
                rating = int(str(raw.get("rating", "")).strip())
            except ValueError:
                continue
            if rating < 1 or rating > 5:
                continue
            text = (raw.get("review_text") or "").strip()
            if not text:
                continue
            dt_raw = (raw.get("created_at") or "").strip()
            try:
                dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            seen_ids.add(rid)
            parsed.append((rid, rating, text, dt, dt.date()))

    if not parsed:
        return file_hash, {
            f"W{w:02d}": LoadedWeekBatch(week_label=f"W{w:02d}", file_hash=file_hash, rows=[])
            for w in range(1, 13)
        }

    max_date = max(item[4] for item in parsed)
    buckets: dict[str, list[RawReviewRow]] = defaultdict(list)

    for rid, rating, text, dt, rdate in parsed:
        days_from_end = (max_date - rdate).days
        if days_from_end < 0:
            days_from_end = 0
        week_idx_from_end = min(11, max(0, days_from_end // 7))
        week_num = 12 - week_idx_from_end
        wlabel = f"W{week_num:02d}"
        buckets[wlabel].append(
            RawReviewRow(
                review_id=rid,
                rating=rating,
                review_text=text,
                created_at=dt,
                review_date=rdate,
                week_label=wlabel,
            )
        )

    batches: dict[str, LoadedWeekBatch] = {}
    for w in range(1, 13):
        wlabel = f"W{w:02d}"
        rows = sorted(buckets.get(wlabel, []), key=lambda r: (r.review_date, r.review_id))
        batches[wlabel] = LoadedWeekBatch(
            week_label=wlabel,
            file_hash=file_hash,
            rows=rows,
            start_date=min((r.review_date for r in rows), default=None),
            end_date=max((r.review_date for r in rows), default=None),
        )

    return file_hash, batches


def load_week_batch(
    week_label: str,
    csv_path: Path | str | None = None,
) -> LoadedWeekBatch:
    """Load a single weekly batch (W01-W12) from the reviews CSV."""
    normalized = week_label.strip().upper()
    _, batches = load_reviews_csv(csv_path)
    if normalized not in batches:
        valid = ", ".join(sorted(batches.keys()))
        raise ValueError(f"Unknown week_label '{week_label}'; expected one of: {valid}")
    return batches[normalized]


def available_weeks(csv_path: Path | str | None = None) -> list[str]:
    """Return ordered list of non-empty weekly batch labels (W01-W12)."""
    _, batches = load_reviews_csv(csv_path)
    return [label for label, batch in batches.items() if batch.rows]
