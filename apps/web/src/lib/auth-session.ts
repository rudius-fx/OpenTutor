/**
 * Client-side session storage and token refresh.
 *
 * Only the access token is written where `lib/auth.ts` looks for it. The
 * refresh token deliberately lives under a key that module never scans: it
 * walks a fixed list of keys and returns the first non-empty one, so a second
 * token stored there would shadow the access token.
 *
 * This module owns `opentutor_refresh_token` exclusively — nothing else reads
 * or writes it.
 */

import { API_BASE } from "@/lib/api/base";
import { TOKEN_COOKIE_KEYS, TOKEN_STORAGE_KEYS } from "@/lib/auth";

/** The first key `lib/auth.ts` checks, so the access token always wins. */
const ACCESS_TOKEN_KEY = "access_token";
const REFRESH_TOKEN_KEY = "opentutor_refresh_token";

export interface AuthTokens {
  access_token: string;
  /** Optional on purpose: a response without one must not wipe the stored one. */
  refresh_token?: string;
  token_type?: string;
}

function storage(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    // Storage can throw outright in some privacy modes; a page that cannot
    // persist a token should still render, it just cannot stay signed in.
    return null;
  }
}

export function saveTokens(tokens: AuthTokens): void {
  const store = storage();
  if (!store) return;
  store.setItem(ACCESS_TOKEN_KEY, tokens.access_token);
  if (tokens.refresh_token) {
    store.setItem(REFRESH_TOKEN_KEY, tokens.refresh_token);
  }
  sessionLost = false;
}

/**
 * Remove every credential the app could still send.
 *
 * Not just `access_token`: `lib/auth.ts` walks a list of legacy keys and
 * sessionStorage and cookies, so anything left behind keeps going out as a
 * bearer token. A stale one under `token` survives sign-out and makes every
 * request 401 — which is a bounce to /login that never ends.
 */
export function clearTokens(): void {
  const store = storage();
  if (store) {
    for (const key of TOKEN_STORAGE_KEYS) store.removeItem(key);
    store.removeItem(REFRESH_TOKEN_KEY);
  }
  if (typeof window !== "undefined") {
    try {
      for (const key of TOKEN_STORAGE_KEYS) window.sessionStorage.removeItem(key);
    } catch {
      // Storage can be unavailable; nothing to clear then.
    }
  }
  if (typeof document !== "undefined") {
    for (const key of TOKEN_COOKIE_KEYS) {
      document.cookie = `${key}=; Max-Age=0; path=/`;
    }
  }
}

export function getRefreshToken(): string | null {
  return storage()?.getItem(REFRESH_TOKEN_KEY) || null;
}

export function getAccessToken(): string | null {
  return storage()?.getItem(ACCESS_TOKEN_KEY) || null;
}

let inFlight: Promise<string | null> | null = null;

async function exchangeRefreshToken(): Promise<string | null> {
  const refreshToken = getRefreshToken();
  if (!refreshToken) return null;

  let response: Response;
  try {
    // A bare fetch, on purpose: routing this through `apiFetch` would make a
    // rejected refresh trigger another refresh, forever.
    response = await fetch(`${API_BASE}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
      credentials: "include",
    });
  } catch {
    // Network trouble is not proof the session is gone; keep the tokens so a
    // later attempt can still succeed.
    return null;
  }

  if (!response.ok) {
    clearTokens();
    return null;
  }

  const tokens = (await response.json().catch(() => null)) as AuthTokens | null;
  if (!tokens?.access_token) {
    clearTokens();
    return null;
  }

  saveTokens(tokens);
  return tokens.access_token;
}

/**
 * Exchange the refresh token for a new access token.
 *
 * Single-flight: a page that fires six requests with an expired token asks for
 * one refresh, not six.
 */
export function refreshAccessToken(): Promise<string | null> {
  if (!inFlight) {
    inFlight = exchangeRefreshToken().finally(() => {
      inFlight = null;
    });
  }
  return inFlight;
}

/**
 * Where to send a browser that has lost its session.
 *
 * Returns null for the login page itself — redirecting it to `/login` would
 * loop — and encodes the current location so the user lands where they were.
 */
export function loginRedirectUrl(
  pathname: string,
  search: string = "",
  hash: string = "",
): string | null {
  if (pathname === "/login") return null;
  return `/login?next=${encodeURIComponent(`${pathname}${search}${hash}`)}`;
}

/**
 * Set once a 401 could not be recovered.
 *
 * Two things read it: `redirectToLogin` (so a burst of parallel 401s issues one
 * navigation instead of one per request) and the dashboard (so "the course
 * fetch failed" is not mistaken for "there are no courses, go to setup").
 */
let sessionLost = false;
let redirectIssuedAt = 0;

const REDIRECT_COOLDOWN_MS = 5_000;

export function markSessionLost(): void {
  sessionLost = true;
}

export function hasLostSession(): boolean {
  return sessionLost;
}

/** Send the browser to the login page, remembering where it was. */
export function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  const target = loginRedirectUrl(
    window.location.pathname,
    window.location.search,
    window.location.hash,
  );
  if (!target) return;

  const now = Date.now();
  if (now - redirectIssuedAt < REDIRECT_COOLDOWN_MS) return;
  redirectIssuedAt = now;
  window.location.assign(target);
}
