import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { CourseSubpageShell } from "./course-subpage-shell";

const mockFetchCourses = vi.fn();
const mockSetActiveCourse = vi.fn();
const mockGetHealthStatus = vi.fn();

const mockStoreState = {
  activeCourse: { id: "course-old", name: "Old Course" },
  courses: [
    { id: "course-old", name: "Old Course" },
    { id: "course-new", name: "New Course" },
  ],
  fetchCourses: mockFetchCourses,
  setActiveCourse: mockSetActiveCourse,
};

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "course-new" }),
}));

vi.mock("@/store/course", () => ({
  useCourseStore: () => mockStoreState,
}));

vi.mock("@/lib/api", () => ({
  getHealthStatus: () => mockGetHealthStatus(),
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
});
