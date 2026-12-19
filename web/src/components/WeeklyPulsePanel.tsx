"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { apiFetch, useAuth } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  formatExplainerBullet,
  formatTopicLabel,
  formatTrendLabel,
  hasExplainerGap,
  readableThemeName,
  weekDateLabel,
} from "@/lib/helpers";
import type {
  ApprovalsListResponse,
  QuestionFrequencyResponse,
  ReviewTrace,
  SourceItem,
  SourcesListResponse,
  WeeklyRunDetail,
  WeeklyRunMeta,
  WeeklyRunsList,
} from "@/lib/types";
import { IconLock, IconOk } from "@/components/Icons";

const RUN_STEPS = [
  "Removing personal details",
  "Grouping reviews into 5 themes",
  "Picking the top 3 and comparing with last week",
  "Writing the pulse and an explainer",
  "Getting the 5 approvals ready",
];

function PulseSparkline({ values }: { values: number[] }) {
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

export function WeeklyPulsePanel() {
  const { user, demoMode } = useAuth();
  const { openReviewsDrawer, showToast, refreshCounts, openSignInDialog } = useApp();
  const isAdmin = user?.role === "admin";
  const isDemoReviewer = demoMode && Boolean(user) && !isAdmin;

  const [availableWeeks, setAvailableWeeks] = useState<string[]>(["W12"]);
  const [selectedWeek, setSelectedWeek] = useState<string>("W12");
  const [runs, setRuns] = useState<WeeklyRunMeta[]>([]);
  const [detail, setDetail] = useState<WeeklyRunDetail | null>(null);
  const [sparkSeries, setSparkSeries] = useState<number[]>([]);
  const [frequency, setFrequency] = useState<QuestionFrequencyResponse | null>(null);
  const [approvalsPending, setApprovalsPending] = useState<number>(0);
  const [sourcesById, setSourcesById] = useState<Record<string, SourceItem>>({});
  const [themeQuotes, setThemeQuotes] = useState<Record<string, string>>({});

  const [loading, setLoading] = useState(true);
  const [runningStep, setRunningStep] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadRunDetail = useCallback(async (runId?: string) => {
    const url = runId ? `/api/weekly/runs/${encodeURIComponent(runId)}` : "/api/weekly/latest";
    const res = await apiFetch(url);
    if (res.status === 404) {
      setDetail(null);
      return null;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = (await res.json()) as WeeklyRunDetail;
    setDetail(d);
    return d;
  }, []);

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [runsRes, freqRes, srcRes, appRes] = await Promise.all([
        apiFetch("/api/weekly/runs"),
        apiFetch("/api/questions/frequency"),
        apiFetch("/api/sources"),
        apiFetch("/api/approvals"),
      ]);

      let runsList: WeeklyRunMeta[] = [];
      if (runsRes.ok) {
        const rData = (await runsRes.json()) as WeeklyRunsList;
        if (rData.available_weeks.length > 0) {
          setAvailableWeeks(rData.available_weeks);
        }
        runsList = rData.runs;
        setRuns(rData.runs);
      }
      if (freqRes.ok) {
        setFrequency((await freqRes.json()) as QuestionFrequencyResponse);
      }
      if (srcRes.ok) {
        const sData = (await srcRes.json()) as SourcesListResponse;
        const map: Record<string, SourceItem> = {};
        sData.sources.forEach((s) => {
          map[s.id] = s;
        });
        setSourcesById(map);
      }
      if (appRes.ok) {
        const aData = (await appRes.json()) as ApprovalsListResponse;
        setApprovalsPending(aData.pending_count);
      }

      const d = await loadRunDetail();
      if (d) {
        setSelectedWeek(d.run.week_label);
      } else if (runsList[0]) {
        setSelectedWeek(runsList[0].week_label);
      }
    } catch {
      setError("Could not load the weekly pulse right now.");
    } finally {
      setLoading(false);
    }
  }, [loadRunDetail]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  // Populate sparkline across available completed runs for the #1 theme
  useEffect(() => {
    const topKey = detail?.themes[0]?.theme_name;
    if (!topKey) {
      setSparkSeries([]);
      return;
    }
    let active = true;

    async function loadSpark() {
      const completed = runs.filter(
        (r) => r.status === "AWAITING_APPROVAL" || r.status === "NO_COVERAGE_PARTIAL",
      );
      const byWeek = new Map<string, string>();
      for (const r of completed) {
        if (!byWeek.has(r.week_label)) byWeek.set(r.week_label, r.id);
      }
      const ordered = Array.from(byWeek.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      if (ordered.length > 1) {
        const details = await Promise.all(
          ordered.map(async ([, id]) => {
            const res = await apiFetch(`/api/weekly/runs/${encodeURIComponent(id)}`);
            return res.ok ? ((await res.json()) as WeeklyRunDetail) : null;
          }),
        );
        if (!active) return;
        const pts = details
          .map((d) => d?.themes.find((t) => t.theme_name === topKey)?.review_count ?? null)
          .filter((n): n is number => n !== null);
        if (pts.length > 1) {
          setSparkSeries(pts);
          return;
        }
      }
      const tr = detail?.trends.find((t) => t.theme_name === topKey);
      if (tr && tr.prev_count > 0) {
        setSparkSeries([tr.prev_count, tr.count]);
      } else if (detail?.themes[0]) {
        setSparkSeries([detail.themes[0].review_count]);
      }
    }

    void loadSpark();
    return () => {
      active = false;
    };
  }, [detail, runs]);

  // Resolve a verbatim quote for each of the top 3 themes
  useEffect(() => {
    if (!detail) {
      setThemeQuotes({});
      return;
    }
    let active = true;
    const pulseQuotes = detail.pulse?.quotes ?? [];
    const top3 = detail.themes.slice(0, 3);
    const nextQuotes: Record<string, string> = {};
    const missingThemes: typeof top3 = [];

    for (const th of top3) {
      const idSet = new Set(th.review_ids);
      const matched = pulseQuotes.find((q) => idSet.has(q.review_id));
      if (matched) {
        nextQuotes[th.theme_name] = matched.text;
      } else {
        missingThemes.push(th);
      }
    }

    if (missingThemes.length === 0) {
      setThemeQuotes(nextQuotes);
      return;
    }

    Promise.all(
      missingThemes.map(async (th) => {
        for (const rid of th.review_ids.slice(0, 3)) {
          const res = await apiFetch(`/api/reviews/${encodeURIComponent(rid)}`);
          if (res.ok) {
            const rev = (await res.json()) as ReviewTrace;
            if (rev.quote_eligible && rev.sanitized_text) {
              return [th.theme_name, rev.sanitized_text] as const;
            }
          }
        }
        return [th.theme_name, ""] as const;
      }),
    )
      .then((resolved) => {
        if (!active) return;
        for (const [k, v] of resolved) {
          if (v) nextQuotes[k] = v;
        }
        setThemeQuotes(nextQuotes);
      })
      .catch(() => {
        if (active) setThemeQuotes(nextQuotes);
      });

    return () => {
      active = false;
    };
  }, [detail]);

  async function handleWeekChange(week: string) {
    setSelectedWeek(week);
    setError(null);
    const matchingRun = runs.find((r) => r.week_label === week);
    if (matchingRun) {
      try {
        await loadRunDetail(matchingRun.id);
      } catch {
        setError(`Could not load the pulse for ${week}.`);
      }
    } else {
      setDetail(null);
    }
  }

  async function handleRunWeek() {
    if (!isAdmin) {
      openSignInDialog("Sign in as an admin to run the weekly pulse.");
      return;
    }
    setError(null);
    setRunningStep(0);

    const stepTimer = setInterval(() => {
      setRunningStep((prev) => (prev === null ? null : Math.min(4, prev + 1)));
    }, 600);

    try {
      const res = await apiFetch("/api/weekly/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ week_label: selectedWeek }),
      });
      if (res.status === 401 || res.status === 403) {
        clearInterval(stepTimer);
        setRunningStep(null);
        openSignInDialog("Sign in as an admin to run this week.");
        return;
      }
      if (!res.ok) {
        const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(errBody.detail || "Could not start the weekly pulse.");
      }

      const triggered = (await res.json()) as { run_id: string };
      for (let i = 0; i < 60; i++) {
        await new Promise((r) => setTimeout(r, 450));
        const pollRes = await apiFetch(`/api/weekly/runs/${encodeURIComponent(triggered.run_id)}`);
        if (pollRes.ok) {
          const pollData = (await pollRes.json()) as WeeklyRunDetail;
          if (!["PENDING", "RUNNING"].includes(pollData.run.status)) {
            clearInterval(stepTimer);
            setRunningStep(null);
            setDetail(pollData);
            const [runsRes, appRes] = await Promise.all([
              apiFetch("/api/weekly/runs"),
              apiFetch("/api/approvals"),
            ]);
            if (runsRes.ok) {
              setRuns(((await runsRes.json()) as WeeklyRunsList).runs);
            }
            if (appRes.ok) {
              const aData = (await appRes.json()) as ApprovalsListResponse;
              setApprovalsPending(aData.pending_count);
              showToast(
                aData.pending_count > 0
                  ? `Pulse ready. ${aData.pending_count} approvals are waiting.`
                  : "Pulse ready.",
              );
            } else {
              showToast("Pulse ready.");
            }
            void refreshCounts();
            return;
          }
        }
      }
      clearInterval(stepTimer);
      setRunningStep(null);
      setError("The weekly pulse is still running. Refresh in a moment.");
    } catch (err) {
      clearInterval(stepTimer);
      setRunningStep(null);
      setError(err instanceof Error ? err.message : "Could not run the weekly pulse.");
    }
  }

  const topThemes = useMemo(() => detail?.themes.slice(0, 3) ?? [], [detail]);
  const topTheme = topThemes[0];
  const trendsByTheme = useMemo(
    () => new Map((detail?.trends ?? []).map((t) => [t.theme_name, t])),
    [detail],
  );
  const topTrendInfo = formatTrendLabel(
    topTheme ? trendsByTheme.get(topTheme.theme_name) : undefined,
  );

  const headlineSentence = useMemo(() => {
    if (!topTheme) return "";
    const name = readableThemeName(topTheme.theme_name);
    if (topTrendInfo.pct === null) return `${name} drew the most complaints.`;
    if (topTrendInfo.pct >= 8) return `${name} complaints rose ${topTrendInfo.pct}%.`;
    if (topTrendInfo.pct <= -8) return `${name} complaints eased but still lead.`;
    return `${name} complaints held steady at the top.`;
  }, [topTheme, topTrendInfo.pct]);

  const explainer = detail?.explainer ?? null;
  const explainerHasGap = explainer ? hasExplainerGap(explainer.bullets) : false;

  return (
    <section>
      <div className="bar2">
        <div>
          <h1 className="pg">Weekly pulse</h1>
          <p className="sub">
            What investors complained about on the Play Store, grouped into the top issues.
          </p>
        </div>

        <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
          <label className="mut" htmlFor="wk" style={{ fontSize: 14 }}>
            Week
          </label>
          <select
            id="wk"
            className="sel"
            value={selectedWeek}
            disabled={runningStep !== null}
            onChange={(e) => void handleWeekChange(e.target.value)}
          >
            {availableWeeks.map((wk) => (
              <option key={wk} value={wk}>
                {wk}, {weekDateLabel(wk)}
              </option>
            ))}
          </select>

          {isAdmin ? (
            <button
              type="button"
              className="btn soft"
              disabled={runningStep !== null}
              onClick={() => void handleRunWeek()}
            >
              {runningStep !== null ? (
                <>
                  <span className="spin" /> Running
                </>
              ) : (
                "Run this week"
              )}
            </button>
          ) : (
            isDemoReviewer && (
              <div className="locked-control">
                <button
                  type="button"
                  className="btn soft"
                  disabled
                  title="Admin only in this demo"
                >
                  <IconLock />
                  Run this week
                </button>
                <span className="locked-note">Admin only in this demo</span>
              </div>
            )
          )}
        </div>
      </div>

      {error && (
        <p className="warn" style={{ marginTop: 18 }}>
          {error}
        </p>
      )}

      {runningStep !== null ? (
        <div className="writing rise" style={{ marginTop: 24 }}>
          <h2>Reading reviews for the week of {weekDateLabel(selectedWeek)}</h2>
          {RUN_STEPS.map((label, idx) => (
            <div
              key={label}
              className={`wstep ${
                idx < runningStep ? "done" : idx === runningStep ? "now" : ""
              }`}
            >
              {idx < runningStep ? (
                <IconOk />
              ) : idx === runningStep ? (
                <span className="spin" />
              ) : (
                <span style={{ width: 18 }} />
              )}
              <span>{label}</span>
            </div>
          ))}
        </div>
      ) : loading ? (
        <p className="mut" style={{ marginTop: 28 }}>
          <span className="spin" /> Loading weekly pulse…
        </p>
      ) : !detail || !topTheme ? (
        <div className="card" style={{ marginTop: 28, display: "grid", gap: 10 }}>
          <h2>No pulse for {selectedWeek}, {weekDateLabel(selectedWeek)} yet</h2>
          <p className="mut">
            {isAdmin
              ? "Click Run this week above to read the Play Store reviews for this week."
              : "An admin can run this week's pulse when it's ready."}
          </p>
        </div>
      ) : (
        <div style={{ display: "grid", gap: "clamp(28px, 4vw, 44px)", marginTop: 28 }}>
          <section className="head rise">
            <div>
              <h2>{headlineSentence}</h2>
              <div className="facts" style={{ marginTop: 16 }}>
                <span className="tag t-peri">
                  {detail.batch_stats?.total_reviews ?? 0} reviews
                </span>
                <span className="tag t-grey">
                  {detail.batch_stats?.clusterable_reviews ?? 0} had enough detail to group
                </span>
                <span className="tag t-sage">0 personal details kept</span>
              </div>
            </div>

            <div className="bignum">
              <b>
                {topTrendInfo.pct !== null
                  ? `${topTrendInfo.pct > 0 ? "+" : ""}${topTrendInfo.pct}%`
                  : topTheme.review_count}
              </b>
              <span className="mut">
                {readableThemeName(topTheme.theme_name)}
                {sparkSeries.length > 1 ? `, last ${sparkSeries.length} weeks` : ""}
              </span>
              {sparkSeries.length > 0 && <PulseSparkline values={sparkSeries} />}
            </div>
          </section>

          <section>
            <h2 style={{ marginBottom: 14 }}>Top 3 issues</h2>
            <div className="themes">
              {topThemes.map((th, idx) => {
                const tr = trendsByTheme.get(th.theme_name);
                const trInfo = formatTrendLabel(tr);
                const quote = themeQuotes[th.theme_name];
                const action = detail.pulse?.actions[idx];
                const name = readableThemeName(th.theme_name);

                return (
                  <article key={th.id} className="th rise">
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "baseline",
                      }}
                    >
                      <span className="n">{th.review_count}</span>
                      <b>{trInfo.text}</b>
                    </div>
                    <h3>{name}</h3>
                    {th.confusion_summary && <p>{th.confusion_summary}</p>}
                    {quote && <q>{quote}</q>}
                    <button
                      type="button"
                      className="btn sm line"
                      style={{ justifySelf: "start" }}
                      onClick={() => void openReviewsDrawer(name, th.review_ids)}
                    >
                      More reviews
                    </button>
                    {action && (
                      <div className="do">
                        <b>Suggested action</b>
                        {action}
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          </section>

          <div className="two">
            <section className="card">
              <h2 style={{ marginBottom: 6 }}>Questions asked often</h2>
              <p className="mut" style={{ fontSize: 15, marginBottom: 14 }}>
                Factual questions from the review queue. At {frequency?.threshold ?? 5} in{" "}
                {frequency?.window_days ?? 7} days they join this pulse.
              </p>

              <div className="rows">
                {frequency && frequency.counts.length > 0 ? (
                  frequency.counts.slice(0, 5).map((item) => (
                    <div
                      key={item.cluster_key}
                      className={`frow ${item.meets_threshold ? "hit" : ""}`}
                    >
                      <span>{formatTopicLabel(item.cluster_key)}</span>
                      <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
                        <span className="dots" aria-hidden="true">
                          {[0, 1, 2, 3, 4].map((dotIdx) => (
                            <i
                              key={dotIdx}
                              className={dotIdx < item.count ? "on" : undefined}
                            />
                          ))}
                        </span>
                        <b>{item.count}</b>
                      </span>
                    </div>
                  ))
                ) : (
                  <p className="mut">No repeated questions recorded yet.</p>
                )}
              </div>

              {frequency &&
                frequency.counts.length > 0 &&
                frequency.threshold_hits.length === 0 && (
                  <p className="mut" style={{ fontSize: 14, marginTop: 12 }}>
                    None reached {frequency.threshold} this week.
                  </p>
                )}
            </section>

            <section className="card">
              <h2 style={{ marginBottom: 6 }}>Explainer for support</h2>
              {explainer ? (
                <>
                  <p className="mut" style={{ fontSize: 15, marginBottom: 14 }}>
                    For {readableThemeName(explainer.origin_theme || explainer.topic).toLowerCase()},
                    from{" "}
                    {explainer.source_ids
                      .map((sid) => sourcesById[sid]?.title || sid)
                      .join(" and ")}
                    .
                    {explainer.topic.toLowerCase() !== topTheme.theme_name.toLowerCase()
                      ? ` ${readableThemeName(topTheme.theme_name)} had no two official pages to explain it, so this covers the next issue.`
                      : ""}
                  </p>
                  <ul>
                    {explainer.bullets.map((b, i) => {
                      const formatted = formatExplainerBullet(b);
                      return (
                        <li key={i} className={formatted.isGap ? "gapline" : undefined}>
                          {formatted.text}
                        </li>
                      );
                    })}
                  </ul>
                  {explainerHasGap && (
                    <p className="warn" style={{ marginTop: 14 }}>
                      Some contact details were removed for privacy. Check the wording carefully
                      before using this explainer in replies.
                    </p>
                  )}
                </>
              ) : (
                <p className="mut">
                  No explainer was staged this week because no top issue had two matching official
                  pages.
                </p>
              )}
            </section>
          </div>

          <section
            className="card"
            style={{
              display: "flex",
              gap: 16,
              alignItems: "center",
              justifyContent: "space-between",
              flexWrap: "wrap",
              background: "var(--peri)",
              borderColor: "transparent",
            }}
          >
            <div>
              <h2>
                {approvalsPending > 0
                  ? `${approvalsPending} approvals waiting`
                  : "Everything for this week is approved"}
              </h2>
              <p style={{ color: "var(--pri)", marginTop: 4 }}>
                {approvalsPending > 0
                  ? "Share the pulse to the report and Gmail, and decide whether to use the explainer."
                  : "Nice work."}
              </p>
            </div>
            {approvalsPending > 0 && (
              <Link className="btn" href="/approvals">
                Review approvals
              </Link>
            )}
          </section>
        </div>
      )}
    </section>
  );
}
