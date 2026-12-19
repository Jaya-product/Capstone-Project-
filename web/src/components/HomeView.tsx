"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { apiFetch } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  analyzeDraftChecks,
  detectPiiClient,
  formatShortDate,
  formatTrendLabel,
  readableThemeName,
} from "@/lib/helpers";
import type {
  ApprovalsListResponse,
  ExplainersListResponse,
  QueueItem,
  QueueListResponse,
  SourcesListResponse,
  WeeklyRunDetail,
  WeeklyRunsList,
} from "@/lib/types";
import {
  BrandMark,
  IconArrowRight,
  IconBookmark,
  IconChart,
  IconCheck,
  IconClock,
  IconInbox,
  IconSearch,
  IconShield,
  IconSparkUpRight,
} from "@/components/Icons";

const SUGGESTED_QUESTIONS = [
  "What is the exit load on HDFC Flexi Cap?",
  "Should I invest in HDFC Mid-Cap Fund right now?",
  "How do I set up AutoPay for my SIP?",
];

function MiniSparkline({ values }: { values: number[] }) {
  const series = values.length > 1 ? values : [values[0] || 20, values[0] || 20];
  const mx = Math.max(...series);
  const mn = Math.min(...series) * 0.9;
  const n = series.length;
  const points = series.map((v, i) => [
    n === 1 ? 50 : (i / (n - 1)) * 100,
    100 - ((v - mn) / (mx - mn || 1)) * 90,
  ]);
  const d = "M" + points.map((p) => `${p[0]} ${p[1]}`).join("L");
  return (
    <svg
      className="spark"
      viewBox="0 0 100 100"
      preserveAspectRatio="none"
      aria-hidden="true"
    >
      <path d={`${d}L100 100L0 100Z`} fill="currentColor" opacity="0.12" />
      <path
        d={d}
        fill="none"
        stroke="currentColor"
        strokeWidth="2.5"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function HomeView() {
  const router = useRouter();
  const {
    homeHint,
    setHomeHint,
    focusHomeSearch,
    setFocusHomeSearch,
    recentIds,
    askQuestion,
  } = useApp();

  const [term, setTerm] = useState("");
  const [focused, setFocused] = useState(false);

  const [queueItems, setQueueItems] = useState<QueueItem[]>([]);
  const [latestPulse, setLatestPulse] = useState<WeeklyRunDetail | null>(null);
  const [sparkSeries, setSparkSeries] = useState<number[]>([]);
  const [approvalsPending, setApprovalsPending] = useState<number>(0);
  const [explainerCounts, setExplainerCounts] = useState({ active: 0, staged: 0 });
  const [sourcesSummary, setSourcesSummary] = useState({ total: 34, lastChecked: "15 Dec" });

  const inputRef = useRef<HTMLInputElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (focusHomeSearch) {
      setTerm("");
      inputRef.current?.focus();
      setFocusHomeSearch(false);
    }
  }, [focusHomeSearch, setFocusHomeSearch]);

  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) {
        setFocused(false);
      }
    }
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, []);

  useEffect(() => {
    let active = true;

    async function loadHomeSummary() {
      const [qRes, rRes, lRes, aRes, eRes, sRes] = await Promise.all([
        apiFetch("/api/queue").catch(() => null),
        apiFetch("/api/weekly/runs").catch(() => null),
        apiFetch("/api/weekly/latest").catch(() => null),
        apiFetch("/api/approvals").catch(() => null),
        apiFetch("/api/explainers").catch(() => null),
        apiFetch("/api/sources").catch(() => null),
      ]);

      if (!active) return;

      if (qRes?.ok) {
        const qData = (await qRes.json()) as QueueListResponse;
        setQueueItems(qData.items);
      }
      if (aRes?.ok) {
        const aData = (await aRes.json()) as ApprovalsListResponse;
        const waiting = aData.actions.filter(
          (a) => a.status === "PENDING" || a.status === "FAILED" || a.status === "EXECUTING",
        ).length;
        setApprovalsPending(waiting);
      }
      if (eRes?.ok) {
        const eData = (await eRes.json()) as ExplainersListResponse;
        setExplainerCounts({
          active: eData.active_count,
          staged: eData.explainers.filter((e) => e.status === "STAGED").length,
        });
      }
      if (sRes?.ok) {
        const sData = (await sRes.json()) as SourcesListResponse;
        const latestIso = sData.sources
          .map((s) => s.last_checked_at)
          .filter((d): d is string => Boolean(d))
          .sort()
          .at(-1);
        setSourcesSummary({
          total: sData.total,
          lastChecked: latestIso ? formatShortDate(latestIso) : "15 Dec",
        });
      }

      let latestDetail: WeeklyRunDetail | null = null;
      if (lRes?.ok) {
        latestDetail = (await lRes.json()) as WeeklyRunDetail;
        setLatestPulse(latestDetail);
      }

      if (rRes?.ok && latestDetail?.themes[0]) {
        const topKey = latestDetail.themes[0].theme_name;
        const runsData = (await rRes.json()) as WeeklyRunsList;
        const completed = runsData.runs
          .filter((r) => r.status === "AWAITING_APPROVAL" || r.status === "NO_COVERAGE_PARTIAL")
          .slice(0, 12);
        const byWeek = new Map<string, string>();
        for (const r of completed) {
          if (!byWeek.has(r.week_label)) byWeek.set(r.week_label, r.id);
        }
        const orderedWeeks = Array.from(byWeek.entries()).sort((a, b) =>
          a[0].localeCompare(b[0]),
        );
        if (orderedWeeks.length > 1) {
          const details = await Promise.all(
            orderedWeeks.map(async ([, runId]) => {
              const res = await apiFetch(`/api/weekly/runs/${encodeURIComponent(runId)}`);
              return res.ok ? ((await res.json()) as WeeklyRunDetail) : null;
            }),
          );
          if (!active) return;
          const series = details
            .map((d) => d?.themes.find((t) => t.theme_name === topKey)?.review_count ?? null)
            .filter((n): n is number => n !== null);
          if (series.length > 1) {
            setSparkSeries(series);
            return;
          }
        }
        const trend0 = latestDetail.trends.find((t) => t.theme_name === topKey);
        if (trend0 && trend0.prev_count > 0) {
          setSparkSeries([trend0.prev_count, trend0.count]);
        } else {
          setSparkSeries([latestDetail.themes[0].review_count]);
        }
      }
    }

    void loadHomeSummary();
    return () => {
      active = false;
    };
  }, []);

  const typingPii = useMemo(() => detectPiiClient(term), [term]);

  const openItems = useMemo(
    () =>
      queueItems.filter(
        (q) => q.status !== "APPROVED" && q.status !== "REJECTED" && q.status !== "ERROR",
      ),
    [queueItems],
  );

  const needsFixCount = useMemo(
    () =>
      openItems.filter(
        (q) => analyzeDraftChecks(q, q.draft.draft_text, []).length > 0,
      ).length,
    [openItems],
  );

  const recentQuestions = useMemo(() => {
    if (recentIds.length === 0) return [];
    const byId = new Map(queueItems.map((q) => [q.id, q]));
    return recentIds
      .map((id) => byId.get(id))
      .filter((q): q is QueueItem => Boolean(q))
      .slice(0, 3);
  }, [queueItems, recentIds]);

  const askedBeforeMatches = useMemo(() => {
    const words = term
      .toLowerCase()
      .split(/\W+/)
      .filter((w) => w.length > 2);
    if (words.length === 0) return [];
    const threshold = Math.min(2, words.length);
    return queueItems
      .filter((q) => {
        const lower = q.sanitized_text.toLowerCase();
        return words.filter((w) => lower.includes(w)).length >= threshold;
      })
      .slice(0, 3);
  }, [queueItems, term]);

  const topTheme = latestPulse?.themes[0];
  const topTrend = topTheme
    ? latestPulse?.trends.find((t) => t.theme_name === topTheme.theme_name)
    : undefined;
  const topTrendInfo = formatTrendLabel(topTrend);
  const pulseHeadlineStat =
    topTrendInfo.pct !== null
      ? `${topTrendInfo.pct > 0 ? "+" : ""}${topTrendInfo.pct}%`
      : topTheme
        ? String(topTheme.review_count)
        : "—";

  const showRecentDropdown =
    focused && !term.trim() && !homeHint && !typingPii && recentQuestions.length > 0;
  const showAskedBeforeDropdown =
    focused && term.trim().length > 0 && !typingPii && askedBeforeMatches.length > 0;

  return (
    <section className="hm rise">
      <div className="brand">
        <BrandMark />
        Groww Ops
      </div>
      <p className="tagline">Answers for investors, checked against official sources.</p>

      <div className="sbox" ref={boxRef}>
        <form
          className="sbar"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            setFocused(false);
            void askQuestion(term);
          }}
        >
          <IconSearch />
          <input
            ref={inputRef}
            id="q"
            placeholder="Ask an investor question"
            aria-label="Ask an investor question"
            autoComplete="off"
            value={term}
            onFocus={() => setFocused(true)}
            onChange={(e) => {
              setTerm(e.target.value);
              if (homeHint) setHomeHint(null);
            }}
          />
          <button type="submit" className="btn">
            Ask
          </button>
        </form>

        <p className={`hint ${typingPii || homeHint ? "bad" : ""}`} id="hint">
          {typingPii
            ? `This looks like ${typingPii}. Remove it before you ask.`
            : homeHint
              ? homeHint
              : "Leave out PAN, phone and account numbers. Replies only use official HDFC, AMFI, SEBI and Groww pages."}
        </p>

        {showRecentDropdown && (
          <div className="sugg">
            <p>Your recent questions</p>
            {recentQuestions.map((q) => (
              <button
                key={q.id}
                type="button"
                className="sg"
                onClick={() => {
                  setFocused(false);
                  router.push(`/ask?id=${encodeURIComponent(q.id)}`);
                }}
              >
                <IconClock />
                <span>{q.sanitized_text}</span>
                {q.status === "APPROVED" ? (
                  <span className="tag t-sage">Approved</span>
                ) : q.status === "REJECTED" ? (
                  <span className="tag t-grey">Rejected</span>
                ) : (
                  <span className="tag t-butter">In review</span>
                )}
              </button>
            ))}
          </div>
        )}

        {showAskedBeforeDropdown && (
          <div className="sugg">
            <p>Asked before</p>
            {askedBeforeMatches.map((q) => (
              <button
                key={q.id}
                type="button"
                className="sg"
                onClick={() => {
                  setFocused(false);
                  router.push(`/queue?id=${encodeURIComponent(q.id)}`);
                }}
              >
                <IconClock />
                <span>{q.sanitized_text}</span>
                {q.status === "APPROVED" ? (
                  <span className="tag t-sage">Answered</span>
                ) : (
                  <span className="tag t-butter">In review</span>
                )}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="chips" aria-label="Suggested questions">
        {SUGGESTED_QUESTIONS.map((qText) => (
          <button
            key={qText}
            type="button"
            className="chip"
            onClick={() => void askQuestion(qText)}
          >
            <IconSparkUpRight />
            {qText}
          </button>
        ))}
      </div>

      <div className="fcards">
        <Link className="fc c-butter" href="/queue">
          <span className="fh">
            <span className="fi">
              <IconInbox />
            </span>
            <span className="go">
              <IconArrowRight />
            </span>
          </span>
          <b className="fn">{openItems.length}</b>
          <span className="fl">Replies to review</span>
          <span className="fs">
            {needsFixCount > 0
              ? `${needsFixCount} ${needsFixCount === 1 ? "needs" : "need"} a fix before approving`
              : "All checked against their sources"}
          </span>
        </Link>

        <Link className="fc c-peach" href="/pulse">
          <span className="fh">
            <span className="fi">
              <IconChart />
            </span>
            <span className="go">
              <IconArrowRight />
            </span>
          </span>
          <b className="fn">{pulseHeadlineStat}</b>
          <span className="fl">
            {topTheme ? readableThemeName(topTheme.theme_name) : "Weekly pulse"}
          </span>
          <span className="fs">Top complaint in this week&apos;s pulse</span>
          {sparkSeries.length > 0 && <MiniSparkline values={sparkSeries} />}
        </Link>

        <Link className="fc c-peri" href="/approvals">
          <span className="fh">
            <span className="fi">
              <IconCheck />
            </span>
            <span className="go">
              <IconArrowRight />
            </span>
          </span>
          <b className="fn">{approvalsPending}</b>
          <span className="fl">Approvals waiting</span>
          <span className="fs">
            {approvalsPending > 0
              ? "Report, email drafts and explainer"
              : "Everything for this week is done"}
          </span>
        </Link>
      </div>

      <div className="fmini">
        <Link href="/explainers">
          <span className="fi">
            <IconBookmark />
          </span>
          <span>
            <b>Explainers</b>
            <small>
              {explainerCounts.active} in use
              {explainerCounts.staged > 0
                ? `, ${explainerCounts.staged} waiting for approval`
                : ""}
            </small>
          </span>
          <span className="go">
            <IconArrowRight />
          </span>
        </Link>

        <Link href="/sources">
          <span className="fi">
            <IconShield />
          </span>
          <span>
            <b>Official sources</b>
            <small>
              {sourcesSummary.total} pages, last checked {sourcesSummary.lastChecked}
            </small>
          </span>
          <span className="go">
            <IconArrowRight />
          </span>
        </Link>
      </div>
    </section>
  );
}
