import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ttlCache } from "@/lib/cache";
import { useDashboardData } from "./use-dashboard-data";

const mocks = vi.hoisted(() => ({
  replace: vi.fn(), fetch: vi.fn(), review: vi.fn(),
  listTasks: vi.fn(), listGoals: vi.fn(), knowledgeGraph: vi.fn(),
  state: { courses: [] as { id: string; name: string }[], loading: false, error: null as string | null },
  flags: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: mocks.replace }) }));
vi.mock("@/store/course", () => ({
  useCourseStore: Object.assign(
    (selector?: (s: typeof mocks.state) => unknown) =>
      selector ? selector(mocks.state) : mocks.state,
    { getState: () => ({ fetchCourses: mocks.fetch }) },
  ),
}));
vi.mock("@/lib/i18n-context", () => {
  const t = (key: string) => key;
  return { useT: () => t, useTF: () => t };
});
vi.mock("@/lib/study-notifications", () => ({ initStudyNotifications: () => () => {} }));
vi.mock("@/lib/api", () => ({
  getHealthStatus: vi.fn().mockResolvedValue({}),
  getFeatureFlags: mocks.flags,
  getReviewSession: mocks.review,
  listNotifications: vi.fn().mockResolvedValue({ notifications: [] }),
  listProblemSets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  listAgentTasks: mocks.listTasks,
  listStudyGoals: mocks.listGoals,
  getCourseProgress: vi.fn().mockResolvedValue(null),
  getKnowledgeGraph: mocks.knowledgeGraph,
  getWeeklyReport: vi.fn().mockResolvedValue(null),
  getLearningOverview: vi.fn().mockResolvedValue(null),
  approveAgentTask: vi.fn(), rejectAgentTask: vi.fn(), logAgentDecision: vi.fn(), markTaskNotificationsRead: vi.fn(),
}));
describe("dashboard navigation and review capability", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    ttlCache.invalidateAll();
    localStorage.clear();
    mocks.state = { courses: [], loading: false, error: null };
    mocks.fetch.mockResolvedValue(undefined);
    mocks.flags.mockResolvedValue({ lector: false, loom: false });
    mocks.review.mockResolvedValue({ items: [] });
    mocks.listTasks.mockResolvedValue([]);
    mocks.listGoals.mockResolvedValue([]);
    mocks.knowledgeGraph.mockResolvedValue({ nodes: [] });
  });
  it.each([1, 2])("keeps Home reachable with %i courses", async (count) => {
    mocks.state.courses = Array.from({ length: count }, (_, i) => ({ id: String(i), name: "Course" }));
    renderHook(() => useDashboardData());
    await waitFor(() => expect(localStorage.getItem("opentutor_onboarded")).toBe("true"));
    expect(mocks.replace).not.toHaveBeenCalled();
  });
  it("stays on Home when course list is empty instead of forcing /setup", async () => {
    renderHook(() => useDashboardData());
    await waitFor(() => expect(mocks.fetch).toHaveBeenCalled());
    expect(mocks.replace).not.toHaveBeenCalled();
  });
  it.each(["error", "loading", "onboarded"])("does not redirect for %s", async (condition) => {
    if (condition === "error") mocks.state.error = "offline";
    if (condition === "loading") mocks.state.loading = true;
    if (condition === "onboarded") localStorage.setItem("opentutor_onboarded", "true");
    renderHook(() => useDashboardData());
    await waitFor(() => expect(mocks.fetch).toHaveBeenCalled());
    expect(mocks.replace).not.toHaveBeenCalled();
  });
  it("does not request disabled LECTOR sessions", async () => {
    mocks.state.courses = [{ id: "one", name: "Course" }];
    renderHook(() => useDashboardData());
    await waitFor(() => expect(mocks.flags).toHaveBeenCalled());
    expect(mocks.review).not.toHaveBeenCalled();
  });
  it("loads review summaries when LECTOR is enabled", async () => {
    mocks.state.courses = [{ id: "one", name: "Course" }];
    mocks.flags.mockResolvedValue({ lector: true, loom: false });
    renderHook(() => useDashboardData());
    await waitFor(() => expect(mocks.review).toHaveBeenCalledWith("one", 50));
  });
  it("lazy-loads cross-course knowledge graph only when showAnalytics is expanded and batches tasks/goals to O(1)", async () => {
    mocks.state.courses = [
      { id: "c1", name: "Course 1" },
      { id: "c2", name: "Course 2" },
      { id: "c3", name: "Course 3" },
    ];
    mocks.flags.mockResolvedValue({ lector: false, loom: true });
    const { rerender } = renderHook(
      ({ showAnalytics }: { showAnalytics: boolean }) => useDashboardData({ showAnalytics }),
      { initialProps: { showAnalytics: false } },
    );
    await waitFor(() => expect(mocks.listGoals).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(mocks.listTasks).toHaveBeenCalledTimes(1));
    expect(mocks.knowledgeGraph).not.toHaveBeenCalled();

    rerender({ showAnalytics: true });
    await waitFor(() => expect(mocks.knowledgeGraph).toHaveBeenCalledTimes(3));
  });
});
