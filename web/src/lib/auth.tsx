"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { AuthUser } from "@/lib/types";

interface AuthContextValue {
  user: AuthUser | null;
  demoMode: boolean;
  loading: boolean;
  ensureSession: () => Promise<AuthUser | null>;
  login: (username: string, password: string) => Promise<AuthUser>;
  loginAsAdmin: (password: string) => Promise<AuthUser>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<AuthUser | null>;
}

export const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";
const TOKEN_STORAGE_KEY = "groww_ops_access_token";

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return (
      window.localStorage.getItem(TOKEN_STORAGE_KEY) ||
      window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
    );
  } catch {
    return null;
  }
}

function setStoredToken(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getStoredToken();
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;
  return fetch(url, {
    ...init,
    headers,
    credentials: "include",
  });
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [demoMode, setDemoMode] = useState(false);
  const [loading, setLoading] = useState(true);
  const initPromiseRef = useRef<Promise<AuthUser | null> | null>(null);

  const demoLogin = useCallback(async (): Promise<AuthUser | null> => {
    try {
      const res = await apiFetch("/api/auth/demo", { method: "POST" });
      if (!res.ok) return null;
      const body = (await res.json().catch(() => ({}))) as {
        access_token?: string;
        user?: AuthUser;
      };
      if (!body.access_token || !body.user) return null;
      setStoredToken(body.access_token);
      setUser(body.user);
      setDemoMode(true);
      return body.user;
    } catch {
      return null;
    }
  }, []);

  const fetchMe = useCallback(async (): Promise<{ user: AuthUser | null; status: number }> => {
    const res = await apiFetch("/api/auth/me");
    if (res.ok) {
      const data = (await res.json()) as AuthUser;
      setUser(data);
      setDemoMode(Boolean(data.demo_mode));
      return { user: data, status: res.status };
    }
    return { user: null, status: res.status };
  }, []);

  const refreshUser = useCallback(async (): Promise<AuthUser | null> => {
    const promise = (async (): Promise<AuthUser | null> => {
      try {
        const hasToken = Boolean(getStoredToken());
        if (hasToken) {
          const me = await fetchMe();
          if (me.user) return me.user;
          if (me.status === 401) {
            setStoredToken(null);
            const demoUser = await demoLogin();
            if (!demoUser) setUser(null);
            return demoUser;
          }
          setUser(null);
          return null;
        }

        // No stored token: try demo login directly (1 round-trip instead of /me 401 -> /demo).
        const demoUser = await demoLogin();
        if (demoUser) return demoUser;

        // If demo mode is disabled, still check /api/auth/me in case an HttpOnly cookie exists.
        const me = await fetchMe();
        if (me.user) return me.user;
        setUser(null);
        return null;
      } catch {
        setUser(null);
        return null;
      } finally {
        setLoading(false);
        initPromiseRef.current = null;
      }
    })();

    initPromiseRef.current = promise;
    return promise;
  }, [demoLogin, fetchMe]);

  const ensureSession = useCallback(async (): Promise<AuthUser | null> => {
    if (user) return user;
    if (initPromiseRef.current) return initPromiseRef.current;
    return refreshUser();
  }, [refreshUser, user]);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  const login = useCallback(async (username: string, password: string): Promise<AuthUser> => {
    const res = await apiFetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const body = (await res.json().catch(() => ({}))) as {
      access_token?: string;
      user?: AuthUser;
      detail?: string;
    };
    if (!res.ok || !body.access_token || !body.user) {
      throw new Error(body.detail || "Incorrect username or password.");
    }
    setStoredToken(body.access_token);
    setUser(body.user);
    setDemoMode(Boolean(body.user.demo_mode));
    return body.user;
  }, []);

  const loginAsAdmin = useCallback(async (password: string): Promise<AuthUser> => {
    const res = await apiFetch("/api/auth/admin-login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    const body = (await res.json().catch(() => ({}))) as {
      access_token?: string;
      user?: AuthUser;
      detail?: string;
    };
    if (!res.ok || !body.access_token || !body.user) {
      throw new Error(body.detail || "Incorrect admin password.");
    }
    setStoredToken(body.access_token);
    setUser(body.user);
    setDemoMode(Boolean(body.user.demo_mode));
    return body.user;
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } finally {
      setStoredToken(null);
      if (demoMode) {
        const demoUser = await demoLogin();
        if (!demoUser) setUser(null);
      } else {
        setUser(null);
      }
    }
  }, [demoLogin, demoMode]);

  return (
    <AuthContext.Provider
      value={{
        user,
        demoMode,
        loading,
        ensureSession,
        login,
        loginAsAdmin,
        logout,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
