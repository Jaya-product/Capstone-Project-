"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { apiFetch } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  analyzeDraftChecks,
  formatRelativeTime,
  isQuestionStuck,
} from "@/lib/helpers";
import type { QueueItem, QueueListResponse } from "@/lib/types";
import { AnswerCard } from "@/components/AnswerCard";

function queueTag(item: QueueItem): { label: string; cls: string } {
  if (isQuestionStuck(item)) return { label: "Taking too long", cls: "t-peach" };
  if (item.status === "PROCESSING" || item.status === "QUEUED") {
    return { label: "Preparing reply", cls: "t-butter" };
  }
  if (item.status === "APPROVED") return { label: "Approved", cls: "t-sage" };
  if (item.status === "REJECTED") return { label: "Rejected", cls: "t-grey" };
  if (item.status === "ERROR") return { label: "Failed", cls: "t-grey" };
  if (analyzeDraftChecks(item, item.draft.draft_text, []).length > 0) {
    return { label: "Needs a fix", cls: "t-peach" };
  }
  if (item.status === "NOT_COVERED") return { label: "No answer found", cls: "t-butter" };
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

export function QuestionQueuePanel() {
  const searchParams = useSearchParams();
  const idParam = searchParams.get("id");
  const { openStuckDialog, showToast, refreshCounts } = useApp();

  const [items, setItems] = useState<QueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"todo" | "done">("todo");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [editing, setEditing] = useState(false);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch("/api/queue");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as QueueListResponse;
      setItems(data.items);
    } catch {
      setError("Could not load the review queue right now.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadQueue();
    const handler = () => {
      void loadQueue();
    };
    window.addEventListener("groww-ops:queue-updated", handler);
    return () => window.removeEventListener("groww-ops:queue-updated", handler);
  }, [loadQueue]);

  const todoItems = useMemo(
    () =>
      items.filter(
        (i) => i.status !== "APPROVED" && i.status !== "REJECTED" && i.status !== "ERROR",
      ),
    [items],
  );

  const doneItems = useMemo(
    () =>
      items.filter(
        (i) => i.status === "APPROVED" || i.status === "REJECTED" || i.status === "ERROR",
      ),
    [items],
  );

  useEffect(() => {
    if (!idParam || items.length === 0) return;
    const match = items.find((i) => i.id === idParam);
    if (match) {
      const isDone =
        match.status === "APPROVED" ||
        match.status === "REJECTED" ||
        match.status === "ERROR";
      setTab(isDone ? "done" : "todo");
      setSelectedId(match.id);
      setMobileOpen(true);
    }
  }, [idParam, items]);

  const activeList = tab === "todo" ? todoItems : doneItems;

  const selectedItem = useMemo(() => {
    const exact = activeList.find(
      (x) => x.id === selectedId && !isQuestionStuck(x),
    );
    if (exact) return exact;
    return activeList.find((x) => !isQuestionStuck(x)) || null;
  }, [activeList, selectedId]);

  const openReviewableCount = useMemo(
    () => todoItems.filter((x) => !isQuestionStuck(x)).length,
    [todoItems],
  );

  return (
    <section>
      <div style={{ marginBottom: 22 }}>
        <h1 className="pg">Review queue</h1>
        <p className="sub">
          Check each reply, then approve, edit or reject it. Nothing is sent to investors from here.
        </p>
      </div>

      {error && (
        <p className="warn" style={{ marginBottom: 18 }}>
          {error}
        </p>
      )}

      <div className={`qs ${mobileOpen ? "open" : ""}`}>
        <section className="ls">
          <div className="seg">
            <button
              type="button"
              aria-pressed={tab === "todo"}
              onClick={() => {
                setTab("todo");
                setMobileOpen(false);
                setEditing(false);
              }}
            >
              To review {openReviewableCount}
            </button>
            <button
              type="button"
              aria-pressed={tab === "done"}
              onClick={() => {
                setTab("done");
                setMobileOpen(false);
                setEditing(false);
              }}
            >
              Done {doneItems.length}
            </button>
          </div>

          <div style={{ display: "grid", gap: 4 }}>
            {loading ? (
              <p className="mut" style={{ padding: "20px 14px" }}>
                <span className="spin" /> Loading replies…
              </p>
            ) : activeList.length === 0 ? (
              <p className="mut" style={{ padding: "20px 14px" }}>
                Nothing here.
              </p>
            ) : (
              activeList.map((x) => {
                const tag = queueTag(x);
                const stuck = isQuestionStuck(x);
                const isSelected = selectedItem?.id === x.id;
                return (
                  <button
                    key={x.id}
                    type="button"
                    className="li"
                    aria-current={isSelected ? "true" : undefined}
                    onClick={() => {
                      if (stuck) {
                        openStuckDialog(x);
                        return;
                      }
                      if (editing) {
                        showToast("Save or cancel your edit first.");
                        return;
                      }
                      setSelectedId(x.id);
                      setMobileOpen(true);
                      window.scrollTo({ top: 0, behavior: "smooth" });
                    }}
                  >
                    <b>{x.sanitized_text}</b>
                    <span>
                      <span className={`tag ${tag.cls}`}>{tag.label}</span>
                      <span>{formatRelativeTime(x.created_at)}</span>
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </section>

        <section className="dt">
          {selectedItem ? (
            <>
              <button
                type="button"
                className="btn line sm back"
                style={{ marginBottom: 14 }}
                onClick={() => setMobileOpen(false)}
              >
                ← All replies
              </button>
              <AnswerCard
                item={selectedItem}
                context="queue"
                onEditingChange={setEditing}
                onUpdated={(updated) => {
                  setItems((prev) =>
                    prev.map((it) => (it.id === updated.id ? updated : it)),
                  );
                }}
                onDecided={(decided) => {
                  const remaining = todoItems.filter(
                    (it) => it.id !== decided.id && !isQuestionStuck(it),
                  );
                  const idx = todoItems.findIndex((it) => it.id === decided.id);
                  const nextItem =
                    remaining[idx] || remaining[idx - 1] || remaining[0] || null;
                  if (nextItem) {
                    setSelectedId(nextItem.id);
                  } else {
                    setMobileOpen(false);
                  }
                  void refreshCounts();
                }}
              />
            </>
          ) : (
            <div
              className="card"
              style={{ textAlign: "center", display: "grid", gap: 12, justifyItems: "center" }}
            >
              <h2>All caught up</h2>
              <p className="mut">
                New questions will appear here. You can also ask one.
              </p>
              <Link className="btn soft" href="/">
                Ask a question
              </Link>
            </div>
          )}
        </section>
      </div>
    </section>
  );
}
