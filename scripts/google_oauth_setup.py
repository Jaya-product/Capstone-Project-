"""One-time local OAuth 2.0 loopback flow to populate GOOGLE_REFRESH_TOKEN in .env.

Requests ONLY draft-only scopes:
  - https://www.googleapis.com/auth/documents
  - https://www.googleapis.com/auth/gmail.compose
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

from groww_ops.approvals.mcp_client import GOOGLE_OAUTH_TOKEN_URL, GOOGLE_REQUIRED_SCOPES
from groww_ops.config import get_settings

GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = REPO_ROOT / ".env"


def _upsert_env_var(env_path: Path, key: str, value: str) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    prefix = f"{key}="
    updated = False
    out: list[str] = []
    for line in lines:
        if line.startswith(prefix):
            out.append(f"{key}={value}")
            updated = True
        else:
            out.append(line)
    if not updated:
        out.append(f"{key}={value}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    settings = get_settings()
    client_id = settings.GOOGLE_CLIENT_ID.strip()
    client_secret = settings.GOOGLE_CLIENT_SECRET.strip()
    if not client_id or not client_secret:
        print(
            "ERROR: GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set in .env first.",
            file=sys.stderr,
        )
        return 1

    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )

    received: dict[str, str] = {}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                received["error"] = qs["error"][0]
            if "code" in qs:
                received["code"] = qs["code"][0]
            if "state" in qs:
                received["state"] = qs["state"][0]

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h2>Google OAuth complete.</h2>"
                b"<p>You may close this browser tab and return to the terminal.</p>"
                b"</body></html>"
            )

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    params = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_REQUIRED_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    auth_url = f"{GOOGLE_OAUTH_AUTH_URL}?{params}"

    print(
        "Opening browser for Google OAuth consent "
        "(draft-only scopes: documents, gmail.compose)...",
        flush=True,
    )
    print(
        f"If your browser does not open automatically, copy/open this URL:\n{auth_url}\n",
        flush=True,
    )
    print(f"Waiting up to 180s for Google redirect on {redirect_uri} ...", flush=True)
    webbrowser.open(auth_url)

    server.timeout = 10.0
    deadline = time.monotonic() + 180.0
    while "code" not in received and "error" not in received and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()

    if "error" in received:
        print(f"ERROR: Google OAuth returned error: {received['error']}", file=sys.stderr)
        return 1
    if received.get("state") != state or "code" not in received:
        print("ERROR: Missing authorization code or OAuth state mismatch.", file=sys.stderr)
        return 1

    with httpx.Client(timeout=20.0) as client:
        token_resp = client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": received["code"],
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if token_resp.status_code >= 400:
        err_preview = token_resp.text[:200]
        print(
            f"ERROR: Token exchange failed (HTTP {token_resp.status_code}): {err_preview}",
            file=sys.stderr,
        )
        return 1

    token_data = token_resp.json()
    refresh_token = str(token_data.get("refresh_token", "")).strip()
    if not refresh_token:
        print(
            "ERROR: No refresh_token returned. Revoke prior app consent at "
            "https://myaccount.google.com/permissions and re-run.",
            file=sys.stderr,
        )
        return 1

    _upsert_env_var(ENV_PATH, "GOOGLE_REFRESH_TOKEN", refresh_token)
    print(f"Saved GOOGLE_REFRESH_TOKEN to {ENV_PATH} (token value hidden).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
