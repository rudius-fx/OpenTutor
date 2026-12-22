import { renderHook, waitFor, act } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getAccessToken, clearTokens } from "@/lib/auth-session";
import { getCurrentUser } from "@/lib/api/auth";
import { ttlCache } from "@/lib/cache";
import { useCourseStore } from "@/store/course";
import {
  decodeRoleFromAccessToken,
  refreshAuthRole,
  resetAuthRoleCache,
  useAuthRole,
} from "./use-auth-role";

vi.mock("@/lib/auth-session", () => ({
  getAccessToken: vi.fn(),
  clearTokens: vi.fn(),
}));

vi.mock("@/lib/api/auth", () => ({
  getCurrentUser: vi.fn(),
}));

function makeJwt(payload: Record<string, unknown>): string {
  const b64 = btoa(JSON.stringify(payload))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  return `eyJhbGciOiJIUzI1NiJ9.${b64}.sig`;
}

describe("useAuthRole (v0.42.0 3-role & silent single-user probe)", () => {
  beforeEach(() => {
    resetAuthRoleCache();
    vi.mocked(getAccessToken).mockReset();
    vi.mocked(clearTokens).mockReset();
    vi.mocked(getCurrentUser).mockReset();
    window.history.replaceState({}, "", "/");
  });

  it("decodes explicit admin/user/guest roles and fails closed to user for legacy JWT without role", () => {
    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "u1", role: "admin" }));
    expect(decodeRoleFromAccessToken()).toBe("admin");

    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "u2", role: "user" }));
    expect(decodeRoleFromAccessToken()).toBe("user");

    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "u3", role: "guest" }));
    expect(decodeRoleFromAccessToken()).toBe("guest");

    // 旧版 JWT 无 role claim -> 首帧 Fail-Closed 为 user
    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "u4" }));
    expect(decodeRoleFromAccessToken()).toBe("user");
  });

  it("upgrades legacy JWT from fail-closed user to admin after /auth/me resolves", async () => {
    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "admin-1" }));
    vi.mocked(getCurrentUser).mockResolvedValue({
      id: "admin-1",
      email: "admin@example.com",
      name: "Admin",
      is_active: true,
      role: "admin",
    });

    const { result } = renderHook(() => useAuthRole());
    await waitFor(() => expect(result.current.isAdmin).toBe(true));
    expect(result.current.role).toBe("admin");
    expect(result.current.userId).toBe("admin-1");
  });

  it("probes /auth/me with recoverAuth=false & silent=true when no token exists (local single-user mode)", async () => {
    vi.mocked(getAccessToken).mockReturnValue(null);
    vi.mocked(getCurrentUser).mockResolvedValue({
      id: "local-1",
      email: null,
      name: "Local User",
      is_active: true,
      role: "admin",
    });

    const { result } = renderHook(() => useAuthRole());
    await waitFor(() => expect(result.current.roleReady).toBe(true));

    expect(getCurrentUser).toHaveBeenCalledWith({ recoverAuth: false, silent: true });
    expect(result.current.isAdmin).toBe(true);
    expect(result.current.isGuest).toBe(false);
  });

  it("clears ttlCache and course store on exitGuestMode", async () => {
    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "guest-1", role: "guest" }));
    vi.mocked(getCurrentUser).mockResolvedValue({
      id: "guest-1",
      email: "guest@opentutor.local",
      name: "Guest",
      is_active: true,
      role: "guest",
    });
    const invalidateSpy = vi.spyOn(ttlCache, "invalidateAll");
    const resetCoursesSpy = vi.spyOn(useCourseStore.getState(), "resetCourses");

    const { result } = renderHook(() => useAuthRole());
    await waitFor(() => expect(result.current.isGuest).toBe(true));

    act(() => {
      result.current.exitGuestMode();
    });

    expect(clearTokens).toHaveBeenCalled();
    expect(invalidateSpy).toHaveBeenCalled();
    expect(resetCoursesSpy).toHaveBeenCalled();
  });

  it("keeps aiAvailable undefined when user is null and broadcasts updates on refreshAuthRole", async () => {
    vi.mocked(getAccessToken).mockReturnValue(makeJwt({ sub: "user-1", role: "user" }));
    vi.mocked(getCurrentUser).mockResolvedValueOnce({
      id: "user-1",
      email: "u@example.com",
      name: "Learner",
      is_active: true,
      role: "user",
      allow_shared_ai: false,
      has_personal_llm: false,
      ai_available: false,
    });

    const { result } = renderHook(() => useAuthRole());
    expect(result.current.aiAvailable).toBeUndefined();

    await waitFor(() => expect(result.current.aiAvailable).toBe(false));

    vi.mocked(getCurrentUser).mockResolvedValueOnce({
      id: "user-1",
      email: "u@example.com",
      name: "Learner",
      is_active: true,
      role: "user",
      allow_shared_ai: false,
      has_personal_llm: true,
      ai_available: true,
    });

    await act(async () => {
      await refreshAuthRole();
    });

    await waitFor(() => expect(result.current.aiAvailable).toBe(true));
    expect(result.current.hasPersonalLlm).toBe(true);
  });
});
