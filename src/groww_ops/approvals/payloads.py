"""Pure payload builder, hash integrity, and staging helpers for Phase 6 approvals."""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel

from groww_ops.domain.models import (
    ActionType,
    ApprovalAction,
    CanonicalExplainer,
    WeeklyPulse,
    WeeklyRun,
)
from groww_ops.domain.states import ApprovalActionStatus, WeeklyRunStatus
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.allowlist import AllowlistRegistry


class PreparedExecutionPayload(BaseModel):
    """Canonical execution payload + integrity hash for a single ApprovalAction."""

    action_type: ActionType
    entity_id: str
    target_label: str
    title: str = ""
    content: str = ""
    subject: str = ""
    body: str = ""
    payload_preview: str
    payload_hash: str


def compute_payload_hash(
    *,
    action_type: ActionType,
    entity_id: str,
    title: str,
    content: str,
    subject: str,
    body: str,
    payload_preview: str,
) -> str:
    """Compute a canonical SHA-256 hex digest over action fields and preview."""
    canonical = json.dumps(
        {
            "action_type": action_type.value,
            "entity_id": entity_id,
            "title": title,
            "content": content,
            "subject": subject,
            "body": body,
            "payload_preview": payload_preview,
        },
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_idempotency_key(run_id: str, action_type: ActionType, entity_id: str) -> str:
    """Build a deterministic, bounded-length idempotency key for an ApprovalAction."""
    raw = f"{run_id}:{action_type.value}:{entity_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"idem-{action_type.value.lower()}-{digest}"


def _format_explainer_body(
    explainer: CanonicalExplainer,
    *,
    week_label: str,
    allowlist: AllowlistRegistry | None = None,
) -> str:
    registry = allowlist or AllowlistRegistry.from_manifest()
    urls = [registry.resolve_url(sid) for sid in explainer.source_ids]
    lines = [
        f"Canonical Explainer — {explainer.topic} ({week_label})",
        "",
        "Key Facts:",
        *[f"- {bullet}" for bullet in explainer.bullets],
        "",
        "Official Sources:",
        *[f"- {sid}: {url}" for sid, url in zip(explainer.source_ids, urls, strict=True)],
    ]
    return "\n".join(lines)


def build_execution_payload(
    action_type: ActionType,
    *,
    run: WeeklyRun,
    pulse: WeeklyPulse,
    explainer: CanonicalExplainer | None = None,
    allowlist: AllowlistRegistry | None = None,
    doc_id: str = "",
    gmail_user_id: str = "me",
) -> PreparedExecutionPayload:
    """Build the deterministic execution payload and SHA-256 hash for a single action."""
    doc_target = (
        f"Google Doc ({doc_id.strip()})"
        if doc_id.strip()
        else "Google Doc (configured single Doc ID)"
    )
    gmail_target = f"Gmail Draft ({gmail_user_id.strip() or 'me'}, draft-only)"

    title = ""
    content = ""
    subject = ""
    body = ""
    entity_id = ""
    target_label = ""
    preview = ""

    if action_type == ActionType.DOC_APPEND_PULSE:
        entity_id = pulse.id
        target_label = doc_target
        title = f"Weekly Product Pulse — {run.week_label} ({run.id})"
        content = pulse.markdown
        preview = f"[Google Doc Append]\nTitle: {title}\n\n{content}"

    elif action_type == ActionType.GMAIL_DRAFT_PULSE:
        entity_id = pulse.id
        target_label = gmail_target
        subject = f"[Groww Ops] Weekly Product Pulse — {run.week_label}"
        body = pulse.markdown
        preview = f"[Gmail Draft (Never Sent)]\nSubject: {subject}\n\n{body}"

    else:
        if explainer is None:
            raise ValueError(f"ActionType '{action_type.value}' requires a CanonicalExplainer.")
        entity_id = explainer.id
        formatted_explainer = _format_explainer_body(
            explainer,
            week_label=run.week_label,
            allowlist=allowlist,
        )
        if action_type == ActionType.DOC_APPEND_EXPLAINER:
            target_label = doc_target
            title = f"Canonical Explainer — {explainer.topic} ({run.week_label})"
            content = formatted_explainer
            preview = f"[Google Doc Append]\nTitle: {title}\n\n{content}"
        elif action_type == ActionType.GMAIL_DRAFT_EXPLAINER:
            target_label = gmail_target
            subject = f"[Groww Ops] Canonical Explainer — {explainer.topic} ({run.week_label})"
            body = formatted_explainer
            preview = f"[Gmail Draft (Never Sent)]\nSubject: {subject}\n\n{body}"
        elif action_type == ActionType.EXPLAINER_ACTIVATE:
            target_label = f"Tier 1 Canonical Store (topic: {explainer.topic})"
            title = f"Activate Canonical Explainer {explainer.id}"
            content = formatted_explainer
            preview = (
                f"[Activate Tier 1 Canonical Explainer]\n"
                f"Explainer ID: {explainer.id}\n"
                f"Topic: {explainer.topic}\n"
                f"Entities: {', '.join(explainer.entities) or 'none'}\n\n"
                f"{formatted_explainer}"
            )
        else:  # pragma: no cover - exhaustive enum guard
            raise ValueError(f"Unsupported ActionType: {action_type}")

    payload_hash = compute_payload_hash(
        action_type=action_type,
        entity_id=entity_id,
        title=title,
        content=content,
        subject=subject,
        body=body,
        payload_preview=preview,
    )
    return PreparedExecutionPayload(
        action_type=action_type,
        entity_id=entity_id,
        target_label=target_label,
        title=title,
        content=content,
        subject=subject,
        body=body,
        payload_preview=preview,
        payload_hash=payload_hash,
    )


def stage_weekly_actions(
    *,
    run: WeeklyRun,
    pulse: WeeklyPulse,
    explainer: CanonicalExplainer | None = None,
    allowlist: AllowlistRegistry | None = None,
    doc_id: str = "",
    gmail_user_id: str = "me",
) -> list[ApprovalAction]:
    """Stage the 5 independent weekly actions (or 2 pulse-only actions on NO_COVERAGE_PARTIAL)."""
    if run.status == WeeklyRunStatus.NO_COVERAGE_PARTIAL or explainer is None:
        action_types = [
            ActionType.DOC_APPEND_PULSE,
            ActionType.GMAIL_DRAFT_PULSE,
        ]
    else:
        action_types = [
            ActionType.DOC_APPEND_PULSE,
            ActionType.DOC_APPEND_EXPLAINER,
            ActionType.GMAIL_DRAFT_PULSE,
            ActionType.GMAIL_DRAFT_EXPLAINER,
            ActionType.EXPLAINER_ACTIVATE,
        ]

    staged: list[ApprovalAction] = []
    for action_type in action_types:
        prepared = build_execution_payload(
            action_type,
            run=run,
            pulse=pulse,
            explainer=explainer,
            allowlist=allowlist,
            doc_id=doc_id,
            gmail_user_id=gmail_user_id,
        )
        staged.append(
            ApprovalAction(
                id=generate_safe_id("AA"),
                run_id=run.id,
                action_type=action_type,
                entity_id=prepared.entity_id,
                target_label=prepared.target_label,
                payload_preview=prepared.payload_preview,
                payload_hash=prepared.payload_hash,
                idempotency_key=build_idempotency_key(run.id, action_type, prepared.entity_id),
                status=ApprovalActionStatus.PENDING,
            )
        )
    return staged
