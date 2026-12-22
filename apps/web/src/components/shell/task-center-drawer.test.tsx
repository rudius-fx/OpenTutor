import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";
import { TaskCenterButton } from "./task-center-button";

const mockListAgentTasks = vi.fn();
const mockCancelAgentTask = vi.fn();
const mockUseAuthRole = vi.fn();

vi.mock("@/lib/api", () => ({
  listAgentTasks: (...args: unknown[]) => mockListAgentTasks(...args),
  cancelAgentTask: (...args: unknown[]) => mockCancelAgentTask(...args),
}));

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => mockUseAuthRole(),
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

describe("TaskCenterButton & TaskCenterDrawer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseAuthRole.mockReturnValue({ isGuest: false, roleReady: true });
    mockListAgentTasks.mockResolvedValue([]);
    mockCancelAgentTask.mockResolvedValue({ id: "t1", status: "cancelled" });
  });

  it("renders nothing and does not poll for guest users", () => {
    mockUseAuthRole.mockReturnValue({ isGuest: true, roleReady: true });
    const { container } = render(
      <LocaleProvider>
        <TaskCenterButton variant="icon" />
      </LocaleProvider>,
    );
    expect(container.firstChild).toBeNull();
    expect(mockListAgentTasks).not.toHaveBeenCalled();
  });

  it("shows active count badge, opens drawer, and cancels running task", async () => {
    mockListAgentTasks.mockResolvedValue([
      {
        id: "task-1",
        user_id: "u1",
        course_id: "c1",
        goal_id: null,
        task_type: "quiz_import",
        status: "running",
        title: "扫描件识图：习题册.pdf (p.1-30)",
        summary: "VLM 识图解析中（5/30 页，已识别 12 题）",
        source: "task_center",
        input_json: null,
        metadata_json: { total_chunks: 30, completed_chunks: 5, action_url: "/course/c1/bank" },
        result_json: null,
        error_message: null,
        attempts: 1,
        max_attempts: 1,
        requires_approval: false,
        task_kind: "background",
        risk_level: "low",
        approval_status: "not_required",
        approval_reason: null,
        approval_action: null,
        checkpoint_json: null,
        step_results: [],
        provenance: null,
        approved_at: null,
        started_at: new Date().toISOString(),
        cancel_requested_at: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        completed_at: null,
      },
    ]);

    render(
      <LocaleProvider>
        <TaskCenterButton variant="sidebar" />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(mockListAgentTasks).toHaveBeenCalledWith(undefined, 30);
    });

    const trigger = screen.getByRole("button");
    fireEvent.click(trigger);

    await waitFor(() => {
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });
    expect(screen.getByText("扫描件识图：习题册.pdf (p.1-30)")).toBeInTheDocument();
    expect(screen.getByText("5 / 30")).toBeInTheDocument();

    const cancelBtn = screen.getByRole("button", { name: /取消|Cancel/i });
    fireEvent.click(cancelBtn);

    await waitFor(() => {
      expect(mockCancelAgentTask).toHaveBeenCalledWith("task-1");
    });
  });

  it("stops polling immediately on 401/403", async () => {
    mockListAgentTasks.mockRejectedValueOnce({ status: 401, message: "Unauthorized" });

    render(
      <LocaleProvider>
        <TaskCenterButton variant="icon" />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(mockListAgentTasks).toHaveBeenCalledTimes(1);
    });

    // Triggering refresh after 401 should remain blocked
    fireEvent.click(screen.getByRole("button"));
    expect(mockListAgentTasks).toHaveBeenCalledTimes(1);
  });

  it("hides progress bar and allows cancel when task is pending_approval", async () => {
    mockListAgentTasks.mockResolvedValue([
      {
        id: "task-review",
        user_id: "u1",
        course_id: "c1",
        goal_id: null,
        task_type: "unified_import",
        status: "pending_approval",
        title: "统一导入分析：questions.md",
        summary: "分析完成，请审核并确认应用",
        source: "task_center",
        input_json: null,
        metadata_json: { total_chunks: 3, completed_chunks: 3, action_url: "/course/c1/bank?importJob=j1" },
        result_json: null,
        error_message: null,
        attempts: 1,
        max_attempts: 1,
        requires_approval: true,
        task_kind: "background",
        risk_level: "low",
        approval_status: "pending",
        approval_reason: null,
        approval_action: null,
        checkpoint_json: null,
        step_results: [],
        provenance: null,
        approved_at: null,
        started_at: new Date().toISOString(),
        cancel_requested_at: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        completed_at: null,
      },
    ]);

    render(
      <LocaleProvider>
        <TaskCenterButton variant="sidebar" />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(mockListAgentTasks).toHaveBeenCalled();
    });

    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => {
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });

    expect(screen.queryByText("3 / 3")).not.toBeInTheDocument();

    // 点击「查看结果」应派发同页唤醒事件 opentutor:open-import-job
    const openEvents: Array<{ courseId: string | null; problemSetId: string | null; jobId: string }> = [];
    const listener = (e: Event) => {
      openEvents.push(
        (e as CustomEvent<{ courseId: string | null; problemSetId: string | null; jobId: string }>).detail,
      );
    };
    window.addEventListener("opentutor:open-import-job", listener);
    try {
      const openResultLink = screen.getByRole("link", { name: /查看结果|Open result/i });
      fireEvent.click(openResultLink);
      expect(openEvents).toEqual([{ courseId: "c1", problemSetId: null, jobId: "j1" }]);
    } finally {
      window.removeEventListener("opentutor:open-import-job", listener);
    }

    // 重新打开抽屉测试取消按钮
    fireEvent.click(screen.getByRole("button"));
    await waitFor(() => {
      expect(screen.getByRole("dialog")).toBeInTheDocument();
    });
    const cancelBtn = screen.getByRole("button", { name: /取消|Cancel/i });
    fireEvent.click(cancelBtn);
    await waitFor(() => {
      expect(mockCancelAgentTask).toHaveBeenCalledWith("task-review");
    });
  });
});
