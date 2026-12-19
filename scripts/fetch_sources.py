"""Fetch and snapshot official source pages from manifest.yaml (Step 0.7)."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml
from bs4 import BeautifulSoup

MANIFEST_PATH = Path("data/raw/sources/manifest.yaml")
SNAPSHOTS_DIR = Path("data/raw/sources/snapshots")
FETCH_LOG_PATH = Path("data/raw/sources/fetch_log.csv")
MIN_TEXT_CHARS = 300


def extract_clean_text(html: str, source_id: str) -> str:
    """Extract readable body text (plus structured fund fields if Next.js __NEXT_DATA__ present)."""
    soup = BeautifulSoup(html, "html.parser")
    parts: list[str] = []

    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data and next_data.string and source_id.startswith("hdfc_"):
        try:
            payload = json.loads(next_data.string)
            page_props = payload.get("props", {}).get("pageProps", {})
            if page_props:
                parts.append(
                    "STRUCTURED_FUND_DATA: "
                    + json.dumps(page_props, ensure_ascii=False)[:12000]
                )
        except json.JSONDecodeError:
            pass

    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    main = soup.find("main") or soup.body or soup
    text = " ".join(main.get_text(" ").split())
    if text:
        parts.append(text)
    return "\n\n".join(parts).strip()


def fetch_all() -> None:
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))
    sources = data["sources"]

    log_rows: list[dict[str, str]] = []
    required_failures: list[str] = []
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    with httpx.Client(follow_redirects=True, timeout=25.0, headers=headers) as client:
        for entry in sources:
            time.sleep(0.4)
            sid = entry["id"]
            url = entry["url"]
            required = bool(entry.get("required", False))
            status_str = "ERROR"
            content_hash = ""
            text_len = 0

            try:
                resp = client.get(url)
                if resp.status_code == 200:
                    clean_text = extract_clean_text(resp.text, sid)
                    text_len = len(clean_text)
                    if text_len >= MIN_TEXT_CHARS:
                        html_path = SNAPSHOTS_DIR / f"{sid}.html"
                        txt_path = SNAPSHOTS_DIR / f"{sid}.txt"
                        html_path.write_text(resp.text, encoding="utf-8")
                        txt_path.write_text(clean_text, encoding="utf-8")
                        content_hash = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
                        status_str = "OK"
                    else:
                        status_str = f"EMPTY_OR_SHELL({text_len})"
                else:
                    status_str = f"HTTP_{resp.status_code}"
            except Exception as exc:
                status_str = f"FETCH_ERR:{type(exc).__name__}"

            if required and status_str != "OK":
                required_failures.append(f"{sid} ({status_str})")

            log_rows.append(
                {
                    "source_id": sid,
                    "url": url,
                    "required": str(required).lower(),
                    "fetched_at": now_iso,
                    "status": status_str,
                    "text_chars": str(text_len),
                    "content_hash": content_hash,
                }
            )
            print(f"[{status_str}] {sid} ({text_len} chars)")

    with FETCH_LOG_PATH.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "source_id",
                "required",
                "fetched_at",
                "status",
                "text_chars",
                "content_hash",
                "url",
            ],
        )
        writer.writeheader()
        writer.writerows(log_rows)

    ok_count = sum(1 for r in log_rows if r["status"] == "OK")
    print(f"\nFetched {ok_count}/{len(log_rows)} sources cleanly into {SNAPSHOTS_DIR}")
    if required_failures:
        print(f"ERROR: Required HDFC pages failed: {required_failures}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    fetch_all()
