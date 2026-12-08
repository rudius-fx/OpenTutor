import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch, buildApiHeaders, getCsrfToken } from "./fetch";

const mockFetch = vi.fn();
vi.stubGlobal("fetch", mockFetch);

/** Stands in for the token `lib/auth` would read out of storage. */
let currentToken: string | null = "token-1";

vi.mock("@/lib/auth", () => ({
  buildAuthHeaders: (headers?: HeadersInit) => {
    const resolved = new Headers(headers);
    if (currentToken) resolved.set("Authorization", `Bearer ${currentToken}`);
    return resolved;
  },
}));

const mockRefresh = vi.fn();
const mockRedirect = vi.fn();
const mockMarkLost = vi.fn();
vi.mock("@/lib/auth-session", () => ({
  refreshAccessToken: () => mockRefresh(),
  redirectToLogin: () => mockRedirect(),
  markSessionLost: () => mockMarkLost(),
}));

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function requestHeaders(index: number): Headers {
  return new Headers(mockFetch.mock.calls[index][1].headers);
}

beforeEach(() => {
  mockFetch.mockReset();
  mockRefresh.mockReset();
  mockRedirect.mockReset();
  currentToken = "token-1";
});

describe("buildApiHeaders", () => {
  it("adds the CSRF token to mutating methods only", () => {
    document.cookie = "csrf_token=csrf-abc";

    expect(buildApiHeaders("POST").get("X-CSRF-Token")).toBe("csrf-abc");
    expect(buildApiHeaders("DELETE").get("X-CSRF-Token")).toBe("csrf-abc");
    expect(buildApiHeaders("GET").get("X-CSRF-Token")).toBeNull();

    document.cookie = "csrf_token=; Max-Age=0; path=/";
  });

  it("only sets a JSON content type when asked", () => {
    expect(buildApiHeaders("POST").get("Content-Type")).toBe("application/json");
    expect(buildApiHeaders("POST", undefined, false).get("Content-Type")).toBeNull();
  });

  it("reads the cookie the middleware set", () => {
    document.cookie = "csrf_token=csrf-xyz";

    expect(getCsrfToken()).toBe("csrf-xyz");

    document.cookie = "csrf_token=; Max-Age=0; path=/";
  });
});

describe("apiFetch", () => {
  it("sends the bearer token", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({ ok: true }));

    await apiFetch("/today");

    expect(mockFetch.mock.calls[0][0]).toBe("/api/today");
    expect(requestHeaders(0).get("Authorization")).toBe("Bearer token-1");
  });

  it("refreshes once and retries with the NEW token", async () => {
    mockFetch
      .mockResolvedValueOnce(jsonResponse({ detail: "Not authenticated" }, 401))
      .mockResolvedValueOnce(jsonResponse({ ok: true }));
    mockRefresh.mockImplementation(async () => {
      currentToken = "token-2";
      return "token-2";
    });

    const response = await apiFetch("/today");

    expect(response.status).toBe(200);
    expect(mockFetch).toHaveBeenCalledTimes(2);
    // The whole point of rebuilding headers per attempt: attempt two must not
    // go out wearing the token that just got rejected.
    expect(requestHeaders(0).get("Authorization")).toBe("Bearer token-1");
    expect(requestHeaders(1).get("Authorization")).toBe("Bearer token-2");
  });

  it("gives up and sends the browser to the login page when refresh fails", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({ detail: "Not authenticated" }, 401));
    mockRefresh.mockResolvedValue(null);

    const response = await apiFetch("/today");

    expect(response.status).toBe(401);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(mockMarkLost).toHaveBeenCalledTimes(1);
    expect(mockRedirect).toHaveBeenCalledTimes(1);
  });

  it("does not retry a second 401", async () => {
    mockFetch
      .mockResolvedValueOnce(jsonResponse({}, 401))
      .mockResolvedValueOnce(jsonResponse({}, 401));
    mockRefresh.mockResolvedValue("token-2");

    const response = await apiFetch("/today");

    expect(response.status).toBe(401);
    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(mockRefresh).toHaveBeenCalledTimes(1);
  });

  it("returns a 401 untouched when auth recovery is switched off", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({}, 401));

    const response = await apiFetch("/auth/status", { recoverAuth: false });

    expect(response.status).toBe(401);
    expect(mockRefresh).not.toHaveBeenCalled();
    expect(mockRedirect).not.toHaveBeenCalled();
  });

  it("recovers a csrf_error by dropping the cookie and fetching a fresh one", async () => {
    document.cookie = "csrf_token=stale";
    mockFetch
      .mockResolvedValueOnce(jsonResponse({ code: "csrf_error" }, 403))
      .mockResolvedValueOnce(jsonResponse({ auth_enabled: true }))
      .mockResolvedValueOnce(jsonResponse({ ok: true }));

    const response = await apiFetch("/notes", { method: "POST", body: "{}" });

    expect(response.status).toBe(200);
    expect(mockFetch).toHaveBeenCalledTimes(3);
    expect(mockFetch.mock.calls[1][0]).toBe("/api/auth/status");
    // The cookie has to be gone before the GET, because the middleware only
    // issues a new one to a request that carries none.
    expect(document.cookie).not.toContain("csrf_token=stale");

    document.cookie = "csrf_token=; Max-Age=0; path=/";
  });

  it("leaves a plain 403 alone", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({ code: "permission_denied" }, 403));

    const response = await apiFetch("/notes", { method: "POST", body: "{}" });

    expect(response.status).toBe(403);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("does not arm a timeout when one is explicitly disabled", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({}));

    await apiFetch("/chat", { method: "POST", timeoutMs: null });

    expect(mockFetch.mock.calls[0][1].signal).toBeUndefined();
  });

  it("arms a timeout by default", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({}));

    await apiFetch("/today");

    expect(mockFetch.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);
  });

  it("lets the caller's signal win over the timeout", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({}));
    const controller = new AbortController();

    await apiFetch("/chat", { method: "POST", signal: controller.signal });

    expect(mockFetch.mock.calls[0][1].signal).toBe(controller.signal);
  });

  it("passes an absolute URL through untouched", async () => {
    mockFetch.mockResolvedValueOnce(jsonResponse({}));

    await apiFetch("http://127.0.0.1:8008/api/health");

    expect(mockFetch.mock.calls[0][0]).toBe("http://127.0.0.1:8008/api/health");
  });
});
