"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { apiFetch } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import type { QueueItem } from "@/lib/types";
import { AnswerCard } from "@/components/AnswerCard";
import { IconBack, IconOk } from "@/components/Icons";

const WRITING_STEPS = [
  "Checked for personal details",
  "Understood the question",
  "Searching official pages",
  "Checking the reply",
];

export function AskView() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const idParam = searchParams.get("id");

  const { asking, setAsking, setFocusHomeSearch, askQuestion, drawer, dialog } = useApp();
  const [loadedItem, setLoadedItem] = useState<QueueItem | null>(null);
  const [loadingId, setLoadingId] = useState(false);
  const [isEditing, setIsEditing] = useState(false);

  const item =
    asking.item && (!idParam || asking.item.id === idParam)
      ? asking.item
      : loadedItem;

  useEffect(() => {
    if (!idParam) {
      setLoadedItem(null);
      return;
    }
    if (asking.item && asking.item.id === idParam) {
      setLoadedItem(asking.item);
      return;
    }
    let active = true;
    setLoadingId(true);
    apiFetch(`/api/queue/${encodeURIComponent(idParam)}`)
      .then((res) => (res.ok ? (res.json() as Promise<QueueItem>) : null))
      .then((data) => {
        if (active) {
          setLoadedItem(data);
          if (data) {
            setAsking({
              active: true,
              questionText: data.sanitized_text,
              step: 4,
              item: data,
              rateLimitSeconds: null,
              error: null,
            });
          }
          setLoadingId(false);
        }
      })
      .catch(() => {
        if (active) setLoadingId(false);
      });
    return () => {
      active = false;
    };
  }, [asking.item, idParam, setAsking]);

  const handleNewQuestion = useCallback(() => {
    setFocusHomeSearch(true);
    setAsking({
      active: false,
      questionText: "",
      step: 0,
      item: null,
      rateLimitSeconds: null,
      error: null,
    });
    router.push("/");
  }, [router, setAsking, setFocusHomeSearch]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !isEditing && !drawer && !dialog) {
        handleNewQuestion();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [dialog, drawer, handleNewQuestion, isEditing]);

  const isOpen =
    item &&
    item.status !== "APPROVED" &&
    item.status !== "REJECTED" &&
    item.status !== "ERROR";

  return (
    <div style={{ maxWidth: 1000 }}>
      <div className="askbar">
        <button type="button" className="btn line sm" onClick={handleNewQuestion}>
          <IconBack /> New question
        </button>
        <span className="mut">or press Esc</span>
      </div>

      {asking.rateLimitSeconds !== null ? (
        <div className="writing rise">
          <h2 className="q">{asking.questionText}</h2>
          <p className="warn">
            {asking.rateLimitSeconds > 0
              ? `Too many questions right now. You can ask again in ${asking.rateLimitSeconds}s.`
              : "You can try asking again now."}
          </p>
          <div style={{ display: "flex", gap: 10 }}>
            <button
              type="button"
              className="btn"
              disabled={asking.rateLimitSeconds > 0}
              onClick={() => void askQuestion(asking.questionText)}
            >
              Ask again
            </button>
            <button type="button" className="btn line" onClick={handleNewQuestion}>
              Back home
            </button>
          </div>
        </div>
      ) : asking.error ? (
        <div className="writing rise">
          <h2 className="q">{asking.questionText}</h2>
          <p className="warn">{asking.error}</p>
          <div>
            <button type="button" className="btn line" onClick={handleNewQuestion}>
              Back home
            </button>
          </div>
        </div>
      ) : !item && (asking.active || loadingId) ? (
        <div className="writing rise">
          <h2 className="q">{asking.questionText || "Checking question…"}</h2>
          {WRITING_STEPS.map((label, idx) => (
            <div
              key={label}
              className={`wstep ${
                idx < asking.step ? "done" : idx === asking.step ? "now" : ""
              }`}
            >
              {idx < asking.step ? (
                <IconOk />
              ) : idx === asking.step ? (
                <span className="spin" />
              ) : (
                <span style={{ width: 18 }} />
              )}
              <span>{label}</span>
            </div>
          ))}
        </div>
      ) : item ? (
        <>
          <AnswerCard
            item={item}
            context="ask"
            onEditingChange={setIsEditing}
            onUpdated={(updated) => {
              setLoadedItem(updated);
              setAsking((prev) => ({ ...prev, item: updated }));
            }}
            onAskAnother={handleNewQuestion}
          />
          {isOpen && (
            <p className="mut" style={{ marginTop: 22, fontSize: 14 }}>
              Saved to the{" "}
              <Link href="/queue" style={{ color: "var(--pri)", fontWeight: 700 }}>
                review queue
              </Link>
              . You can approve it now or come back to it later.
            </p>
          )}
        </>
      ) : (
        <div className="card" style={{ display: "grid", gap: 12, justifyItems: "start" }}>
          <h2>Ask an investor question</h2>
          <p className="mut">
            Start from the home search bar to check an answer against official sources.
          </p>
          <button type="button" className="btn" onClick={handleNewQuestion}>
            Go to search
          </button>
        </div>
      )}
    </div>
  );
}
