import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { CourseSubpageShell } from "./course-subpage-shell";

const mockFetchCourses = vi.fn();
const mockSetActiveCourse = vi.fn();
const mockGetHealthStatus = vi.fn();
const mockGetCourse = vi.fn();

const mockStoreState = {
  activeCourse: { id: "course-old", name: "Old Course" },
  courses: [
    { id: "course-old", name: "Old Course" },
    { id: "course-new", name: "New Course" },
  ],
  fetchCourses: mockFetchCourses,
  setActiveCourse: mockSetActiveCourse,
};

const mockReplace = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "course-new" }),
  useRouter: () => ({ replace: mockReplace, push: vi.fn() }),
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => ({
    role: "admin",
    isAdmin: true,
    isGuest: false,
    roleReady: true,
    userId: "u-1",
  }),
}));

vi.mock("@/store/course", () => ({
  useCourseStore: (selector?: (s: typeof mockStoreState) => unknown) =>
    selector ? selector(mockStoreState) : mockStoreState,
}));

vi.mock("@/lib/api", () => ({
  getHealthStatus: () => mockGetHealthStatus(),
  getCourse: (...args: unknown[]) => mockGetCourse(...args),
}));

vi.mock("@/components/shell/workspace-header", () => ({
  WorkspaceHeader: ({ courseName, courseId }: { courseName: string; courseId: string }) => (
    <div data-testid="mock-header">
      {courseName}|{courseId}
    </div>
  ),
}));

vi.mock("@/components/chat/chat-fab", () => ({
  ChatFab: () => <div data-testid="mock-fab" />,
}));

vi.mock("@/components/chat/chat-drawer", () => ({
  ChatDrawer: ({ aiActionsEnabled }: { aiActionsEnabled: boolean }) => (
    <div data-testid="mock-drawer">{String(aiActionsEnabled)}</div>
  ),
}));

describe("CourseSubpageShell", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetHealthStatus.mockResolvedValue({ llm_status: "ready" });
  });

  it("ignores stale activeCourse from another courseId and resolves matched course", async () => {
    render(
      <CourseSubpageShell fallbackTitle="Fallback Title" mainClassName="custom-main">
        {({ courseId, course, aiActionsEnabled }) => (
          <div data-testid="child-ctx">
            {courseId}|{course?.name}|{String(aiActionsEnabled)}
          </div>
        )}
      </CourseSubpageShell>,
    );

    expect(screen.getByTestId("mock-header").textContent).toBe("New Course|course-new");
    expect(screen.getByTestId("child-ctx").textContent).toBe("course-new|New Course|true");
    expect(mockSetActiveCourse).toHaveBeenCalledWith({ id: "course-new", name: "New Course" });

    await waitFor(() => {
      expect(mockGetHealthStatus).toHaveBeenCalledTimes(1);
    });
  });

  it("disables aiActionsEnabled when health reports mock_fallback", async () => {
    mockGetHealthStatus.mockResolvedValue({ llm_status: "mock_fallback" });

    render(
      <CourseSubpageShell fallbackTitle="Fallback Title">
        {({ aiActionsEnabled }) => <div data-testid="ai-flag">{String(aiActionsEnabled)}</div>}
      </CourseSubpageShell>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("ai-flag").textContent).toBe("false");
    });
  });

  it("renders not-found empty state when course lookup fails with 404", async () => {
    const prevCourses = mockStoreState.courses;
    mockStoreState.courses = [];
    mockGetCourse.mockRejectedValueOnce(new Error("Course not found"));

    try {
      render(
        <CourseSubpageShell fallbackTitle="Fallback Title">
          {() => <div data-testid="should-not-render" />}
        </CourseSubpageShell>,
      );

      await waitFor(() => {
        expect(screen.getByTestId("course-not-found")).toBeInTheDocument();
      });
      expect(screen.queryByTestId("should-not-render")).not.toBeInTheDocument();
    } finally {
      mockStoreState.courses = prevCourses;
    }
  });
});
