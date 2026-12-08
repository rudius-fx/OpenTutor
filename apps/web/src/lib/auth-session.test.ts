import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearTokens,
  getAccessToken,
  getRefreshToken,
  loginRedirectUrl,
  refreshAccessToken,
  saveTokens,
} from "./auth-session";

const mockFetch = vi.fn();
vi.stubGlobal("fetch", mockFetch);

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  mockFetch.mockReset();
  window.localStorage.clear();
});

describe("saveTokens", () => {
  it("writes the access token where lib/auth looks first", () => {
    saveTokens({ access_token: "access-1", refresh_token: "refresh-1" });

    expect(getAccessToken()).toBe("access-1");
    expect(getRefreshToken()).toBe("refresh-1");
  });

  it("keeps the refresh token out of the keys lib/auth scans", () => {
    saveTokens({ access_token: "access-1", refresh_token: "refresh-1" });

    // lib/auth returns the first non-empty key from its own list; a refresh
    // token written into any of them would be sent as the bearer token.
    for (const key of [
      "accessToken",
      "auth.access_token",
      "authToken",
      "token",
      "opentutor.access_token",
      "opentutor.auth",
      "opentutor.session",
    ]) {
      expect(window.localStorage.getItem(key)).toBeNull();
    }
    expect(window.localStorage.getItem("opentutor_refresh_token")).toBe("refresh-1");
  });

  it("does not touch the stored refresh token when the server omits one", () => {
    saveTokens({ access_token: "access-1", refresh_token: "refresh-1" });
    saveTokens({ access_token: "access-2" });

    expect(getAccessToken()).toBe("access-2");
    expect(getRefreshToken()).toBe("refresh-1");
  });
});

describe("clearTokens", () => {
  it("removes both tokens", () => {
    saveTokens({ access_token: "access-1", refresh_token: "refresh-1" });

    clearTokens();

    expect(getAccessToken()).toBeNull();
    expect(getRefreshToken()).toBeNull();
  });

  it("removes every legacy key lib/auth would still send", () => {
    // A stale token under any of these keeps going out after sign-out, which
    // makes every request 401 and bounces the browser to /login for ever.
    for (const key of [
      "accessToken",
      "auth.access_token",
      "authToken",
      "token",
      "opentutor.access_token",
      "opentutor.auth",
      "opentutor.session",
    ]) {
      window.localStorage.setItem(key, "stale");
    }
    window.sessionStorage.setItem("token", "stale");
    document.cookie = "token=stale";
    saveTokens({ access_token: "access-1", refresh_token: "refresh-1" });

    clearTokens();

    for (const key of [
      "accessToken",
      "auth.access_token",
      "authToken",
      "token",
      "opentutor.access_token",
      "opentutor.auth",
      "opentutor.session",
    ]) {
      expect(window.localStorage.getItem(key)).toBeNull();
    }
    expect(window.sessionStorage.getItem("token")).toBeNull();
    expect(document.cookie).not.toContain("token=stale");
  });
});

describe("refreshAccessToken", () => {
  it("does nothing without a refresh token", async () => {
    await expect(refreshAccessToken()).resolves.toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("exchanges the refresh token and stores the new pair", async () => {
    saveTokens({ access_token: "old", refresh_token: "refresh-1" });
    mockFetch.mockResolvedValueOnce(
      jsonResponse({ access_token: "new-access", refresh_token: "refresh-2" }),
    );

    await expect(refreshAccessToken()).resolves.toBe("new-access");

    expect(getAccessToken()).toBe("new-access");
    expect(getRefreshToken()).toBe("refresh-2");
    expect(mockFetch.mock.calls[0][0]).toBe("/api/auth/refresh");
  });

  it("drops the session when the refresh is rejected", async () => {
    saveTokens({ access_token: "old", refresh_token: "refresh-1" });
    mockFetch.mockResolvedValueOnce(jsonResponse({ detail: "nope" }, 401));

    await expect(refreshAccessToken()).resolves.toBeNull();

    expect(getAccessToken()).toBeNull();
    expect(getRefreshToken()).toBeNull();
  });

  it("keeps the session when the network is the only problem", async () => {
    saveTokens({ access_token: "old", refresh_token: "refresh-1" });
    mockFetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));

    await expect(refreshAccessToken()).resolves.toBeNull();

    // A dead connection is not proof that the token is invalid.
    expect(getRefreshToken()).toBe("refresh-1");
  });

  it("refreshes once for concurrent callers", async () => {
    saveTokens({ access_token: "old", refresh_token: "refresh-1" });
    mockFetch.mockResolvedValueOnce(
      jsonResponse({ access_token: "new-access", refresh_token: "refresh-2" }),
    );

    const results = await Promise.all([
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
    ]);

    expect(results).toEqual(["new-access", "new-access", "new-access"]);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

describe("loginRedirectUrl", () => {
  it("remembers where the user was", () => {
    expect(loginRedirectUrl("/course/abc/practice", "?tab=quiz")).toBe(
      `/login?next=${encodeURIComponent("/course/abc/practice?tab=quiz")}`,
    );
  });

  it("never sends the login page to itself", () => {
    expect(loginRedirectUrl("/login", "?next=%2Fcourse")).toBeNull();
  });
});
