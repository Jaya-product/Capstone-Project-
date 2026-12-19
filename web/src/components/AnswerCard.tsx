"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { apiFetch, useAuth } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  analyzeDraftChecks,
  detectPiiClient,
  domainOfUrl,
  formatLongDate,
  formatRelativeTime,
  formatTopicLabel,
  highlightFiguresInText,
  isNonFactualOrUncovered,
  mapSentencesToEvidence,
  readableThemeName,
  restoreFallbackSearchedLine,
  splitSentences,
  stripChunkPrefix,
  stripFallbackSearchedLine,
} from "@/lib/helpers";
import type {
  CanonicalExplainer,
  ClaimProvenance,
  QuestionFrequencyResponse,
  QueueItem,
} from "@/lib/types";
import { IconBookmark, IconInfo, IconLoop } from "@/components/Icons";

interface AnswerCardProps {
  item: QueueItem;
  context: "ask" | "queue";
  onUpdated: (updated: QueueItem) => void;
  onDecided?: (updated: QueueItem) => void;
  onEditingChange?: (editing: boolean) => void;
  onAskAnother?: () => void;
}

function routeBadge(item: QueueItem): { label: string; cls: string } {
  if (item.status === "NOT_COVERED") {
    return { label: "No answer found", cls: "t-butter" };
  }
  switch (item.route) {
    case "FACTUAL":
      return { label: "Answered from an official page", cls: "t-sage" };
    case "OUT_OF_SCOPE":
      return { label: "Advice declined", cls: "t-peri" };
    case "ACCOUNT_HANDOFF":
      return { label: "Sent to support", cls: "t-peri" };
    case "OFF_TOPIC":
      return { label: "Off-topic", cls: "t-grey" };
    default:
      return { label: "In review", cls: "t-butter" };
  }
}

function explanationText(item: QueueItem): string | null {
  if (item.status === "NOT_COVERED") {
    return "No official page answers this, so the reply says so and promises a follow-up.";
  }
  switch (item.route) {
    case "OUT_OF_SCOPE":
      return "The investor asked for advice, so the reply politely declines and points to an official guide.";
    case "ACCOUNT_HANDOFF":
      return "This is about the investor's own account, so the reply sends them to Groww support.";
    case "OFF_TOPIC":
      return "This isn't about mutual funds, so the reply says what we can help with.";
    default:
      return null;
  }
}

export function AnswerCard({
  item,
  context,
  onUpdated,
  onDecided,
  onEditingChange,
  onAskAnother,
}: AnswerCardProps) {
  const { user } = useAuth();
  const { queueCount, refreshCounts, showToast, openSignInDialog } = useApp();

  const [provenance, setProvenance] = useState<ClaimProvenance | null>(null);
  const [frequency, setFrequency] = useState<QuestionFrequencyResponse | null>(null);
  const [explainer, setExplainer] = useState<CanonicalExplainer | null>(null);

  const [hoveredSentence, setHoveredSentence] = useState<number | null>(null);
  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState("");
  const [busy, setBusy] = useState(false);
  const [inlineError, setInlineError] = useState<string | null>(null);

  useEffect(() => {
    setEditing(false);
    setInlineError(null);
    setHoveredSentence(null);
  }, [item.id]);

  useEffect(() => {
    onEditingChange?.(editing);
  }, [editing, onEditingChange]);

  useEffect(() => {
    let active = true;
    apiFetch(`/api/sources/claims/${encodeURIComponent(item.draft.id)}`)
      .then((res) => (res.ok ? (res.json() as Promise<ClaimProvenance>) : null))
      .then((data) => {
        if (active) setProvenance(data);
      })
      .catch(() => {
        if (active) setProvenance(null);
      });
    return () => {
      active = false;
    };
  }, [item.draft.id]);

  useEffect(() => {
    if (!item.cluster_key || isNonFactualOrUncovered(item)) {
      setFrequency(null);
      return;
    }
    let active = true;
    apiFetch("/api/questions/frequency")
      .then((res) => (res.ok ? (res.json() as Promise<QuestionFrequencyResponse>) : null))
      .then((data) => {
        if (active) setFrequency(data);
      })
      .catch(() => {
        if (active) setFrequency(null);
      });
    return () => {
      active = false;
    };
  }, [item]);

  useEffect(() => {
    if (
      item.draft.retrieval_mode !== "CANONICAL_REUSE" ||
      !item.draft.canonical_explainer_id
    ) {
      setExplainer(null);
      return;
    }
    let active = true;
    apiFetch(`/api/explainers/${encodeURIComponent(item.draft.canonical_explainer_id)}`)
      .then((res) => (res.ok ? (res.json() as Promise<CanonicalExplainer>) : null))
      .then((data) => {
        if (active) setExplainer(data);
      })
      .catch(() => {
        if (active) setExplainer(null);
      });
    return () => {
      active = false;
    };
  }, [item.draft.canonical_explainer_id, item.draft.retrieval_mode]);

  const evidence = useMemo(() => provenance?.evidence ?? [], [provenance]);
  const displayBody = useMemo(
    () =>
      item.status === "NOT_COVERED"
        ? stripFallbackSearchedLine(item.draft.draft_text)
        : item.draft.draft_text,
    [item.draft.draft_text, item.status],
  );
  const sentences = useMemo(() => splitSentences(displayBody), [displayBody]);
  const sentenceToEvidence = useMemo(
    () => mapSentencesToEvidence(sentences, evidence),
    [sentences, evidence],
  );
  const activeEvidenceIdx =
    hoveredSentence !== null ? sentenceToEvidence[hoveredSentence] ?? null : null;

  const problems = useMemo(
    () =>
      analyzeDraftChecks(
        item,
        editing ? editText : item.draft.draft_text,
        evidence,
        provenance?.source_title,
      ),
    [editText, editing, evidence, item, provenance?.source_title],
  );
  const badSentenceIndices = useMemo(
    () =>
      new Set(
        problems.map((p) => p.sentenceIndex).filter((x): x is number => x !== undefined),
      ),
    [problems],
  );

  const badge = routeBadge(item);
  const why = explanationText(item);
  const isDone =
    item.status === "APPROVED" || item.status === "REJECTED" || item.status === "ERROR";

  const freqMatch = useMemo(() => {
    if (!frequency || !item.cluster_key) return null;
    const row = frequency.counts.find((c) => c.cluster_key === item.cluster_key);
    if (!row || row.count <= 0) return null;
    return { count: row.count, threshold: frequency.threshold };
  }, [frequency, item.cluster_key]);

  const citationUrl = provenance?.citation_url || item.draft.citation_url;
  const sourceTitle =
    provenance?.source_title || (citationUrl ? domainOfUrl(citationUrl) : null);
  const lastUpdatedText = provenance?.last_checked_at
    ? formatLongDate(provenance.last_checked_at)
    : item.draft.footer.replace(/^Last updated:\s*/i, "").trim();

  const editPii = detectPiiClient(editText);
  const editSentenceCount = splitSentences(editText).length;
  const sentenceCap = item.status === "NOT_COVERED" ? 2 : 3;

  function beginEdit() {
    if (!user) {
      openSignInDialog("Sign in as a reviewer or admin to edit a reply.");
      return;
    }
    setInlineError(null);
    setEditText(displayBody);
    setEditing(true);
  }

  async function submitEdit(newBodyText: string, undoPreviousText?: string) {
    if (!user) {
      openSignInDialog("Sign in as a reviewer or admin to save changes.");
      return;
    }
    setBusy(true);
    setInlineError(null);
    const payloadText =
      item.status === "NOT_COVERED"
        ? restoreFallbackSearchedLine(newBodyText, item.draft.attempted_docs)
        : newBodyText.trim();

    try {
      const res = await apiFetch(`/api/queue/${encodeURIComponent(item.id)}/draft`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          draft_text: payloadText,
          expected_version: item.draft.version,
        }),
      });
      const rawBody = (await res.json().catch(() => ({}))) as
        | QueueItem
        | { status?: string; detail?: string };
      if (res.status === 401) {
        openSignInDialog("Your session expired. Sign in again to save.");
        return;
      }
      if (
        res.status === 400 &&
        (rawBody as { status?: string }).status === "REFUSED_PII"
      ) {
        setInlineError("Remove personal details before saving.");
        return;
      }
      if (!res.ok) {
        const errDetail = (rawBody as { detail?: string }).detail;
        setInlineError(
          res.status === 409
            ? "Someone else updated this reply. Refresh and try again."
            : errDetail || "Could not save your edit. Check the wording and try again.",
        );
        return;
      }

      const data = rawBody as QueueItem;

      setEditing(false);
      onUpdated(data);
      const prevRaw = undoPreviousText ?? item.draft.draft_text;
      const newProblems = analyzeDraftChecks(
        data,
        data.draft.draft_text,
        evidence,
        provenance?.source_title,
      );
      showToast(
        newProblems.length > 0
          ? "Saved. Something still needs a fix."
          : "Saved. Ready to approve.",
        async () => {
          await apiFetch(`/api/queue/${encodeURIComponent(data.id)}/draft`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              draft_text: prevRaw,
              expected_version: data.draft.version,
            }),
          }).then(async (undoRes) => {
            if (undoRes.ok) {
              const reverted = (await undoRes.json()) as QueueItem;
              onUpdated(reverted);
            }
          });
        },
      );
    } catch {
      setInlineError("Could not reach the server. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemoveBadSentences() {
    const kept = sentences.filter((_, idx) => !badSentenceIndices.has(idx));
    if (kept.length === 0) {
      beginEdit();
      return;
    }
    const previousRaw = item.draft.draft_text;
    await submitEdit(kept.join(" "), previousRaw);
  }

  async function handleDecision(action: "approve" | "reject") {
    if (!user) {
      openSignInDialog(`Sign in as a reviewer or admin to ${action} this reply.`);
      return;
    }
    setBusy(true);
    setInlineError(null);
    const shouldOverride =
      action === "approve" &&
      (isNonFactualOrUncovered(item) ||
        item.status === "EDITED" ||
        (item.draft.compliance_verdict === "FLAGGED" && problems.length === 0));

    try {
      const res = await apiFetch(
        `/api/queue/${encodeURIComponent(item.id)}/${action}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: action === "approve" ? JSON.stringify({ override: shouldOverride }) : undefined,
        },
      );
      const data = (await res.json().catch(() => ({}))) as QueueItem & { detail?: string };
      if (res.status === 401) {
        openSignInDialog(`Your session expired. Sign in again to ${action}.`);
        return;
      }
      if (!res.ok) {
        setInlineError(data.detail || `Could not ${action} this reply.`);
        return;
      }
      onUpdated(data);
      void refreshCounts();
      showToast(
        action === "approve" ? "Approved. Ready to send." : "Rejected.",
      );
      onDecided?.(data);
    } catch {
      setInlineError("Could not reach the server. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  const explainerTitle = explainer
    ? readableThemeName(explainer.origin_theme || explainer.topic)
    : formatTopicLabel(item.cluster_key || "support");

  return (
    <article className="ans rise" data-question-id={item.id} data-draft-id={item.draft.id}>
      <div>
        <div className="meta">
          <span className={`tag ${badge.cls}`}>{badge.label}</span>
          <span>Asked {formatRelativeTime(item.created_at)}</span>
        </div>
        <h2 className="q" style={{ marginTop: 10 }}>
          {item.sanitized_text}
        </h2>
      </div>

      {why && (
        <div className="why">
          <IconInfo />
          <span>{why}</span>
        </div>
      )}

      {item.draft.retrieval_mode === "CANONICAL_REUSE" && (
        <div className="bridge ok">
          <IconBookmark />
          <span>Answered using the explainer &ldquo;{explainerTitle}&rdquo;.</span>
        </div>
      )}

      {freqMatch && (
        <div className={`bridge ${freqMatch.count >= freqMatch.threshold ? "ok" : ""}`}>
          <IconLoop />
          <span>
            {freqMatch.count >= freqMatch.threshold
              ? `Asked ${freqMatch.count} times this week, so it's in the weekly pulse.`
              : `Asked ${freqMatch.count} of ${freqMatch.threshold} times this week. At ${freqMatch.threshold} it joins the weekly pulse.`}
          </span>
        </div>
      )}

      <div className="pair">
        <section className="rep">
          <p className="cap">
            <span>{editing ? "Editing reply" : "Reply to the investor"}</span>
            {!editing &&
              problems.length === 0 &&
              item.route === "FACTUAL" &&
              item.status !== "NOT_COVERED" && (
                <span style={{ color: "var(--sageI)" }}>✓ Matches the source</span>
              )}
          </p>

          {editing ? (
            <>
              <div className="body">
                <textarea
                  id="edt"
                  aria-label="Reply"
                  value={editText}
                  onChange={(e) => setEditText(e.target.value)}
                />
              </div>
              <p className="mut" id="edh" style={{ fontSize: 14 }}>
                {editPii ? (
                  <span style={{ color: "var(--peachI)" }}>
                    Remove {editPii}. Personal details are never stored.
                  </span>
                ) : (
                  `${editSentenceCount} of ${sentenceCap} sentences. The source and date are added for you.`
                )}
              </p>
            </>
          ) : (
            <p
              className="body"
              id="rbody"
              onMouseLeave={() => setHoveredSentence(null)}
            >
              {sentences.map((sent, idx) => {
                const isBad = badSentenceIndices.has(idx);
                const isHovered = hoveredSentence === idx;
                return (
                  <React.Fragment key={idx}>
                    {idx > 0 && " "}
                    <span
                      className={isBad ? "bad" : isHovered ? "on" : undefined}
                      onMouseEnter={() => {
                        if (sentenceToEvidence[idx] !== null) setHoveredSentence(idx);
                      }}
                    >
                      {sent}
                    </span>
                  </React.Fragment>
                );
              })}
            </p>
          )}

          {inlineError && (
            <p className="warn" role="alert">
              {inlineError}
            </p>
          )}

          <div className="foot">
            {citationUrl ? (
              <>
                <span>
                  Source:{" "}
                  <a href={citationUrl} target="_blank" rel="noopener noreferrer">
                    {sourceTitle}
                  </a>
                </span>
                {lastUpdatedText && <span>Last updated: {lastUpdatedText}</span>}
              </>
            ) : (
              <span>No source to cite</span>
            )}
          </div>
        </section>

        <aside className="src">
          {evidence.length > 0 ? (
            <>
              <p className="cap">
                <span>From {domainOfUrl(citationUrl)}</span>
                <span>hover a sentence</span>
              </p>
              {evidence.map((ev, idx) => {
                const cleanSnippet = stripChunkPrefix(
                  ev.snippet,
                  ev.source_title,
                  ev.section_heading,
                );
                const parts = highlightFiguresInText(cleanSnippet, displayBody);
                return (
                  <div
                    key={ev.chunk_id}
                    className={`quote ${activeEvidenceIdx === idx ? "on" : ""}`}
                  >
                    <small>{ev.section_heading}</small>
                    {parts.map((part, pIdx) =>
                      part.matched ? (
                        <mark key={pIdx}>{part.text}</mark>
                      ) : (
                        <React.Fragment key={pIdx}>{part.text}</React.Fragment>
                      ),
                    )}
                  </div>
                );
              })}
              {citationUrl && (
                <a
                  href={citationUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ fontSize: 14, fontWeight: 700, color: "var(--sageI)" }}
                >
                  Open the page →
                </a>
              )}
            </>
          ) : item.status === "NOT_COVERED" || item.draft.attempted_docs.length > 0 ? (
            <>
              <p className="cap">
                <span>Official pages searched</span>
              </p>
              <ul className="searched">
                {item.draft.attempted_docs.map((doc, idx) => (
                  <li key={idx}>{doc}</li>
                ))}
              </ul>
            </>
          ) : (
            <>
              <p className="cap">
                <span>Points the investor to</span>
              </p>
              <p style={{ fontWeight: 700 }}>{sourceTitle || "Official investor guide"}</p>
              {citationUrl && (
                <a
                  href={citationUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="mut"
                  style={{ fontSize: 14 }}
                >
                  {domainOfUrl(citationUrl)}
                </a>
              )}
            </>
          )}
        </aside>
      </div>

      {!editing && !isDone && problems.length > 0 && (
        <div className="fix">
          <p>
            <b>Fix before approving.</b> {problems.map((p) => p.msg).join(" ")}
          </p>
          <div className="row">
            {badSentenceIndices.size > 0 && (
              <button
                type="button"
                className="btn sm"
                disabled={busy}
                onClick={() => void handleRemoveBadSentences()}
              >
                Remove that sentence
              </button>
            )}
            <button
              type="button"
              className="btn sm warn"
              disabled={busy}
              onClick={beginEdit}
            >
              Edit reply
            </button>
          </div>
        </div>
      )}

      {isDone && context === "ask" ? (
        <div className={`nextup rise ${item.status === "APPROVED" ? "t-sage" : "t-grey"}`}>
          <div>
            <b>
              {item.status === "APPROVED"
                ? "Approved. Ready to send to the investor."
                : "Rejected. It won't be sent."}
            </b>
            <span>What would you like to do next?</span>
          </div>
          <div className="row">
            <button
              type="button"
              className="btn"
              onClick={() => onAskAnother?.()}
            >
              Ask another question
            </button>
            {queueCount > 0 && (
              <Link className="btn line" href="/queue">
                Review the next reply ({queueCount})
              </Link>
            )}
          </div>
        </div>
      ) : isDone ? (
        <div className={`decided ${item.status === "APPROVED" ? "t-sage" : "t-grey"}`}>
          {item.status === "APPROVED"
            ? "Approved. Ready to send to the investor."
            : item.status === "ERROR"
              ? "Marked as failed."
              : "Rejected."}
        </div>
      ) : editing ? (
        <div className="acts">
          <button
            type="button"
            className="btn"
            disabled={busy || Boolean(editPii) || !editText.trim()}
            onClick={() => void submitEdit(editText)}
          >
            {busy ? "Saving…" : "Save"}
          </button>
          <button
            type="button"
            className="btn line"
            disabled={busy}
            onClick={() => {
              setEditing(false);
              setInlineError(null);
            }}
          >
            Cancel
          </button>
        </div>
      ) : (
        <div className="acts">
          <button
            type="button"
            className="btn"
            disabled={busy || problems.length > 0}
            onClick={() => void handleDecision("approve")}
          >
            Approve
          </button>
          <button
            type="button"
            className="btn line"
            disabled={busy}
            onClick={beginEdit}
          >
            Edit
          </button>
          <button
            type="button"
            className="btn warn"
            disabled={busy}
            onClick={() => void handleDecision("reject")}
          >
            Reject
          </button>
          <span className="note">Affects this reply only</span>
        </div>
      )}
    </article>
  );
}
