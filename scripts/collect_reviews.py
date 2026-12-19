"""Collect latest 12 weeks of public Groww Play Store reviews into data_private/."""

from __future__ import annotations

import csv
from datetime import timedelta
from pathlib import Path

from google_play_scraper import Sort, reviews

APP_ID = "com.nextbillion.groww"
OUTPUT_PATH = Path("data_private/reviews_original.csv")
WEEKS = 12
MAX_ROWS = 15000


def collect_reviews() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    collected: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    token = None
    cutoff = None

    while len(collected) < MAX_ROWS:
        batch, token = reviews(
            APP_ID,
            lang="en",
            country="in",
            sort=Sort.NEWEST,
            count=200,
            continuation_token=token,
        )
        if not batch:
            break

        if cutoff is None:
            latest_dt = max(r["at"] for r in batch)
            cutoff = latest_dt - timedelta(days=WEEKS * 7)

        reached_cutoff = False
        for row in batch:
            rid = str(row["reviewId"])
            dt = row["at"]
            if dt < cutoff:
                reached_cutoff = True
                continue
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            clean_content = str(row.get("content") or "").replace("\r\n", " ").replace("\n", " ")
            collected.append(
                {
                    "review_id": rid,
                    "rating": int(row["score"]),
                    "review_text": clean_content,
                    "created_at": dt.strftime("%Y-%m-%d %H:%M:%S"),
                }
            )

        if reached_cutoff or token is None:
            break

    with OUTPUT_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["review_id", "rating", "review_text", "created_at"]
        )
        writer.writeheader()
        writer.writerows(collected)

    dates = [r["created_at"] for r in collected]
    print(
        f"Collected {len(collected)} reviews into {OUTPUT_PATH} "
        f"(date range: {min(dates) if dates else 'N/A'} .. {max(dates) if dates else 'N/A'})"
    )


if __name__ == "__main__":
    collect_reviews()
