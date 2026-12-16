import { createContext, use, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import {
  REFRESH_KEY,
  endSession,
  hasRefreshToken,
  onSessionEnded,
  refreshAccessToken,
  request,
  storeTokens,
} from "../lib/api";
import type { TokenPair, User } from "../lib/types";

type Status = "loading" | "authenticated" | "anonymous";

interface AuthValue {
  status: Status;
  user: User | null;
  /** Set when the session ended without the user asking (refresh rejected). */
  sessionExpired: boolean;
  login(email: string, password: string): Promise<void>;
  register(fullName: string, email: string, password: string): Promise<void>;
  logout(): Promise<void>;
}

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<Status>(() => (hasRefreshToken() ? "loading" : "anonymous"));
  const [user, setUser] = useState<User | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const userRef = useRef<User | null>(null);
  useEffect(() => {
    userRef.current = user;
  }, [user]);

  // Restore the session from the stored refresh token on first load.
  useEffect(() => {
    if (!hasRefreshToken()) return;
    let cancelled = false;
    (async () => {
      try {
        const token = await refreshAccessToken();
        if (!token) throw new Error("no session");
        const me = await request<User>("/auth/me");
        if (!cancelled) {
          setUser(me);
          setStatus("authenticated");
        }
      } catch {
        if (!cancelled) setStatus("anonymous");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // The session can end underneath us: a refresh is rejected, or another tab logs out.
  useEffect(() => {
    const unsubscribe = onSessionEnded(() => {
      if (userRef.current) setSessionExpired(true);
      setUser(null);
      setStatus("anonymous");
    });
    const onStorage = (e: StorageEvent) => {
      if (e.key === REFRESH_KEY && e.newValue === null) endSession();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      unsubscribe();
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const pair = await request<TokenPair>("/auth/login", { method: "POST", auth: false, body: { email, password } });
    storeTokens(pair);
    const me = await request<User>("/auth/me");
    setSessionExpired(false);
    setUser(me);
    setStatus("authenticated");
  }, []);

  const register = useCallback(
    async (fullName: string, email: string, password: string) => {
      await request<User>("/auth/register", {
        method: "POST",
        auth: false,
        body: { email, password, full_name: fullName.trim() || null },
      });
      await login(email, password);
    },
    [login],
  );

  const logout = useCallback(async () => {
    const token = localStorage.getItem(REFRESH_KEY);
    // Clear locally first so the UI responds instantly; revoking server-side is best effort.
    userRef.current = null; // an intentional logout is not an "expired" session
    setUser(null);
    setSessionExpired(false);
    setStatus("anonymous");
    endSession();
    if (token) {
      try {
        await request("/auth/logout", { method: "POST", auth: false, body: { refresh_token: token } });
      } catch {
        /* offline: the refresh token still expires on its own */
      }
    }
  }, []);

  const value = useMemo(
    () => ({ status, user, sessionExpired, login, register, logout }),
    [status, user, sessionExpired, login, register, logout],
  );
  return <AuthContext value={value}>{children}</AuthContext>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthValue {
  const ctx = use(AuthContext);
  if (!ctx) throw new Error("useAuth outside AuthProvider");
  return ctx;
}
