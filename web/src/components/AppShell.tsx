"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { apiFetch, useAuth } from "@/lib/auth";
import { useApp } from "@/lib/app-context";
import {
  formatShortDate,
  formatTimeHHMM,
  formatTraceSentence,
  minutesWaiting,
} from "@/lib/helpers";
import { BrandMark, IconClose, IconLock, IconSearch } from "@/components/Icons";

const MODS = [
  { href: "/queue", label: "Review queue", key: "queue" },
  { href: "/pulse", label: "Weekly pulse", key: "pulse" },
  { href: "/approvals", label: "Approvals", key: "approvals" },
  { href: "/explainers", label: "Explainers", key: "explainers" },
  { href: "/sources", label: "Sources", key: "sources" },
] as const;

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, demoMode, loading: authLoading, login, loginAsAdmin, logout } = useAuth();
  const {
    queueCount,
    approvalsCount,
    refreshCounts,
    asking,
    askQuestion,
    toast,
    hideToast,
    showToast,
    drawer,
    closeDrawer,
    dialog,
    openSignInDialog,
    closeDialog,
    pendingQuestionAfterSignIn,
    clearPendingQuestion,
  } = useApp();

  const isHome = pathname === "/";
  const isAsk = pathname === "/ask";
  const isAdmin = user?.role === "admin";
  const isDemoReviewer = demoMode && Boolean(user) && !isAdmin;
  const displayName = isDemoReviewer ? "Demo Reviewer" : user?.username ?? "";
  const isDemoAdminDialog = demoMode && isDemoReviewer;

  const [menuOpen, setMenuOpen] = useState(false);
  const [miniTerm, setMiniTerm] = useState("");
  const [themePref, setThemePref] = useState<"system" | "light" | "dark">("system");

  // Sign-in form state inside modal dialog
  const [signInUser, setSignInUser] = useState("");
  const [signInPass, setSignInPass] = useState("");
  const [signInBusy, setSignInBusy] = useState(false);
  const [signInErr, setSignInErr] = useState<string | null>(null);
  const [recoverBusy, setRecoverBusy] = useState(false);

  const drawerRef = useRef<HTMLDialogElement>(null);
  const dlgRef = useRef<HTMLDialogElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const avatarBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (isAsk && asking.questionText) {
      setMiniTerm(asking.questionText);
    } else if (!isAsk) {
      setMiniTerm("");
    }
  }, [isAsk, asking.questionText]);

  useEffect(() => {
    setMenuOpen(false);
  }, [pathname]);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("groww_ops_theme");
      if (saved === "light" || saved === "dark") {
        setThemePref(saved);
        document.documentElement.dataset.theme = saved;
      }
    } catch {
      // ignore
    }
  }, []);

  function cycleTheme() {
    const next = themePref === "system" ? "light" : themePref === "light" ? "dark" : "system";
    setThemePref(next);
    try {
      if (next === "system") {
        delete document.documentElement.dataset.theme;
        window.localStorage.removeItem("groww_ops_theme");
      } else {
        document.documentElement.dataset.theme = next;
        window.localStorage.setItem("groww_ops_theme", next);
      }
    } catch {
      // ignore
    }
  }

  // Close menu on outside click
  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      const target = e.target as Node;
      if (
        menuRef.current &&
        !menuRef.current.contains(target) &&
        avatarBtnRef.current &&
        !avatarBtnRef.current.contains(target)
      ) {
        setMenuOpen(false);
      }
    }
    document.addEventListener("click", onDocClick);
    return () => document.removeEventListener("click", onDocClick);
  }, []);

  // Global `/` shortcut to focus search bar
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      if (e.key === "/" && target && !target.matches("input, textarea, select")) {
        const input =
          (document.getElementById("q") as HTMLInputElement | null) ||
          (document.getElementById("mini") as HTMLInputElement | null);
        if (input) {
          e.preventDefault();
          input.focus();
        }
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  // Sync drawer <dialog>
  useEffect(() => {
    const el = drawerRef.current;
    if (!el) return;
    if (drawer && !el.open) {
      el.showModal();
    } else if (!drawer && el.open) {
      el.close();
    }
  }, [drawer]);

  // Sync center <dialog>
  useEffect(() => {
    const el = dlgRef.current;
    if (!el) return;
    if (dialog && !el.open) {
      setSignInErr(null);
      setSignInPass("");
      el.showModal();
    } else if (!dialog && el.open) {
      el.close();
    }
  }, [dialog]);

  async function handleSignInSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (isDemoAdminDialog) {
      if (!signInPass) return;
    } else if (!signInUser.trim() || !signInPass) {
      return;
    }
    setSignInBusy(true);
    setSignInErr(null);
    try {
      const loggedIn = isDemoAdminDialog
        ? await loginAsAdmin(signInPass)
        : await login(signInUser.trim(), signInPass);
      setSignInPass("");
      setSignInUser("");
      closeDialog();
      showToast(`Signed in as ${loggedIn.username}, ${loggedIn.role}.`);
      if (pendingQuestionAfterSignIn) {
        const q = pendingQuestionAfterSignIn;
        clearPendingQuestion();
        void askQuestion(q);
      }
    } catch (err) {
      setSignInErr(err instanceof Error ? err.message : "Could not sign in.");
    } finally {
      setSignInBusy(false);
    }
  }

  async function handleMarkStuckFailed() {
    setRecoverBusy(true);
    try {
      const res = await apiFetch("/api/admin/queue/recover-timeouts?timeout_seconds=300", {
        method: "POST",
      });
      if (!res.ok) {
        showToast("Could not mark stuck questions as failed.");
        return;
      }
      closeDialog();
      await refreshCounts();
      window.dispatchEvent(new CustomEvent("groww-ops:queue-updated"));
      showToast("Marked as failed.");
    } catch {
      showToast("Could not reach the server.");
    } finally {
      setRecoverBusy(false);
    }
  }

  const countsByKey: Record<string, number> = {
    queue: queueCount,
    approvals: approvalsCount,
  };

  return (
    <>
      <header className={`top ${isHome ? "onhome" : ""}`}>
        <div className="topin">
          {isHome ? (
            <span style={{ flex: 1 }} />
          ) : (
            <>
              <Link className="logo" href="/">
                <BrandMark />
                Groww Ops
              </Link>
              <form
                className="mini"
                onSubmit={(e) => {
                  e.preventDefault();
                  void askQuestion(miniTerm);
                }}
              >
                <IconSearch />
                <input
                  id="mini"
                  placeholder="Ask an investor question"
                  aria-label="Ask an investor question"
                  autoComplete="off"
                  value={miniTerm}
                  onChange={(e) => setMiniTerm(e.target.value)}
                  onFocus={(e) => {
                    if (isAsk) e.currentTarget.select();
                  }}
                />
              </form>
              <nav className="links" aria-label="Modules">
                {MODS.map((m) => {
                  const active = pathname === m.href;
                  const count = countsByKey[m.key] ?? 0;
                  return (
                    <Link
                      key={m.href}
                      className="lk"
                      href={m.href}
                      aria-current={active ? "page" : undefined}
                    >
                      {m.label}
                      {count > 0 && <b>{count}</b>}
                    </Link>
                  );
                })}
              </nav>
            </>
          )}

          <button
            ref={avatarBtnRef}
            type="button"
            className="me"
            aria-haspopup={authLoading && !user ? undefined : "true"}
            aria-expanded={authLoading && !user ? undefined : menuOpen}
            aria-busy={authLoading && !user ? "true" : undefined}
            disabled={authLoading && !user}
            onClick={() => {
              if (authLoading && !user) return;
              if (!user) {
                openSignInDialog();
              } else {
                setMenuOpen((o) => !o);
              }
            }}
          >
            {authLoading && !user ? (
              <>
                <span className="spin" aria-hidden="true" />
                <span className="mut">Loading…</span>
              </>
            ) : user ? (
              <>
                <span className="av">{displayName[0].toUpperCase()}</span>
                {isDemoReviewer ? (
                  <span>Demo Reviewer</span>
                ) : (
                  <>
                    <span>{displayName}</span>{" "}
                    <span className="mut" style={{ fontWeight: 500 }}>
                      {user.role}
                    </span>
                  </>
                )}
              </>
            ) : (
              <>
                <span className="av">?</span>
                <span>Sign in</span>
              </>
            )}
          </button>
        </div>
      </header>

      {menuOpen && user && (
        <div className="menu" ref={menuRef} role="menu">
          <p>{isDemoReviewer ? "Demo Reviewer" : `Signed in as ${user.username}, ${user.role}`}</p>
          {isAdmin ? (
            <button
              type="button"
              onClick={() => {
                setMenuOpen(false);
                void router.prefetch("/");
                // Open activity drawer via custom event or context
                window.dispatchEvent(new CustomEvent("groww-ops:open-activity"));
              }}
            >
              Activity log
            </button>
          ) : (
            isDemoReviewer && (
              <button
                type="button"
                className="menu-locked"
                disabled
                title="Admin only in this demo"
              >
                <span className="menu-locked-row">
                  <IconLock />
                  Activity log
                </span>
                <span className="menu-locked-note">Admin only in this demo</span>
              </button>
            )
          )}
          {isDemoReviewer ? (
            <button
              type="button"
              onClick={() => {
                setMenuOpen(false);
                openSignInDialog("Enter the admin password to unlock admin controls.");
              }}
            >
              Sign in as admin
            </button>
          ) : (
            !demoMode && (
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  openSignInDialog("Enter the account credentials you want to switch to.");
                }}
              >
                Switch account
              </button>
            )
          )}
          <button type="button" onClick={cycleTheme}>
            Theme: {themePref === "system" ? "Auto" : themePref === "light" ? "Light" : "Dark"}
          </button>
          {!isDemoReviewer && (
            <button
              type="button"
              onClick={() => {
                setMenuOpen(false);
                void logout().then(() =>
                  showToast(demoMode ? "Returned to Demo Reviewer." : "Signed out."),
                );
              }}
            >
              Sign out
            </button>
          )}
          {demoMode && (
            <p className="menu-demo-note">
              Demo mode. Nothing is sent to real Google Docs or Gmail.
            </p>
          )}
        </div>
      )}

      <ActivityTriggerBridge />

      <main>{children}</main>

      {demoMode && (
        <footer className="demo-footer">
          Demo mode. Nothing is sent to real Google Docs or Gmail.
        </footer>
      )}

      {/* Right Drawer */}
      <dialog
        ref={drawerRef}
        id="drawer"
        aria-label="Details"
        onCancel={(e) => {
          e.preventDefault();
          closeDrawer();
        }}
        onClick={(e) => {
          if (e.target === drawerRef.current) closeDrawer();
        }}
      >
        {drawer && (
          <div className="dr">
            <div className="drh">
              <h2>{drawer.kind === "reviews" ? drawer.themeTitle : "Activity log"}</h2>
              <button
                type="button"
                className="x"
                aria-label="Close"
                onClick={closeDrawer}
              >
                <IconClose />
              </button>
            </div>

            {drawer.kind === "reviews" && (
              <>
                <p className="mut">
                  Play Store reviews from this week. Personal details are removed, and the wording is
                  kept exactly as written.
                </p>
                {drawer.loading ? (
                  <p className="mut">
                    <span className="spin" /> Loading reviews…
                  </p>
                ) : drawer.reviews.length === 0 ? (
                  <p className="mut">No reviews found for this issue.</p>
                ) : (
                  drawer.reviews.map((rev) => (
                    <div
                      key={rev.review_id}
                      style={{
                        padding: "14px 16px",
                        borderRadius: 16,
                        background: "var(--bg)",
                        fontSize: 16,
                        display: "grid",
                        gap: 6,
                      }}
                    >
                      <p>&ldquo;{rev.sanitized_text}&rdquo;</p>
                      <span className="mut" style={{ fontSize: 13 }}>
                        {rev.rating} stars · {formatShortDate(rev.review_date)}
                      </span>
                    </div>
                  ))
                )}
              </>
            )}

            {drawer.kind === "activity" && (
              <>
                <p className="mut">
                  Who did what, and when. Question and review text is never kept here.
                </p>
                {drawer.loading ? (
                  <p className="mut">
                    <span className="spin" /> Loading activity…
                  </p>
                ) : drawer.error ? (
                  <p className="warn">{drawer.error}</p>
                ) : drawer.events.length === 0 ? (
                  <p className="mut">No recent activity yet.</p>
                ) : (
                  drawer.events.map((ev) => (
                    <div
                      key={ev.trace_id}
                      style={{
                        display: "grid",
                        gridTemplateColumns: "76px 1fr",
                        gap: 12,
                        padding: "12px 0",
                        borderBottom: "1px solid var(--line)",
                      }}
                    >
                      <span className="mut">
                        {formatTimeHHMM(ev.occurred_at) || formatShortDate(ev.occurred_at)}
                      </span>
                      <span>{formatTraceSentence(ev)}</span>
                    </div>
                  ))
                )}
              </>
            )}
          </div>
        )}
      </dialog>

      {/* Center Dialog */}
      <dialog
        ref={dlgRef}
        id="dlg"
        onCancel={(e) => {
          e.preventDefault();
          closeDialog();
        }}
        onClick={(e) => {
          if (e.target === dlgRef.current) closeDialog();
        }}
      >
        {dialog && dialog.kind === "stuck" && (
          <div className="dlg">
            <h2>This reply is taking too long</h2>
            <p className="mut">
              &ldquo;{dialog.item.sanitized_text}&rdquo; has been waiting for{" "}
              {minutesWaiting(dialog.item.created_at)} minutes.
            </p>
            {isAdmin ? (
              <>
                <p className="mut">
                  Mark it as failed so it stops waiting. Ask the investor to send it again.
                </p>
                <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={recoverBusy}
                    onClick={() => void handleMarkStuckFailed()}
                  >
                    {recoverBusy ? "Marking…" : "Mark as failed"}
                  </button>
                  <button type="button" className="btn line" onClick={closeDialog}>
                    Keep waiting
                  </button>
                </div>
              </>
            ) : (
              <>
                <p className="mut">An admin can mark it as failed.</p>
                <button type="button" className="btn line" onClick={closeDialog}>
                  OK
                </button>
              </>
            )}
          </div>
        )}

        {dialog && dialog.kind === "signin" && (
          <form className="dlg" onSubmit={(e) => void handleSignInSubmit(e)}>
            <div className="drh">
              <h2>
                {isDemoAdminDialog ? "Sign in as admin" : user ? "Switch account" : "Sign in"}
              </h2>
              <button
                type="button"
                className="x"
                aria-label="Close"
                onClick={closeDialog}
              >
                <IconClose />
              </button>
            </div>
            {dialog.reason && <p className="mut">{dialog.reason}</p>}
            {!isDemoAdminDialog && (
              <label style={{ display: "grid", gap: 6, fontSize: 14, fontWeight: 600 }}>
                Username
                <input
                  type="text"
                  autoComplete="username"
                  placeholder="reviewer or admin"
                  value={signInUser}
                  onChange={(e) => setSignInUser(e.target.value)}
                  required
                />
              </label>
            )}
            <label style={{ display: "grid", gap: 6, fontSize: 14, fontWeight: 600 }}>
              Password
              <input
                type="password"
                autoComplete="current-password"
                placeholder={isDemoAdminDialog ? "Admin password" : "Password"}
                value={signInPass}
                onChange={(e) => setSignInPass(e.target.value)}
                required
              />
            </label>
            {signInErr && <p className="warn">{signInErr}</p>}
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 4 }}>
              <button
                type="submit"
                className="btn"
                disabled={
                  signInBusy ||
                  (!isDemoAdminDialog && !signInUser.trim()) ||
                  !signInPass
                }
              >
                {signInBusy ? "Signing in…" : isDemoAdminDialog ? "Sign in as admin" : "Sign in"}
              </button>
              <button type="button" className="btn line" onClick={closeDialog}>
                Cancel
              </button>
            </div>
          </form>
        )}
      </dialog>

      {/* Bottom Toast */}
      <div className="toast" role="status" hidden={!toast}>
        {toast && (
          <>
            <span>{toast.message}</span>
            {toast.onUndo && (
              <button
                type="button"
                onClick={() => {
                  const fn = toast.onUndo;
                  hideToast();
                  if (fn) void fn();
                }}
              >
                Undo
              </button>
            )}
          </>
        )}
      </div>
    </>
  );
}

function ActivityTriggerBridge() {
  const { openActivityDrawer } = useApp();
  useEffect(() => {
    const handler = () => {
      void openActivityDrawer();
    };
    window.addEventListener("groww-ops:open-activity", handler);
    return () => window.removeEventListener("groww-ops:open-activity", handler);
  }, [openActivityDrawer]);
  return null;
}
