import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChatDrawer } from "./chat/chat-drawer";
import { ActivityView } from "./sections/plan/activity-view";
import { WorkspaceHeader } from "./shell/workspace-header";
import { ExamReportView } from "@/app/course/[id]/exam/_components/exam-report";
import { ProblemTransferDialog } from "./problem-bank/problem-transfer-dialog";
import { ProblemBankCore, type ProblemBankAdapter } from "./problem-bank";
import type { ExamReport } from "@/lib/api";

const stableT = (key: string) => key;
const stableTF = (key: string, params?: Record<string, string | number>) =>
  `${key}:${JSON.stringify(params ?? {})}`;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/course/c-1/bank",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/components/shared/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <span>{content}</span>,
}));

vi.mock("@/components/chat/chat-view", () => ({
  ChatView: () => <div data-testid="mock-chat-view">chat</div>,
}));

vi.mock("@/components/shell/notification-bell", () => ({
  NotificationBell: () => <div data-testid="mock-bell" />,
}));

vi.mock("@/components/shell/task-center-button", () => ({
  TaskCenterButton: () => <div data-testid="mock-task-btn" />,
}));

vi.mock("@/components/course/mode-selector", () => ({
  ModeSelector: () => <div data-testid="mock-mode" />,
}));

const mockAuthState = {
  isGuest: false,
  roleReady: true,
  exitGuestMode: vi.fn(),
};
vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => mockAuthState,
}));

const mockFetchContentTree = vi.fn();
vi.mock("@/store/course", () => ({
  EMPTY_CONTENT_TREE: [],
  useCourseStore: (selector?: (s: Record<string, unknown>) => unknown) => {
    const state = {
      courses: [{ id: "c-1", name: "Course 1", is_owner: true }],
      activeCourse: { id: "c-1", name: "Course 1", is_owner: true },
      contentTree: [],
      contentTrees: {},
      fetchContentTree: mockFetchContentTree,
      fetchIngestionJobs: vi.fn(),
    };
    return selector ? selector(state) : state;
  },
}));

vi.mock("@/store/workspace", () => ({
  useWorkspaceStore: (selector?: (s: Record<string, unknown>) => unknown) => {
    const state = { cognitiveState: null };
    return selector ? selector(state) : state;
  },
}));

const mockListAgentTasks = vi.fn();
const mockListStudyGoals = vi.fn();
const mockListProblemSets = vi.fn();
vi.mock("@/lib/api", () => ({
  listAgentTasks: (...args: unknown[]) => mockListAgentTasks(...args),
  listStudyGoals: (...args: unknown[]) => mockListStudyGoals(...args),
  approveAgentTask: vi.fn(),
  rejectAgentTask: vi.fn(),
  markTaskNotificationsRead: vi.fn(),
  syncCourse: vi.fn(),
  overrideExamScores: vi.fn(),
  listProblemSets: (...args: unknown[]) => mockListProblemSets(...args),
  transferProblems: vi.fn(),
  ApiError: class ApiError extends Error {
    status = 500;
    details?: Record<string, unknown>;
  },
}));

describe("Wave 1.3 Frontend Bug Fix Regressions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockAuthState.isGuest = false;
    mockAuthState.roleReady = true;
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("ChatDrawer invokes onOpenChange(false) on Escape", () => {
    const onOpenChange = vi.fn();
    render(<ChatDrawer courseId="c-1" open={true} onOpenChange={onOpenChange} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("ProblemBankCore debounces search input instead of firing on every keystroke", async () => {
    vi.useFakeTimers();
    const loadProblems = vi.fn().mockResolvedValue({
      total: 0,
      items: [],
      examProtectedHiddenCount: 0,
      shieldedPapers: [],
    });
    const adapter: ProblemBankAdapter = {
      mode: "course",
      scopeKey: "course:c-1",
      courseId: "c-1",
      isGuest: false,
      canEdit: true,
      aiActionsEnabled: true,
      loadProblems,
      buildPracticeSet: vi.fn(),
    };

    render(<ProblemBankCore adapter={adapter} externalFilterPatch={{ questionType: "mc" }} />);
    await act(async () => {
      await Promise.resolve();
    });
    const initialCalls = loadProblems.mock.calls.length;

    const input = screen.getByPlaceholderText("bank.searchPlaceholder");
    fireEvent.change(input, { target: { value: "T" } });
    fireEvent.change(input, { target: { value: "TC" } });
    fireEvent.change(input, { target: { value: "TCP" } });

    // 防抖时间内绝不立即触发额外请求
    expect(loadProblems.mock.calls.length).toBe(initialCalls);

    await act(async () => {
      vi.advanceTimersByTime(300);
      await Promise.resolve();
    });
    // 250ms 后只触发 1 次请求，且携带最终关键词 TCP
    expect(loadProblems.mock.calls.length).toBe(initialCalls + 1);
    expect(loadProblems.mock.calls[loadProblems.mock.calls.length - 1][0].q).toBe("TCP");
  });

  it("ActivityView background polling refreshes silently without unmounting existing tasks", async () => {
    vi.useFakeTimers();
    mockListAgentTasks.mockResolvedValue([
      {
        id: "t-1",
        title: "Active Background Task",
        status: "running",
        task_type: "review",
        source: "agent",
      },
    ]);
    mockListStudyGoals.mockResolvedValue([]);

    render(<ActivityView courseId="c-1" />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText("Active Background Task")).toBeInTheDocument();

    // 触发 15s 轮询，期间挂起请求也不应回退到 loading 骨架卸载列表
    let resolveNext!: (v: unknown[]) => void;
    mockListAgentTasks.mockImplementationOnce(
      () => new Promise((resolve) => { resolveNext = resolve; }),
    );
    mockListStudyGoals.mockResolvedValueOnce([]);

    await act(async () => {
      vi.advanceTimersByTime(15_000);
    });

    expect(screen.getByText("Active Background Task")).toBeInTheDocument();
    expect(screen.queryByText("activity.loading")).toBeNull();

    await act(async () => {
      resolveNext([
        {
          id: "t-1",
          title: "Active Background Task",
          status: "completed",
          task_type: "review",
          source: "agent",
        },
      ]);
      await Promise.resolve();
    });
  });

  it("WorkspaceHeader hides search button for guests and opens SearchDialog for non-guest course pages", async () => {
    mockAuthState.isGuest = true;
    const { rerender } = render(<WorkspaceHeader courseName="Course 1" courseId="c-1" />);
    expect(screen.queryByLabelText("a11y.search")).toBeNull();

    mockAuthState.isGuest = false;
    rerender(<WorkspaceHeader courseName="Course 1" courseId="c-1" />);
    const btn = screen.getByLabelText("a11y.search");
    fireEvent.click(btn);

    await waitFor(() => {
      expect(screen.getByRole("dialog", { name: "a11y.searchNotes" })).toBeInTheDocument();
    });
    expect(mockFetchContentTree).toHaveBeenCalledWith("c-1");
  });

  it("ExamReportView resets displayed report when report prop changes", () => {
    const baseReport: ExamReport = {
      id: "rep-1",
      course_id: "c-1",
      kind: "exam",
      status: "completed",
      paper_title: "Paper One",
      total_points: 100,
      earned_points: 80,
      created_at: "2026-12-01T00:00:00Z",
      expires_at: null,
      completed_at: "2026-12-01T00:30:00Z",
      time_limit_minutes: 60,
      elapsed_seconds: 1800,
      timed_out: false,
      total_count: 1,
      answered_count: 1,
      correct_count: 1,
      accuracy: 100,
      by_source_priority: [],
      by_difficulty: [],
      by_question_type: [],
      by_concept: [],
      by_section: [],
      items: [],
      warnings: [],
    };
    const { rerender } = render(<ExamReportView report={baseReport} onBack={vi.fn()} />);
    expect(screen.getByText("Paper One")).toBeInTheDocument();

    rerender(
      <ExamReportView
        report={{ ...baseReport, id: "rep-2", paper_title: "Paper Two" }}
        onBack={vi.fn()}
      />,
    );
    expect(screen.getByText("Paper Two")).toBeInTheDocument();
  });

  it("ProblemTransferDialog clears stale newSetTitle on reopen", async () => {
    mockListProblemSets.mockResolvedValue({ items: [] });
    const { rerender } = render(
      <ProblemTransferDialog
        open={true}
        mode="copy"
        problemIds={["p-1"]}
        onClose={vi.fn()}
        onCompleted={vi.fn()}
      />,
    );

    const input = await screen.findByPlaceholderText("problemBank.transfer.newSetPlaceholder");
    fireEvent.change(input, { target: { value: "Old Title" } });
    expect((input as HTMLInputElement).value).toBe("Old Title");

    rerender(
      <ProblemTransferDialog
        open={false}
        mode="copy"
        problemIds={["p-1"]}
        onClose={vi.fn()}
        onCompleted={vi.fn()}
      />,
    );
    rerender(
      <ProblemTransferDialog
        open={true}
        mode="copy"
        problemIds={["p-1"]}
        onClose={vi.fn()}
        onCompleted={vi.fn()}
      />,
    );

    const reopenedInput = await screen.findByPlaceholderText(
      "problemBank.transfer.newSetPlaceholder",
    );
    expect((reopenedInput as HTMLInputElement).value).toBe("");
  });
});
