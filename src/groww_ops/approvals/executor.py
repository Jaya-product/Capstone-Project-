"""Idempotent single-action executor verifying payload_hash before invoking MCPPort."""

from __future__ import annotations

from typing import Any

from groww_ops.approvals.payloads import build_execution_payload
from groww_ops.bridge.canonical_service import CanonicalService
from groww_ops.config import Settings, get_settings
from groww_ops.domain.errors import PayloadTamperedError
from groww_ops.domain.models import (
    ActionType,
    ApprovalAction,
    CanonicalExplainer,
    WeeklyPulse,
    WeeklyRun,
)
from groww_ops.domain.ports import MCPPort
from groww_ops.guardrails.allowlist import AllowlistRegistry


class ApprovalExecutor:
    """Executes one approved ApprovalAction against MCPPort or CanonicalService."""

    def __init__(
        self,
        *,
        mcp_client: MCPPort,
        canonical_service: CanonicalService,
        allowlist: AllowlistRegistry | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._mcp = mcp_client
        self._canonical_service = canonical_service
        self._allowlist = allowlist or AllowlistRegistry.from_manifest()
        self._settings = settings or get_settings()

    def verify_integrity(
        self,
        action: ApprovalAction,
        *,
        run: WeeklyRun,
        pulse: WeeklyPulse,
        explainer: CanonicalExplainer | None = None,
    ) -> Any:
        """Recompute payload_hash from current DB state and verify zero post-staging tampering."""
        prepared = build_execution_payload(
            action.action_type,
            run=run,
            pulse=pulse,
            explainer=explainer,
            allowlist=self._allowlist,
            doc_id=self._settings.GOOGLE_DOC_ID,
            gmail_user_id=self._settings.GMAIL_USER_ID,
        )
        if (
            prepared.payload_hash != action.payload_hash
            or prepared.payload_preview != action.payload_preview
            or prepared.entity_id != action.entity_id
        ):
            raise PayloadTamperedError(
                f"Payload hash mismatch for ApprovalAction '{action.id}': "
                "staged content changed after creation."
            )
        return prepared

    def execute_action(
        self,
        action: ApprovalAction,
        *,
        run: WeeklyRun,
        pulse: WeeklyPulse,
        explainer: CanonicalExplainer | None = None,
    ) -> dict[str, Any]:
        """Verify payload integrity and execute ONLY this single action with idempotency_key."""
        prepared = self.verify_integrity(
            action,
            run=run,
            pulse=pulse,
            explainer=explainer,
        )

        if action.action_type in {
            ActionType.DOC_APPEND_PULSE,
            ActionType.DOC_APPEND_EXPLAINER,
        }:
            return self._mcp.append_google_doc(
                doc_id=self._settings.GOOGLE_DOC_ID or "dryrun-sandbox-doc",
                title=prepared.title,
                content=prepared.content,
                idempotency_key=action.idempotency_key,
            )

        if action.action_type in {
            ActionType.GMAIL_DRAFT_PULSE,
            ActionType.GMAIL_DRAFT_EXPLAINER,
        }:
            return self._mcp.create_gmail_draft(
                subject=prepared.subject,
                body=prepared.body,
                idempotency_key=action.idempotency_key,
            )

        if action.action_type == ActionType.EXPLAINER_ACTIVATE:
            promoted = self._canonical_service.promote(action.entity_id, commit=False)
            return {
                "tool": "canonical_service.promote",
                "explainer_id": promoted.id,
                "status": promoted.status.value,
                "idempotency_key": action.idempotency_key,
            }

        raise ValueError(f"Unsupported ActionType: {action.action_type}")
