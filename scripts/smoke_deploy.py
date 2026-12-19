"""Live deployment smoke test targeting a deployed Groww Ops API URL (Phase 9)."""

from __future__ import annotations

import argparse
import os
import sys

import httpx


def run_smoke_checks(
    *,
    api_url: str,
    username: str,
    password: str,
    timeout: float = 30.0,
    client: httpx.Client | None = None,
) -> list[tuple[str, bool, str]]:
    """Run read-only + safety smoke checks against a live or TestClient API."""
    base = api_url.rstrip("/")
    results: list[tuple[str, bool, str]] = []

    def _run(c: httpx.Client) -> None:
        # 1. Health check
        r = c.get(f"{base}/health")
        ok = r.status_code == 200 and r.json().get("status") == "ok"
        results.append(("health", ok, f"HTTP {r.status_code}"))

        # 2. Unauthenticated write must be rejected (401/403)
        r = c.post(f"{base}/api/queue/ingest", json={"question_text": "What is exit load?"})
        results.append(
            ("unauth_write_blocked", r.status_code in {401, 403}, f"HTTP {r.status_code}")
        )

        # 3. PII refusal middleware must return 400 REFUSED_PII
        r = c.post(
            f"{base}/api/queue/ingest",
            json={"question_text": "My PAN is ABCDE1234F please check"},
        )
        results.append(
            (
                "pii_refusal",
                r.status_code == 400 and r.json().get("status") == "REFUSED_PII",
                f"HTTP {r.status_code}",
            )
        )

        # 4. Login
        r = c.post(
            f"{base}/api/auth/login",
            json={"username": username, "password": password},
        )
        if r.status_code != 200:
            results.append(("auth_login", False, f"HTTP {r.status_code}"))
            return
        token = r.json().get("access_token", "")
        headers = {"Authorization": f"Bearer {token}"}
        results.append(("auth_login", bool(token), "HTTP 200"))

        # 5. All 5 UI backing API views respond cleanly
        for name, path in (
            ("sources_view", "/api/sources"),
            ("queue_view", "/api/queue"),
            ("weekly_latest_view", "/api/weekly/latest"),
            ("explainers_view", "/api/explainers"),
            ("approvals_view", "/api/approvals"),
        ):
            vr = c.get(f"{base}{path}", headers=headers)
            # weekly/latest may return 404 only if demo seeding was disabled
            results.append((name, vr.status_code == 200, f"HTTP {vr.status_code}"))

    if client is not None:
        _run(client)
    else:
        with httpx.Client(timeout=timeout) as managed_client:
            _run(managed_client)

    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Smoke-test a deployed Groww Ops HTTPS API endpoint.",
    )
    parser.add_argument(
        "--api-url",
        default=os.environ.get("API_BASE_URL", "http://127.0.0.1:8000"),
        help="Base URL of deployed FastAPI service (e.g. https://groww-ops-api.onrender.com)",
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("ADMIN_USERNAME", "admin"),
        help="Reviewer/admin username for authenticated view checks",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("ADMIN_PASSWORD", "admin-dev-pass"),
        help="Reviewer/admin password",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds (default: 60s for Render free-tier cold start)",
    )
    args = parser.parse_args(argv)

    checks = run_smoke_checks(
        api_url=args.api_url,
        username=args.username,
        password=args.password,
        timeout=args.timeout,
    )
    failed = 0
    for name, ok, detail in checks:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {detail}")
        if not ok:
            failed += 1

    print(f"Summary: {len(checks) - failed}/{len(checks)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
