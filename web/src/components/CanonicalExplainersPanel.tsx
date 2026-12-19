"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { apiFetch } from "@/lib/auth";
import {
  formatExplainerBullet,
  readableThemeName,
  weekDateLabel,
} from "@/lib/helpers";
import type {
  CanonicalExplainer,
  ExplainerStatus,
  ExplainersListResponse,
  SourceItem,
  SourcesListResponse,
} from "@/lib/types";

type FilterKey = "all" | "ACTIVE" | "STAGED";

const STATUS_BADGE: Record<ExplainerStatus, [string, string]> = {
  ACTIVE: ["In use", "t-sage"],
  STAGED: ["Waiting for approval", "t-butter"],
  STALE: ["Needs refresh", "t-peach"],
  SUPERSEDED: ["Replaced", "t-grey"],
};

export function CanonicalExplainersPanel() {
  const [explainers, setExplainers] = useState<CanonicalExplainer[]>([]);
  const [sourcesById, setSourcesById] = useState<Record<string, SourceItem>>({});
  const [filter, setFilter] = useState<FilterKey>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [expRes, srcRes] = await Promise.all([
        apiFetch("/api/explainers"),
        apiFetch("/api/sources"),
      ]);
      if (!expRes.ok) throw new Error(`HTTP ${expRes.status}`);
      const expBody = (await expRes.json()) as ExplainersListResponse;
      setExplainers(expBody.explainers);
      if (srcRes.ok) {
        const srcBody = (await srcRes.json()) as SourcesListResponse;
        const map: Record<string, SourceItem> = {};
        srcBody.sources.forEach((s) => {
          map[s.id] = s;
        });
        setSourcesById(map);
      }
    } catch {
      setError("Could not load explainers right now.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const filtered = useMemo(
    () =>
      explainers.filter((e) => (filter === "all" ? true : e.status === filter)),
    [explainers, filter],
  );

  return (
    <section>
      <div style={{ marginBottom: 22 }}>
        <h1 className="pg">Explainers</h1>
        <p className="sub">
          Short answers made from the weekly pulse. Once in use, replies on the same topic are
          written from them first.
        </p>
      </div>

      <div className="tabs" style={{ marginBottom: 18 }}>
        {(
          [
            ["all", "All"],
            ["ACTIVE", "In use"],
            ["STAGED", "Waiting for approval"],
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

      {loading ? (
        <p className="mut">
          <span className="spin" /> Loading explainers…
        </p>
      ) : filtered.length === 0 ? (
        <div className="card mut">Nothing here.</div>
      ) : (
        <div className="grid3">
          {filtered.map((exp) => {
            const badge = STATUS_BADGE[exp.status] ?? ["In review", "t-butter"];
            const themeLabel = readableThemeName(exp.origin_theme || exp.topic);
            return (
              <article
                key={exp.id}
                className="card rise"
                data-explainer-id={exp.id}
                style={{ display: "grid", gap: 12, alignContent: "start" }}
              >
                <div className="meta">
                  <span className={`tag ${badge[1]}`}>{badge[0]}</span>
                  <span>
                    From week of {weekDateLabel(exp.week_label)}, {themeLabel.toLowerCase()}
                  </span>
                </div>

                <h3 style={{ fontSize: 19 }}>{themeLabel}</h3>

                <ul>
                  {exp.bullets.map((b, idx) => {
                    const formatted = formatExplainerBullet(b);
                    return (
                      <li key={idx} className={formatted.isGap ? "gapline" : undefined}>
                        {formatted.text}
                      </li>
                    );
                  })}
                </ul>

                <p className="mut" style={{ fontSize: 14 }}>
                  Sources:{" "}
                  {exp.source_urls.map((url, idx) => {
                    const sid = exp.source_ids[idx];
                    const title = (sid && sourcesById[sid]?.title) || sid || "Official page";
                    return (
                      <React.Fragment key={url}>
                        {idx > 0 && " and "}
                        <a href={url} target="_blank" rel="noopener noreferrer">
                          {title}
                        </a>
                      </React.Fragment>
                    );
                  })}
                </p>

                <p>
                  <b style={{ fontSize: 24 }}>{exp.reuse_count}</b>{" "}
                  <span className="mut">
                    {exp.reuse_count === 1 ? "reply used it" : "replies used it"}
                  </span>
                </p>

                {exp.status === "STAGED" && (
                  <Link
                    className="btn soft sm"
                    href="/approvals"
                    style={{ justifySelf: "start" }}
                  >
                    Decide in Approvals
                  </Link>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
