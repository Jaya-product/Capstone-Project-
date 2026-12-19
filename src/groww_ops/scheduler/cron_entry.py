"""External cron entrypoint calling POST /api/weekly/run with X-Cron-Secret (Phase 7)."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import httpx

from groww_ops.config import get_settings


def trigger_weekly_run_http(
    *,
    api_base_url: str,
    cron_secret: str,
    week_label: str | None = None,
    seed: int = 42,
    timeout: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> tuple[int, dict[str, Any]]:
    """Send a secret-authenticated POST /api/weekly/run request."""
    if not cron_secret.strip():
        raise ValueError("CRON_SECRET must be non-empty")
    url = f"{api_base_url.rstrip('/')}/api/weekly/run"
    payload: dict[str, Any] = {"seed": seed}
    if week_label:
        payload["week_label"] = week_label.strip().upper()

    with httpx.Client(timeout=timeout, transport=transport) as client:
        resp = client.post(
            url,
            headers={
                "X-Cron-Secret": cron_secret.strip(),
                "Content-Type": "application/json",
            },
            json=payload,
        )
    try:
        body: dict[str, Any] = resp.json()
    except Exception:
        body = {}
    return resp.status_code, body


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint invoked by external cron (Railway/Render/system crontab)."""
    parser = argparse.ArgumentParser(description="Trigger Groww Ops Weekly Loop via cron secret")
    parser.add_argument(
        "--api-url",
        default=os.environ.get("API_BASE_URL", "http://127.0.0.1:8000"),
        help="FastAPI base URL (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--week",
        default=os.environ.get("WEEK_LABEL") or None,
        help="Optional week batch label (e.g. W12)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=int(os.environ.get("WEEKLY_SEED", "42")),
        help="Deterministic clustering seed",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    cron_secret = os.environ.get("CRON_SECRET") or settings.CRON_SECRET
    status_code, body = trigger_weekly_run_http(
        api_base_url=args.api_url,
        cron_secret=cron_secret,
        week_label=args.week,
        seed=args.seed,
    )
    if status_code == 202:
        run_id = body.get("run_id", "")
        week = body.get("week_label", "")
        print(f"weekly_run_triggered run_id={run_id} week_label={week} status=202")
        return 0
    if status_code == 409:
        print("weekly_run_skipped reason=lock_held status=409")
        return 0
    print(f"weekly_run_error status={status_code}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
