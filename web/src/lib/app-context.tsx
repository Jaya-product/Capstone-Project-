"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { apiFetch, useAuth } from "@/lib/auth";
import { detectPiiClient } from "@/lib/helpers";
import type {
  ApprovalsListResponse,
  QueueItem,
  QueueListResponse,
  ReviewTrace,
  TraceEventItem,
  TraceExportResponse,
} from "@/lib/types";

export interface AskingState {
  active: boolean;
  questionText: string;
  step: number;
  item: QueueItem | null;
  rateLimitSeconds: number | null;
  error: string | null;
}

export type DrawerState =
  | { kind: "reviews"; themeTitle: string; reviews: ReviewTrace[]; loading: boolean }
  | { kind: "activity"; events: TraceEventItem[]; loading: boolean; error: string | null }
  | null;

export type DialogState =
  | { kind: "stuck"; item: QueueItem }
  | { kind: "signin"; reason?: string }
  | null;

interface ToastState {
  message: string;
  onUndo?: () => void | Promise<void>;
}

interface AppContextValue {
  queueCount: number;
  approvalsCount: number;
  refreshCounts: () => Promise<void>;
  homeHint: string | null;
  setHomeHint: (msg: string | null) => void;
  focusHomeSearch: boolean;
  setFocusHomeSearch: (v: boolean) => void;
  recentIds: string[];
  asking: AskingState;
  setAsking: React.Dispatch<React.SetStateAction<AskingState>>;
  askQuestion: (text: string) => Promise<void>;
  showToast: (message: string, onUndo?: () => void | Promise<void>) => void;
  toast: ToastState | null;
  hideToast: () => void;
  drawer: DrawerState;
  openReviewsDrawer: (themeTitle: string, reviewIds: string[]) => Promise<void>;
  openActivityDrawer: () => Promise<void>;
  closeDrawer: () => void;
  dialog: DialogState;
  openStuckDialog: (item: QueueItem) => void;
  openSignInDialog: (reason?: string) => void;
  closeDialog: () => void;
  pendingQuestionAfterSignIn: string | null;
  clearPendingQuestion: () => void;
}

const RECENT_STORAGE_KEY = "groww_ops_recent_q_ids";

const INITIAL_ASKING: AskingState = {
  active: false,
  questionText: "",
  step: 0,
  item: null,
  rateLimitSeconds: null,
  error: null,
};

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const { user, loading: authLoading, ensureSession } = useAuth();

  const [queueCount, setQueueCount] = useState(0);
  const [approvalsCount, setApprovalsCount] = useState(0);
  const [homeHint, setHomeHint] = useState<string | null>(null);
  const [focusHomeSearch, setFocusHomeSearch] = useState(false);
  const [recentIds, setRecentIds] = useState<string[]>([]);
  const [asking, setAsking] = useState<AskingState>(INITIAL_ASKING);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [drawer, setDrawer] = useState<DrawerState>(null);
  const [dialog, setDialog] = useState<DialogState>(null);
  const [pendingQuestionAfterSignIn, setPendingQuestionAfterSignIn] = useState<string | null>(null);

  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const rateTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    try {
      const raw = window.sessionStorage.getItem(RECENT_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as unknown;
        if (Array.isArray(parsed)) {
          setRecentIds(parsed.filter((x): x is string => typeof x === "string").slice(0, 10));
        }
      }
    } catch {
      // ignore storage errors
    }
  }, []);

  const recordRecentId = useCallback((id: string) => {
    setRecentIds((prev) => {
      const next = [id, ...prev.filter((x) => x !== id)].slice(0, 10);
      try {
        window.sessionStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);

  const refreshCounts = useCallback(async () => {
    try {
      const [qRes, aRes] = await Promise.all([apiFetch("/api/queue"), apiFetch("/api/approvals")]);
      if (qRes.ok) {
        const qData = (await qRes.json()) as QueueListResponse;
        const openCount = qData.items.filter(
          (i) => i.status !== "APPROVED" && i.status !== "REJECTED" && i.status !== "ERROR",
        ).length;
        setQueueCount(openCount);
      }
      if (aRes.ok) {
        const aData = (await aRes.json()) as ApprovalsListResponse;
        const waiting = aData.actions.filter(
          (a) => a.status === "PENDING" || a.status === "FAILED" || a.status === "EXECUTING",
        ).length;
        setApprovalsCount(waiting);
      }
    } catch {
      // silent background refresh
    }
  }, []);

  useEffect(() => {
    if (authLoading || !user) return;
    void refreshCounts();
  }, [authLoading, refreshCounts, user]);

  const hideToast = useCallback(() => {
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    setToast(null);
  }, []);

  const showToast = useCallback(
    (message: string, onUndo?: () => void | Promise<void>) => {
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
      setToast({ message, onUndo });
      toastTimerRef.current = setTimeout(() => {
        setToast(null);
      }, 4500);
    },
    [],
  );

  const openReviewsDrawer = useCallback(async (themeTitle: string, reviewIds: string[]) => {
    setDrawer({ kind: "reviews", themeTitle, reviews: [], loading: true });
    try {
      const ids = reviewIds.slice(0, 5);
      const loaded = await Promise.all(
        ids.map(async (rid) => {
          const res = await apiFetch(`/api/reviews/${encodeURIComponent(rid)}`);
          if (!res.ok) return null;
          return (await res.json()) as ReviewTrace;
        }),
      );
      setDrawer({
        kind: "reviews",
        themeTitle,
        reviews: loaded.filter((r): r is ReviewTrace => r !== null),
        loading: false,
      });
    } catch {
      setDrawer({ kind: "reviews", themeTitle, reviews: [], loading: false });
    }
  }, []);

  const openActivityDrawer = useCallback(async () => {
    setDrawer({ kind: "activity", events: [], loading: true, error: null });
    try {
      const res = await apiFetch("/api/admin/traces?limit=50");
      if (!res.ok) {
        const msg =
          res.status === 403 || res.status === 401
            ? "Sign in as an admin to view the activity log."
            : "Could not load the activity log right now.";
        setDrawer({ kind: "activity", events: [], loading: false, error: msg });
        return;
      }
      const data = (await res.json()) as TraceExportResponse;
      setDrawer({ kind: "activity", events: data.events, loading: false, error: null });
    } catch {
      setDrawer({
        kind: "activity",
        events: [],
        loading: false,
        error: "Could not load the activity log right now.",
      });
    }
  }, []);

  const closeDrawer = useCallback(() => setDrawer(null), []);
  const openStuckDialog = useCallback((item: QueueItem) => setDialog({ kind: "stuck", item }), []);
  const openSignInDialog = useCallback(
    (reason?: string) => setDialog({ kind: "signin", reason }),
    [],
  );
  const closeDialog = useCallback(() => setDialog(null), []);
  const clearPendingQuestion = useCallback(() => setPendingQuestionAfterSignIn(null), []);

  const askQuestion = useCallback(
    async (rawText: string) => {
      const trimmed = rawText.trim();
      if (!trimmed) return;

      const pii = detectPiiClient(trimmed);
      if (pii) {
        setHomeHint(
          `We didn't save that because it contained ${pii}. Remove personal details and ask again.`,
        );
        setFocusHomeSearch(true);
        setAsking(INITIAL_ASKING);
        router.push("/");
        return;
      }

      let activeUser = user;
      if (!activeUser && authLoading) {
        activeUser = await ensureSession();
      }
      if (!activeUser) {
        setPendingQuestionAfterSignIn(trimmed);
        setDialog({ kind: "signin", reason: "Sign in as a reviewer or admin to ask a question." });
        return;
      }

      setHomeHint(null);
      if (rateTimerRef.current) clearInterval(rateTimerRef.current);

      setAsking({
        active: true,
        questionText: trimmed,
        step: 0,
        item: null,
        rateLimitSeconds: null,
        error: null,
      });
      router.push("/ask");

      const stepTimer = setInterval(() => {
        setAsking((prev) => {
          if (!prev.active || prev.item || prev.rateLimitSeconds !== null || prev.error) {
            return prev;
          }
          return { ...prev, step: Math.min(3, prev.step + 1) };
        });
      }, 420);

      try {
        const res = await apiFetch("/api/queue/ingest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question_text: trimmed }),
        });

        clearInterval(stepTimer);

        if (res.status === 400) {
          setAsking(INITIAL_ASKING);
          setHomeHint(
            "We didn't save that because it contained personal details. Remove personal details and ask again.",
          );
          setFocusHomeSearch(true);
          router.push("/");
          return;
        }

        if (res.status === 401) {
          setAsking(INITIAL_ASKING);
          setPendingQuestionAfterSignIn(trimmed);
          setDialog({ kind: "signin", reason: "Your session expired. Sign in to ask a question." });
          return;
        }

        if (res.status === 429) {
          const retryRaw = res.headers.get("Retry-After");
          const parsedRetry = retryRaw ? Number.parseInt(retryRaw, 10) : 30;
          const initialSec = Number.isFinite(parsedRetry) && parsedRetry > 0 ? parsedRetry : 30;
          setAsking({
            active: true,
            questionText: trimmed,
            step: 0,
            item: null,
            rateLimitSeconds: initialSec,
            error: null,
          });
          rateTimerRef.current = setInterval(() => {
            setAsking((prev) => {
              if (prev.rateLimitSeconds === null || prev.rateLimitSeconds <= 1) {
                if (rateTimerRef.current) clearInterval(rateTimerRef.current);
                return { ...prev, rateLimitSeconds: 0 };
              }
              return { ...prev, rateLimitSeconds: prev.rateLimitSeconds - 1 };
            });
          }, 1000);
          return;
        }

        if (!res.ok) {
          const errData = (await res.json().catch(() => ({}))) as { detail?: string };
          setAsking({
            active: true,
            questionText: trimmed,
            step: 0,
            item: null,
            rateLimitSeconds: null,
            error: errData.detail || "Something went wrong while checking official sources.",
          });
          return;
        }

        const item = (await res.json()) as QueueItem;
        recordRecentId(item.id);
        setAsking({
          active: true,
          questionText: item.sanitized_text,
          step: 4,
          item,
          rateLimitSeconds: null,
          error: null,
        });
        void refreshCounts();
        router.replace(`/ask?id=${encodeURIComponent(item.id)}`);
      } catch {
        clearInterval(stepTimer);
        setAsking({
          active: true,
          questionText: trimmed,
          step: 0,
          item: null,
          rateLimitSeconds: null,
          error: "Could not reach the server. Check that the API is running and try again.",
        });
      }
    },
    [authLoading, ensureSession, recordRecentId, refreshCounts, router, user],
  );

  return (
    <AppContext.Provider
      value={{
        queueCount,
        approvalsCount,
        refreshCounts,
        homeHint,
        setHomeHint,
        focusHomeSearch,
        setFocusHomeSearch,
        recentIds,
        asking,
        setAsking,
        askQuestion,
        showToast,
        toast,
        hideToast,
        drawer,
        openReviewsDrawer,
        openActivityDrawer,
        closeDrawer,
        dialog,
        openStuckDialog,
        openSignInDialog,
        closeDialog,
        pendingQuestionAfterSignIn,
        clearPendingQuestion,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) {
    throw new Error("useApp must be used inside AppProvider");
  }
  return ctx;
}
