import { describe, expect, it, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { resetAuthRoleCache, useAuthRole } from "./use-auth-role";
import { getAccessToken } from "@/lib/auth-session";
import { getCurrentUser } from "@/lib/api/auth";

vi.mock("@/lib/auth-session", () => ({
  getAccessToken: vi.fn(),
  clearTokens: vi.fn(),
}));

vi.mock("@/lib/api/auth", () => ({
  getCurrentUser: vi.fn(),
}));

function makeFakeJwt(payload: Record<string, unknown>): string {
  const header = btoa(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const body = btoa(JSON.stringify(payload));
  return `${header}.${body}.sig`;
}

describe("useAuthRole", () => {
  beforeEach(() => {
    resetAuthRoleCache();
    vi.mocked(getAccessToken).mockReset();
    vi.mocked(getCurrentUser).mockReset();
  });

  it("resolves guest role in effect after hydration and reuses module cache cleanly", async () => {
    const guestToken = makeFakeJwt({ sub: "guest-1", role: "guest" });
    vi.mocked(getAccessToken).mockReturnValue(guestToken);
    vi.mocked(getCurrentUser).mockResolvedValue({
      id: "guest-1",
      email: "guest@local",
      name: "Guest",
      is_active: true,
      role: "guest",
    });

    const { result, unmount } = renderHook(() => useAuthRole());

    await waitFor(() => {
      expect(result.current.roleReady).toBe(true);
      expect(result.current.isGuest).toBe(true);
      expect(result.current.role).toBe("guest");
    });

    unmount();

    // 模拟客户端路由切换重新挂载：命中模块缓存时依然应立即同步为 guest 且 roleReady=true
    const second = renderHook(() => useAuthRole());
    await waitFor(() => {
      expect(second.result.current.roleReady).toBe(true);
      expect(second.result.current.isGuest).toBe(true);
    });
    expect(getCurrentUser).toHaveBeenCalledTimes(1);
  });

  it("marks roleReady=true and owner when no token is present", async () => {
    vi.mocked(getAccessToken).mockReturnValue(null);
    const { result } = renderHook(() => useAuthRole());

    await waitFor(() => {
      expect(result.current.roleReady).toBe(true);
      expect(result.current.isGuest).toBe(false);
    });
    expect(getCurrentUser).not.toHaveBeenCalled();
  });
});
