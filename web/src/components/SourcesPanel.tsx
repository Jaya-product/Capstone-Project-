"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { apiFetch, useAuth } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  domainOfUrl,
  formatShortDate,
  SOURCE_CATEGORY_LABELS,
} from "@/lib/helpers";
import type { SourceCategory, SourceItem, SourcesListResponse } from "@/lib/types";
import { IconLock } from "@/components/Icons";

type CategoryFilter = "all" | SourceCategory;

const CATEGORY_TABS: Array<[CategoryFilter, string]> = [
  ["all", "All"],
  ["AMC", "HDFC"],
  ["AMFI", "AMFI"],
  ["SEBI", "SEBI"],
  ["GROWW", "Groww"],
];

export function SourcesPanel() {
  const { user, demoMode } = useAuth();
  const { showToast, openSignInDialog } = useApp();
  const isAdmin = user?.role === "admin";
  const isDemoReviewer = demoMode && Boolean(user) && !isAdmin;

  const [sources, setSources] = useState<SourceItem[]>([]);
  const [total, setTotal] = useState<number>(34);
  const [cat, setCat] = useState<CategoryFilter>("all");
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadSources = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch("/api/sources");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as SourcesListResponse;
      setSources(data.sources);
      setTotal(data.total);
    } catch {
      setError("Could not load official sources right now.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSources();
  }, [loadSources]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return sources.filter((s) => {
      if (cat !== "all" && s.category !== cat) return false;
      if (!q) return true;
      return (
        s.title.toLowerCase().includes(q) ||
        s.url.toLowerCase().includes(q) ||
        SOURCE_CATEGORY_LABELS[s.category].toLowerCase().includes(q)
      );
    });
  }, [cat, query, sources]);

  async function handleCheckAll() {
    if (!isAdmin) {
      openSignInDialog("Sign in as an admin to check official pages.");
      return;
    }
    setChecking(true);
    try {
      const res = await apiFetch("/api/admin/corpus/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (res.status === 401 || res.status === 403) {
        openSignInDialog("Sign in as an admin to check official pages.");
        return;
      }
      if (!res.ok) {
        showToast("Could not check official pages right now.");
        return;
      }
      const body = (await res.json()) as {
        checked_count: number;
        updated_count: number;
      };
      await loadSources();
      showToast(
        body.updated_count > 0
          ? `All ${body.checked_count} pages checked. ${body.updated_count} changed.`
          : `All ${body.checked_count} pages checked. Nothing changed.`,
      );
    } catch {
      showToast("Could not reach the server.");
    } finally {
      setChecking(false);
    }
  }

  return (
    <section>
      <div className="bar2" style={{ marginBottom: 22 }}>
        <div>
          <h1 className="pg">Official sources</h1>
          <p className="sub">
            Replies and explainers can only use these {total} pages. Play Store reviews are never
            used as facts.
          </p>
        </div>

        {isAdmin ? (
          <button
            type="button"
            className="btn soft"
            disabled={checking}
            onClick={() => void handleCheckAll()}
          >
            {checking ? (
              <>
                <span className="spin" /> Checking {total} pages
              </>
            ) : (
              "Check all pages now"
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
                Check all pages now
              </button>
              <span className="locked-note">Admin only in this demo</span>
            </div>
          )
        )}
      </div>

      <div
        style={{
          display: "flex",
          gap: 12,
          flexWrap: "wrap",
          justifyContent: "space-between",
          marginBottom: 12,
        }}
      >
        <div className="tabs">
          {CATEGORY_TABS.map(([key, label]) => (
            <button
              key={key}
              type="button"
              className="tab"
              aria-pressed={cat === key}
              onClick={() => setCat(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <input
          id="sq"
          className="sel"
          type="search"
          placeholder="Search pages"
          aria-label="Search pages"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ width: "min(300px, 100%)" }}
        />
      </div>

      {error && (
        <p className="warn" style={{ marginBottom: 16 }}>
          {error}
        </p>
      )}

      {loading ? (
        <p className="mut" style={{ padding: "18px 0" }}>
          <span className="spin" /> Loading official pages…
        </p>
      ) : (
        <div className="slist">
          {filtered.length === 0 ? (
            <div className="srow">
              <span className="mut">No matching official pages.</span>
            </div>
          ) : (
            filtered.map((src) => (
              <div key={src.id} className="srow" data-source-id={src.id}>
                <span>
                  <a href={src.url} target="_blank" rel="noopener noreferrer">
                    {src.title}
                  </a>
                  <br />
                  <span className="mut" style={{ fontSize: 13 }}>
                    {domainOfUrl(src.url)}
                  </span>
                </span>
                <span style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <span className="tag t-peri">{SOURCE_CATEGORY_LABELS[src.category]}</span>
                  <span className="mut" style={{ fontSize: 13, whiteSpace: "nowrap" }}>
                    Checked {formatShortDate(src.last_checked_at)}
                  </span>
                </span>
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}
