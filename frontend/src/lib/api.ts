/**
 * API client: JSON requests, typed errors, and the access/refresh token dance.
 *
 * Token storage tradeoff: the access token (30 min) lives only in memory; the
 * refresh token (7 days) lives in localStorage so a reload or a new tab stays
 * signed in. localStorage is readable by any script on the page, so an XSS
 * bug could steal it; an httpOnly cookie would not be, but needs cookie auth
 * plus CSRF protection on the backend. We accept localStorage because React
 * escapes all rendered data, the page loads no third-party scripts, and the
 * backend rotates refresh tokens and revokes the whole family when a used
 * one is replayed, which limits what a stolen copy is worth.
 *
 * Refresh tokens are single-use, and presenting a used one revokes every
 * token from that login (reuse detection). So two refreshes must never race
 * with the same token, or the user is logged out:
 *  - within a tab, concurrent callers share one in-flight refresh;
 *  - across tabs, refreshes take a Web Lock and read the token from storage
 *    only once inside it, so a tab that waited uses the token the previous
 *    holder just stored, never the one it rotated away. (Web Locks exist
 *    only on secure origins; over the ALB's plain HTTP we fall back to the
 *    per-tab guard, so two tabs refreshing in the same instant could still
 *    trip reuse detection and need to log in again.)
 */

import type { TokenPair } from "./types";

export const REFRESH_KEY = "hooseat.refresh";
const REFRESH_LOCK = "hooseat-refresh";
// Refresh this long before the access token expires, so a request never
// leaves with a token that dies in flight.
const EXPIRY_MARGIN_MS = 30_000;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** Seconds from Retry-After on a 429, else null. */
  readonly retryAfter: number | null;

  constructor(status: number, code: string, message: string, retryAfter: number | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
  }
}

// --- Server clock --------------------------------------------------------------
// Hold countdowns compare against server-issued expiry times, so a laptop
// whose clock is two minutes off would show a wrong countdown. Every response's
// Date header (1 s resolution) gives a cheap estimate of the offset.

let clockOffsetMs = 0;

export function serverNow(): number {
  return Date.now() + clockOffsetMs;
}

function trackClock(res: Response): void {
  const header = res.headers.get("date");
  if (!header) return;
  const parsed = Date.parse(header);
  if (Number.isNaN(parsed)) return;
  // +500: the header truncates to the second, so the true time is on average
  // half a second later. Ignore jitter below 1.5 s to keep countdowns steady.
  const offset = parsed + 500 - Date.now();
  if (Math.abs(offset - clockOffsetMs) > 1500) clockOffsetMs = offset;
}

// --- Session -------------------------------------------------------------------

let accessToken: string | null = null;
let accessExpiresAt = 0;
let inflightRefresh: Promise<string | null> | null = null;
const sessionListeners = new Set<() => void>();

function jwtExpiry(token: string): number {
  try {
    const payload = token.split(".")[1] ?? "";
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp = (JSON.parse(json) as { exp?: number }).exp;
    return typeof exp === "number" ? exp * 1000 : 0;
  } catch {
    return 0;
  }
}

export function storeTokens(pair: TokenPair): void {
  accessToken = pair.access_token;
  accessExpiresAt = jwtExpiry(pair.access_token);
  localStorage.setItem(REFRESH_KEY, pair.refresh_token);
}

export function hasRefreshToken(): boolean {
  return localStorage.getItem(REFRESH_KEY) !== null;
}

/** Forget tokens locally and tell listeners the session ended. */
export function endSession(): void {
  accessToken = null;
  accessExpiresAt = 0;
  localStorage.removeItem(REFRESH_KEY);
  sessionListeners.forEach((fn) => fn());
}

/** Called when the session ends on its own (refresh rejected, other tab logged out). */
export function onSessionEnded(fn: () => void): () => void {
  sessionListeners.add(fn);
  return () => sessionListeners.delete(fn);
}

async function refreshOnce(): Promise<string | null> {
  const run = async (): Promise<string | null> => {
    const token = localStorage.getItem(REFRESH_KEY);
    if (!token) return null;
    const res = await send("/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: token }),
    });
    if (res.ok) {
      storeTokens((await res.json()) as TokenPair);
      return accessToken;
    }
    if (res.status === 401) {
      // Only end the session if nobody replaced the token meanwhile.
      if (localStorage.getItem(REFRESH_KEY) === token) endSession();
      return null;
    }
    // 5xx / 429: the token may still be fine; keep the session, report the error.
    throw await toApiError(res);
  };
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  return locks ? locks.request(REFRESH_LOCK, run) : run();
}

/** Get a fresh access token, sharing one refresh among concurrent callers. */
export function refreshAccessToken(): Promise<string | null> {
  inflightRefresh ??= refreshOnce().finally(() => {
    inflightRefresh = null;
  });
  return inflightRefresh;
}

/** A usable access token, refreshing first if it's missing or about to expire. */
export async function getAccessToken(): Promise<string | null> {
  if (accessToken && accessExpiresAt - serverNow() > EXPIRY_MARGIN_MS) return accessToken;
  return refreshAccessToken();
}

// --- Requests ------------------------------------------------------------------

async function send(path: string, init: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, "network", "Can't reach HooSeat. Check your connection and try again.");
  }
  trackClock(res);
  return res;
}

interface ErrorBody {
  detail?: string | { msg?: string; loc?: (string | number)[] }[];
  code?: string;
}

async function toApiError(res: Response): Promise<ApiError> {
  let body: ErrorBody = {};
  try {
    body = (await res.json()) as ErrorBody;
  } catch {
    /* non-JSON error page (e.g. an ALB 502) */
  }
  const retryHeader = res.headers.get("retry-after");
  const retryAfter = retryHeader ? Math.max(1, Number.parseInt(retryHeader, 10) || 1) : null;
  let message: string;
  let code = body.code ?? `http_${res.status}`;
  if (typeof body.detail === "string") {
    message = body.detail;
  } else if (Array.isArray(body.detail)) {
    // FastAPI request validation: [{loc, msg, type}, ...]
    code = body.code ?? "validation_error";
    const first = body.detail[0];
    const field = first?.loc?.filter((p) => p !== "body").join(".");
    message = first?.msg ? (field ? `${field}: ${first.msg}` : first.msg) : "Invalid request.";
  } else {
    message = res.status >= 500 ? "HooSeat is having trouble right now. Try again shortly." : `Request failed (${res.status}).`;
  }
  return new ApiError(res.status, code, message, retryAfter);
}

export interface RequestOptions {
  method?: "GET" | "POST" | "DELETE" | "PATCH";
  body?: unknown;
  headers?: Record<string, string>;
  /** Send the access token (default true). */
  auth?: boolean;
  signal?: AbortSignal;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, headers = {}, auth = true, signal } = opts;
  const build = (token: string | null): RequestInit => ({
    method,
    signal,
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  let token: string | null = null;
  if (auth) {
    token = await getAccessToken();
    if (!token) throw new ApiError(401, "not_authenticated", "Your session ended. Please log in again.");
  }
  let res = await send(path, build(token));
  if (auth && res.status === 401) {
    // Token revoked or expired between our check and the server's: refresh once.
    token = await refreshAccessToken();
    if (!token) throw new ApiError(401, "not_authenticated", "Your session ended. Please log in again.");
    res = await send(path, build(token));
  }
  if (!res.ok) throw await toApiError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** Test hook: reset module state between tests. */
export function __resetApiForTests(): void {
  accessToken = null;
  accessExpiresAt = 0;
  inflightRefresh = null;
  clockOffsetMs = 0;
  sessionListeners.clear();
}
