"""MCP client adapters: DryRunMCP and draft-only GoogleWorkspaceMCP (Docs + Gmail drafts)."""

from __future__ import annotations

import base64
import time
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote

import httpx

from groww_ops.config import Settings, get_settings
from groww_ops.domain.errors import LiveMCPNotConfiguredError
from groww_ops.domain.ports import MCPPort

GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DOCS_API_BASE = "https://docs.googleapis.com/v1/documents"
GOOGLE_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users"
GOOGLE_REQUIRED_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/gmail.compose",
)


class DryRunMCP:
    """In-memory DryRun adapter implementing MCPPort with idempotent call recording."""

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.calls: list[dict[str, Any]] = []
        self._seen_keys: dict[str, dict[str, Any]] = {}

    def append_google_doc(
        self,
        *,
        doc_id: str,
        title: str,
        content: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if idempotency_key in self._seen_keys:
            return self._seen_keys[idempotency_key]
        if self.should_fail:
            raise RuntimeError("DryRunMCP simulated failure on append_google_doc")
        record = {
            "tool": "append_google_doc",
            "doc_id": doc_id,
            "title": title,
            "content": content,
            "idempotency_key": idempotency_key,
            "status": "dryrun_ok",
        }
        self.calls.append(record)
        self._seen_keys[idempotency_key] = record
        return record

    def create_gmail_draft(
        self,
        *,
        subject: str,
        body: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if idempotency_key in self._seen_keys:
            return self._seen_keys[idempotency_key]
        if self.should_fail:
            raise RuntimeError("DryRunMCP simulated failure on create_gmail_draft")
        record = {
            "tool": "create_gmail_draft",
            "subject": subject,
            "body": body,
            "idempotency_key": idempotency_key,
            "draft_id": f"dryrun-draft-{len(self.calls) + 1}",
            "status": "dryrun_ok",
        }
        self.calls.append(record)
        self._seen_keys[idempotency_key] = record
        return record


class GoogleWorkspaceMCP:
    """Draft-only live adapter for one Google Doc ID and Gmail drafts (never sends email)."""

    def __init__(
        self,
        *,
        doc_id: str,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        gmail_user_id: str = "me",
        http_client: httpx.Client | None = None,
    ) -> None:
        self._doc_id = doc_id.strip()
        self._client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._refresh_token = refresh_token.strip()
        self._gmail_user_id = gmail_user_id.strip() or "me"

        if not all([self._doc_id, self._client_id, self._client_secret, self._refresh_token]):
            raise LiveMCPNotConfiguredError(
                "GoogleWorkspaceMCP requires GOOGLE_DOC_ID, GOOGLE_CLIENT_ID, "
                "GOOGLE_CLIENT_SECRET, and GOOGLE_REFRESH_TOKEN."
            )

        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(timeout=20.0)
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0
        self._seen_keys: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def _get_access_token(self) -> str:
        now = time.monotonic()
        if self._access_token and now < (self._token_expires_at - 30.0):
            return self._access_token

        resp = self._http.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Google OAuth token refresh failed (HTTP {resp.status_code}). "
                "Verify GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REFRESH_TOKEN."
            )
        payload = resp.json()
        token = str(payload.get("access_token", "")).strip()
        if not token:
            raise RuntimeError("Google OAuth token refresh returned no access_token.")
        expires_in = float(payload.get("expires_in", 3600))
        self._access_token = token
        self._token_expires_at = now + expires_in
        return token

    def append_google_doc(
        self,
        *,
        doc_id: str,
        title: str,
        content: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Append formatted text to the single configured Google Doc ID."""
        if doc_id.strip() != self._doc_id:
            raise LiveMCPNotConfiguredError(
                "Target Google Doc ID does not match the configured single GOOGLE_DOC_ID."
            )
        if idempotency_key in self._seen_keys:
            return self._seen_keys[idempotency_key]

        access_token = self._get_access_token()
        text_block = f"\n\n--- {title} ---\n{content}\n"
        url = f"{GOOGLE_DOCS_API_BASE}/{quote(self._doc_id, safe='')}:batchUpdate"
        resp = self._http.post(
            url,
            headers={"Authorization": f"Bearer {access_token}"},
            json={
                "requests": [
                    {
                        "insertText": {
                            "endOfSegmentLocation": {"segmentId": ""},
                            "text": text_block,
                        }
                    }
                ]
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Google Docs append failed (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        record = {
            "tool": "append_google_doc",
            "doc_id": self._doc_id,
            "title": title,
            "idempotency_key": idempotency_key,
            "status": "live_ok",
        }
        self._seen_keys[idempotency_key] = record
        return record

    def create_gmail_draft(
        self,
        *,
        subject: str,
        body: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Create a draft in Gmail Drafts (never sends email)."""
        if idempotency_key in self._seen_keys:
            return self._seen_keys[idempotency_key]

        access_token = self._get_access_token()
        msg = EmailMessage()
        msg["Subject"] = subject
        msg.set_content(body, subtype="plain", charset="utf-8")
        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

        user = quote(self._gmail_user_id, safe="")
        url = f"{GOOGLE_GMAIL_API_BASE}/{user}/drafts"
        resp = self._http.post(
            url,
            headers={"Authorization": f"Bearer {access_token}"},
            json={"message": {"raw": raw_b64}},
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Gmail draft creation failed (HTTP {resp.status_code}): {resp.text[:200]}"
            )

        data = resp.json()
        draft_id = str(data.get("id", ""))
        record = {
            "tool": "create_gmail_draft",
            "draft_id": draft_id,
            "subject": subject,
            "idempotency_key": idempotency_key,
            "status": "live_draft_created",
        }
        self._seen_keys[idempotency_key] = record
        return record


def build_mcp_client(settings: Settings | None = None) -> MCPPort:
    """Construct DryRunMCP or draft-only GoogleWorkspaceMCP from Settings."""
    resolved = settings or get_settings()
    if resolved.MCP_MODE == "dryrun":
        return DryRunMCP()

    missing: list[str] = []
    if not resolved.GOOGLE_DOC_ID.strip():
        missing.append("GOOGLE_DOC_ID")
    if not resolved.GOOGLE_CLIENT_ID.strip():
        missing.append("GOOGLE_CLIENT_ID")
    if not resolved.GOOGLE_CLIENT_SECRET.strip():
        missing.append("GOOGLE_CLIENT_SECRET")
    if not resolved.GOOGLE_REFRESH_TOKEN.strip():
        missing.append("GOOGLE_REFRESH_TOKEN")

    if missing:
        raise LiveMCPNotConfiguredError(
            "MCP_MODE=live requires configured Google credentials: missing "
            + ", ".join(missing)
            + ". Run scripts/google_oauth_setup.py after setting client ID/secret and Doc ID."
        )

    return GoogleWorkspaceMCP(
        doc_id=resolved.GOOGLE_DOC_ID,
        client_id=resolved.GOOGLE_CLIENT_ID,
        client_secret=resolved.GOOGLE_CLIENT_SECRET,
        refresh_token=resolved.GOOGLE_REFRESH_TOKEN,
        gmail_user_id=resolved.GMAIL_USER_ID,
    )
