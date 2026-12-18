import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { PendingSyncReviewCard } from "./pending-sync-review-card";

vi.mock("@/lib/api", () => ({
  listPendingSyncRuns: vi.fn(),
  getPendingSyncRunDetail: vi.fn(),
  applyPendingSyncRun: vi.fn(),
  dismissPendingSyncRun: vi.fn(),
}));

const stableT = (key: string) => key;
vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

function makeSummary(overrides: Record<string, unknown> = {}) {
  return {
    id: "run-1",
    course_id: "course-1",
    source_file: "C/C基础.md",
    status: "blocked",
    started_at: "2026-12-18T08:45:14Z",
    old_count: 41,
    new_count: 38,
    matched_count: 16,
    min_confidence: 0.6,
    blocker_count: 8,
    affected_problems: 18,
    affected_concepts: 12,
    affected_cards: 5,
    has_pending_payload: true,
    ...overrides,
  };
}

function makeDetail(sectionCount = 8) {
  return {
    ...makeSummary(),
    sections: Array.from({ length: sectionCount }, (_, i) => ({
      old_node_id: `node-${i + 1}`,
      title: `章节 ${i + 1}`,
      reason: i % 2 === 0 ? "unmatched-with-references" : "low-confidence-with-references",
      confidence: i % 2 === 0 ? null : 0.65,
      problems: 2,
      knowledge: 1,
      progress: 0,
      cards: 0,
      remaining_children: [],
    })),
    problems: [
      {
        id: "prob-1",
        question: "关于 struct 声明，下面哪项正确？",
        question_type: "mc",
        chapter_title: "章节 1",
        action: "unassign_reconcile" as const,
      },
    ],
    concepts: [
      {
        id: "kn-1",
        name: "结构体声明语法",
        chapter_title: "章节 1",
        source_anchor: "使用 struct 定义",
      },
    ],
  };
}

describe("PendingSyncReviewCard", () => {
  beforeEach(async () => {
    vi.resetAllMocks();
    const api = await import("@/lib/api");
    (api.listPendingSyncRuns as ReturnType<typeof vi.fn>).mockResolvedValue({
      course_id: "course-1",
      items: [],
      total: 0,
    });
    (api.getPendingSyncRunDetail as ReturnType<typeof vi.fn>).mockResolvedValue(makeDetail(8));
    (api.applyPendingSyncRun as ReturnType<typeof vi.fn>).mockResolvedValue({
      status: "approved",
      run_id: "run-1",
      applied_run_id: "run-applied-1",
      course_id: "course-1",
      source_file: "C/C基础.md",
      job_id: "job-1",
      nodes_created: 38,
      nodes_inserted: 22,
      nodes_updated: 16,
      nodes_retired: 25,
      archived_problems: 0,
    });
    (api.dismissPendingSyncRun as ReturnType<typeof vi.fn>).mockResolvedValue({
      status: "dismissed",
      run_id: "run-1",
      course_id: "course-1",
      source_file: "C/C基础.md",
    });
  });

  it("renders nothing when there are no pending sync runs", async () => {
    const { container } = render(<PendingSyncReviewCard courseId="course-1" />);
    await waitFor(() => {
      expect(container.querySelector('[data-testid="pending-sync-review-card"]')).toBeNull();
    });
  });

  it("opens drawer with collapsible groups, supports Escape close, and applies sync", async () => {
    const api = await import("@/lib/api");
    const onApplied = vi.fn();
    (api.listPendingSyncRuns as ReturnType<typeof vi.fn>)
      .mockResolvedValueOnce({ course_id: "course-1", items: [makeSummary()], total: 1 })
      .mockResolvedValueOnce({ course_id: "course-1", items: [], total: 0 });

    render(<PendingSyncReviewCard courseId="course-1" onApplied={onApplied} />);
    expect(await screen.findByTestId("pending-sync-review-card")).toBeInTheDocument();
    expect(screen.getByText("C/C基础.md")).toBeInTheDocument();

    // 打开右侧抽屉并检查 >6 条默认折叠
    fireEvent.click(screen.getByTestId("sync-review-open-drawer-btn"));
    expect(await screen.findByTestId("sync-review-drawer")).toBeInTheDocument();
    expect(await screen.findByText("章节 2")).toBeInTheDocument();
    expect(screen.queryByText("章节 7")).not.toBeInTheDocument();

    // 展开剩余条目
    fireEvent.click(screen.getByTestId("sync-review-group-sections-toggle"));
    expect(screen.getByText("章节 7")).toBeInTheDocument();
    expect(screen.getByText("结构体声明语法")).toBeInTheDocument();

    // ESC 关闭抽屉
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByTestId("sync-review-drawer")).not.toBeInTheDocument();
    });

    // 点击确认应用
    fireEvent.click(screen.getByTestId("sync-review-apply-btn"));
    await waitFor(() => {
      expect(api.applyPendingSyncRun).toHaveBeenCalledWith("course-1", "run-1");
      expect(onApplied).toHaveBeenCalledTimes(1);
    });
  });

  it("disables apply for legacy records without payload and allows dismiss", async () => {
    const api = await import("@/lib/api");
    (api.listPendingSyncRuns as ReturnType<typeof vi.fn>)
      .mockResolvedValueOnce({
        course_id: "course-1",
        items: [makeSummary({ has_pending_payload: false })],
        total: 1,
      })
      .mockResolvedValueOnce({ course_id: "course-1", items: [], total: 0 });

    render(<PendingSyncReviewCard courseId="course-1" />);
    const applyBtn = await screen.findByTestId("sync-review-apply-btn");
    expect(applyBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId("sync-review-dismiss-btn"));
    await waitFor(() => {
      expect(api.dismissPendingSyncRun).toHaveBeenCalledWith("course-1", "run-1");
    });
  });
});
