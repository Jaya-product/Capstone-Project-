"""DryRunMCP implementing MCPPort without mutating external Docs or Gmail."""

from __future__ import annotations

from typing import Any


class DryRunMCP:
    """Records every MCP invocation in memory for state-isolation & Check 2 tests."""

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
