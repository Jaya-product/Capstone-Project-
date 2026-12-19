"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch, useAuth } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  formatTimeHHMM,
  hasExplainerGap,
  weekDateLabel,
} from "@/lib/helpers";
import type {
  ActionType,
  ApprovalActionItem,
  ApprovalsListResponse,
  CanonicalExplainer,
  ExplainersListResponse,
} from "@/lib/types";
import { IconBookmark, IconDoc, IconMail } from "@/components/Icons";

type FilterTab = "all" | "pending" | "done" | "rejected";

const ACTION_META: Record<
  ActionType,
  { title: string; icon: "doc" | "mail" | "book"; tone: string; destFallback: string }
> = {
  DOC_APPEND_PULSE: {
    title: "Add the pulse to the weekly report",
    icon: "doc",
    tone: "t-peri",
    destFallback: "Google Doc: weekly report",
  },
  DOC_APPEND_EXPLAINER: {
    title: "Add the explainer to the weekly report",
    icon: "doc",
    tone: "t-peri",
    destFallback: "Google Doc: weekly report",
  },
  GMAIL_DRAFT_PULSE: {
    title: "Create an email draft of the pulse",
    icon: "mail",
    tone: "t-butter",
    destFallback: "Gmail draft for the product team. You send it yourself.",
  },
  GMAIL_DRAFT_EXPLAINER: {
    title: "Create an email draft of the explainer",
    icon: "mail",
    tone: "t-butter",
    destFallback: "Gmail draft for support leads. You send it yourself.",
  },
  EXPLAINER_ACTIVATE: {
    title: "Use the explainer in future replies",
    icon: "book",
    tone: "t-sage",
    destFallback: "Similar questions will be answered from it first.",
  },
};

function plainDestination(act: ApprovalActionItem): string {
  const meta = ACTION_META[act.action_type];
  if (act.action_type === "EXPLAINER_ACTIVATE") {
    return meta.destFallback;
  }
  if (act.action_type.startsWith("GMAIL_")) {
    return meta.destFallback;
  }
  return act.target_label.replace(/\(configured single Doc ID\)/i, "").trim() || meta.destFallback;
}

export function ApprovalsPanel() {
  const { user } = useAuth();
  const { refreshCounts, showToast, openSignInDialog } = useApp();

  const [data, setData] = useState<ApprovalsListResponse | null>(null);
  const [explainersById, setExplainersById] = useState<Record<string, CanonicalExplainer>>({});
  const [filter, setFilter] = useState<FilterTab>("all");
  const [previewOpen, setPreviewOpen] = useState<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [failedInline, setFailedInline] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [appRes, expRes] = await Promise.all([
        apiFetch("/api/approvals"),
        apiFetch("/api/explainers"),
      ]);
      if (!appRes.ok) throw new Error(`HTTP ${appRes.status}`);
      const appBody = (await appRes.json()) as ApprovalsListResponse;
      setData(appBody);
      if (expRes.ok) {
        const expBody = (await expRes.json()) as ExplainersListResponse;
        const map: Record<string, CanonicalExplainer> = {};
        expBody.explainers.forEach((e) => {
          map[e.id] = e;
        });
        setExplainersById(map);
      }
    } catch {
      setError("Could not load approvals right now.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleDecision(act: ApprovalActionItem, verb: "approve" | "reject") {
    if (!user) {
      openSignInDialog(`Sign in as a reviewer or admin to ${verb} this action.`);
      return;
    }
    setBusyId(act.id);
    setFailedInline((prev) => {
      const next = { ...prev };
      delete next[act.id];
      return next;
    });

    try {
      const res = await apiFetch(`/api/approvals/${encodeURIComponent(act.id)}/${verb}`, {
        method: "POST",
      });
      if (res.status === 401) {
        openSignInDialog("Your session expired. Sign in again to continue.");
        return;
      }
      if (res.status === 502 || res.status === 503) {
        const msg = act.action_type.startsWith("GMAIL_")
          ? "Gmail didn't respond, so no draft was made. Trying again won't create a duplicate."
          : "That service didn't respond, so nothing was changed. Trying again won't create a duplicate.";
        setFailedInline((prev) => ({ ...prev, [act.id]: msg }));
        showToast("That one didn't go through. Try again.");
        await loadAll();
        return;
      }
      if (!res.ok) {
        const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
        setFailedInline((prev) => ({
          ...prev,
          [act.id]: errBody.detail || "Could not complete this decision.",
        }));
        await loadAll();
        return;
      }

      await loadAll();
      void refreshCounts();
      if (verb === "reject") {
        showToast("Rejected. The others are unchanged.");
      } else if (act.action_type === "EXPLAINER_ACTIVATE") {
        showToast("Explainer is now in use for future replies.");
      } else {
        showToast("Done.");
      }
    } catch {
      setFailedInline((prev) => ({
        ...prev,
        [act.id]: "Could not reach the server. Please try again.",
      }));
    } finally {
      setBusyId(null);
    }
  }

  const filteredActions = useMemo(() => {
    const all = data?.actions ?? [];
    return all.filter((a) => {
      if (filter === "all") return true;
      if (filter === "pending") {
        return a.status === "PENDING" || a.status === "FAILED" || a.status === "EXECUTING";
      }
      if (filter === "done") return a.status === "EXECUTED";
      return a.status === "REJECTED" || a.status === "SUPERSEDED";
    });
  }, [data?.actions, filter]);

  const weekLabelText = weekDateLabel(data?.latest_run_week);
  const actionCountWord = data?.actions.length === 2 ? "Two" : "Five";

  return (
    <section>
      <div style={{ marginBottom: 22 }}>
        <h1 className="pg">Approvals</h1>
        <p className="sub">
          {actionCountWord} things from the week of {weekLabelText} need a decision. Each one runs
          only when you approve it, and only that one.
        </p>
      </div>

      <div className="tabs" style={{ marginBottom: 18 }}>
        {(
          [
            ["all", "All"],
            ["pending", "Waiting"],
            ["done", "Done"],
            ["rejected", "Rejected"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            className="tab"
            aria-pressed={filter === key}
            onClick={() => setFilter(key)}
          >
            {label}
          </button>
        ))}
      </div>

      {error && (
        <p className="warn" style={{ marginBottom: 16 }}>
          {error}
        </p>
      )}

      {loading && !data ? (
        <p className="mut">
          <span className="spin" /> Loading approvals…
        </p>
      ) : filteredActions.length === 0 ? (
        <div className="card mut">Nothing here.</div>
      ) : (
        <div style={{ display: "grid", gap: 14 }}>
          {filteredActions.map((act) => {
            const meta = ACTION_META[act.action_type];
            const isBusy = busyId === act.id || act.status === "EXECUTING";
            const isShow = Boolean(previewOpen[act.id]);
            const linkedExplainer =
              act.action_type === "EXPLAINER_ACTIVATE"
                ? explainersById[act.entity_id]
                : undefined;
            const showGapWarn =
              act.action_type === "EXPLAINER_ACTIVATE" &&
              act.status === "PENDING" &&
              linkedExplainer &&
              hasExplainerGap(linkedExplainer.bullets);
            const failureMessage =
              failedInline[act.id] ||
              (act.status === "FAILED"
                ? act.action_type.startsWith("GMAIL_")
                  ? "Gmail didn't respond, so no draft was made. Trying again won't create a duplicate."
                  : "Couldn't complete this step. Trying again won't create a duplicate."
                : null);

            return (
              <article
                key={act.id}
                className="card acard rise"
                data-action-id={act.id}
                data-action-type={act.action_type}
              >
                <span className={`ic ${meta.tone}`}>
                  {meta.icon === "doc" ? (
                    <IconDoc />
                  ) : meta.icon === "mail" ? (
                    <IconMail />
                  ) : (
                    <IconBookmark />
                  )}
                </span>

                <div>
                  <h3 style={{ fontSize: 17 }}>{meta.title}</h3>
                  <p className="mut" style={{ fontSize: 14 }}>
                    {plainDestination(act)}
                  </p>
                </div>

                <div className="r">
                  {act.status === "EXECUTED" ? (
                    <span className="tag t-sage">
                      ✓ Done {formatTimeHHMM(act.executed_at || act.decided_at)}
                    </span>
                  ) : act.status === "REJECTED" || act.status === "SUPERSEDED" ? (
                    <span className="tag t-grey">
                      {act.status === "SUPERSEDED" ? "Replaced" : "Rejected"}
                    </span>
                  ) : isBusy ? (
                    <span className="tag t-butter">
                      <span className="spin" /> Working
                    </span>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="btn line sm"
                        onClick={() =>
                          setPreviewOpen((prev) => ({
                            ...prev,
                            [act.id]: !prev[act.id],
                          }))
                        }
                      >
                        {isShow ? "Hide" : "Preview"}
                      </button>
                      <button
                        type="button"
                        className="btn sm"
                        onClick={() => void handleDecision(act, "approve")}
                      >
                        {act.status === "FAILED" ? "Try again" : "Approve"}
                      </button>
                      {act.status === "PENDING" && (
                        <button
                          type="button"
                          className="btn warn sm"
                          onClick={() => void handleDecision(act, "reject")}
                        >
                          Reject
                        </button>
                      )}
                    </>
                  )}
                </div>

                {failureMessage && <p className="warn er">{failureMessage}</p>}

                {showGapWarn && (
                  <p className="warn er">
                    This explainer has a line where contact details were removed. It may read oddly
                    in replies.
                  </p>
                )}

                {isShow && <pre>{act.payload_preview}</pre>}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
