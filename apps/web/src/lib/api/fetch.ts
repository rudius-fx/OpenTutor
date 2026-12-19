/**
 * The one place that actually calls `fetch` for JSON APIs.
 *
 * `request()` in `./client` adds the 5xx/429 retry loop on top of this; these
 * are the two things every call has to get right regardless of which layer
 * asked for it:
 *
 * * headers are rebuilt **for every attempt**, so a token refreshed in between
 *   is actually used (the old code built them once outside the loop and
 *   retried with the dead token);
 * * a 401 is recovered once, and a 403 `csrf_error` is recovered once — the
 *   CSRF cookie has to be deleted first, because the middleware only issues a
 *   new one when the request carries none.
 */

import { buildAuthHeaders } from "@/lib/auth";
import { markSessionLost, redirectToLogin, refreshAccessToken } from "@/lib/auth-session";

import { API_BASE } from "./base";

export { API_BASE };

export const DEFAULT_TIMEOUT_MS = 30_000;

const CSRF_COOKIE = "csrf_token";
const CSRF_HEADER = "X-CSRF-Token";
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function getCsrfToken(): string | undefined {
  if (typeof document === "undefined") return undefined;
  const match = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]*)/);
  return match?.[1];
}

export function buildApiHeaders(
  method: string,
  headers?: HeadersInit,
  includeJsonContentType: boolean = true,
): Headers {
  const merged = new Headers();
  if (includeJsonContentType) {
    merged.set("Content-Type", "application/json");
  }
  if (MUTATING_METHODS.has(method.toUpperCase())) {
    const csrfToken = getCsrfToken();
    if (csrfToken) merged.set(CSRF_HEADER, csrfToken);
  }
  if (headers) {
    new Headers(headers).forEach((value, key) => merged.set(key, value));
  }
  return buildAuthHeaders(merged);
}

export interface ApiFetchOptions extends Omit<RequestInit, "headers"> {
  headers?: HeadersInit;
  /** Turn off for multipart bodies, which must keep the browser's boundary. */
  includeJsonContentType?: boolean;
  /** `null` disables the timeout: SSE streams and browser automation need it. */
  timeoutMs?: number | null;
  /** `false` when a 401 must reach the caller instead of triggering a refresh. */
  recoverAuth?: boolean;
}

async function send(
  url: string,
  init: RequestInit,
  timeoutMs: number | null,
): Promise<Response> {
  if (timeoutMs == null) return fetch(url, init);

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    // A caller-supplied signal wins: an aborted chat stream knows more than
    // this timeout does.
    return await fetch(url, { ...init, signal: init.signal ?? controller.signal });
  } finally {
    clearTimeout(timeoutId);
  }
}

async function isCsrfRejection(response: Response): Promise<boolean> {
  if (response.status !== 403) return false;
  if (!response.headers.get("Content-Type")?.includes("application/json")) return false;
  try {
    // Read the clone: the caller may still want the original body.
    const body = (await response.clone().json()) as { code?: string } | null;
    return body?.code === "csrf_error";
  } catch {
    return false;
  }
}

function deleteCookie(name: string): void {
  if (typeof document === "undefined") return;
  // The cookie was set with `path=/`; a deletion without it silently misses.
  document.cookie = `${name}=; Max-Age=0; path=/`;
}

async function recoverCsrfCookie(): Promise<void> {
  deleteCookie(CSRF_COOKIE);
  try {
    // Any non-exempt GET re-issues the cookie. `/auth/status` is public and is
    // mounted whether or not authentication is switched on.
    await send(
      `${API_BASE}/auth/status`,
      { method: "GET", credentials: "include", headers: new Headers() },
      DEFAULT_TIMEOUT_MS,
    );
  } catch {
    // Nothing to do: if this fails, the retry fails the same way.
  }
}

/**
 * Perform one API call and return the raw `Response`.
 *
 * Never throws for an HTTP status — the caller decides what a non-2xx means.
 * It does throw for network failures and for its own timeout.
 */
export async function apiFetch(
  path: string,
  options: ApiFetchOptions = {},
): Promise<Response> {
  const {
    headers,
    includeJsonContentType,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    recoverAuth = true,
    credentials = "include",
    ...rest
  } = options;

  const isFormData = typeof FormData !== "undefined" && rest.body instanceof FormData;
  const effectiveJsonContentType = includeJsonContentType ?? !isFormData;

  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;
  const method = String(rest.method ?? "GET").toUpperCase();

  const attempt = (): Promise<Response> =>
    send(
      url,
      { ...rest, method, credentials, headers: buildApiHeaders(method, headers, effectiveJsonContentType) },
      timeoutMs,
    );

  let response = await attempt();
  if (!recoverAuth) return response;

  // Each kind of recovery happens at most once, and a second 401 after a fresh
  // token is surfaced rather than refreshed again: the session is broken, not
  // stale, and asking for another token would only loop.
  let csrfRecovered = false;
  let authRecovered = false;

  for (;;) {
    if (!csrfRecovered && (await isCsrfRejection(response))) {
      csrfRecovered = true;
      await recoverCsrfCookie();
      response = await attempt();
      continue;
    }

    if (!authRecovered && response.status === 401) {
      authRecovered = true;
      const token = await refreshAccessToken();
      if (!token) {
        // Announce it once: the navigation it triggers is a full page load, and
        // a handful of parallel 401s must not each start their own.
        markSessionLost();
        redirectToLogin();
        return response;
      }
      response = await attempt();
      continue;
    }

    return response;
  }
}
