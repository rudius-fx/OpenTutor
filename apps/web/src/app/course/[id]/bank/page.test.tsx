import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import {
  batchArchiveProblems,
  batchUpdateQuestionBankProblems,
  getQuestionBankSummary,
  listCourseConcepts,
  listQuestionBank,
  listSourceLabels,
  reconcileCourseChapters,
  type QuestionBankItem,
} from "@/lib/api";
import QuestionBankPage from "./page";

let mockShellState = {
  courseId: "course-1",
  isGuest: false,
  canEditCourse: true,
  aiActionsEnabled: true,
};

let lastQuizImportProps: { contentNodeId?: string; open: boolean } | null = null;

const stableRouter = { replace: vi.fn(), push: vi.fn() };
const stableSearchParams = new URLSearchParams();
const stableT = (key: string) => key;
const stableTF = (key: string) => key;

vi.mock("next/navigation", () => ({
  useRouter: () => stableRouter,
  usePathname: () => "/course/course-1/bank",
  useSearchParams: () => stableSearchParams,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/components/shell/course-subpage-shell", () => ({
  CourseSubpageShell: ({
    children,
  }: {
    children: (ctx: {
      courseId: string;
      isGuest: boolean;
      canEditCourse: boolean;
      aiActionsEnabled: boolean;
    }) => ReactNode;
  }) => <>{children(mockShellState)}</>,
}));

vi.mock("@/store/course", () => {
  const fetchContentTree = vi.fn().mockResolvedValue(undefined);
  const tree = [
    { id: "ch-1", title: "Chapter 1", children: [] },
    { id: "ch-2", title: "Chapter 2", children: [] },
  ];
  const state = {
    contentTrees: { "course-1": tree },
    fetchContentTree,
  };
  return {
    EMPTY_CONTENT_TREE: [],
    useCourseStore: (selector: (s: typeof state) => unknown) => selector(state),
  };
});

vi.mock("@/lib/api", () => ({
  alignQuestionBankConcepts: vi.fn(),
  batchArchiveProblems: vi.fn(),
  batchCompleteCourseSolutions: vi.fn(),
  batchUpdateQuestionBankProblems: vi.fn(),
  createSourceLabel: vi.fn(),
  getQuestionBankSummary: vi.fn(),
  listCourseConcepts: vi.fn(),
  listCourseProblemSets: vi.fn().mockResolvedValue([]),
  listQuestionBank: vi.fn(),
  listSourceLabels: vi.fn(),
  reconcileCourseChapters: vi.fn(),
  setCourseProblemsVisibility: vi.fn(),
}));

vi.mock("@/components/shared/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <span>{content}</span>,
}));

vi.mock("./_components/bank-detail-drawer", () => ({
  BankDetailDrawer: () => null,
}));

vi.mock("./_components/bank-practice-runner", () => ({
  BankPracticeRunner: () => null,
}));

vi.mock("./_components/bank-practice-setup-dialog", () => ({
  BankPracticeSetupDialog: () => null,
}));

vi.mock("./_components/concept-pull-dialog", () => ({
  ConceptPullDialog: () => null,
}));

vi.mock("./_components/mounted-sets-drawer", () => ({
  MountedSetsDrawer: () => null,
}));

vi.mock("./_components/section-mapping-modal", () => ({
  SectionMappingModal: () => null,
}));

vi.mock("@/components/sections/practice/quiz-import-dialog", () => ({
  QuizImportDialog: (props: { open: boolean; contentNodeId?: string }) => {
    lastQuizImportProps = props;
    return null;
  },
}));

vi.mock("@/components/import-center/unified-import-dialog", () => ({
  UnifiedImportDialog: () => null,
}));

const mockListQuestionBank = vi.mocked(listQuestionBank);
const mockGetSummary = vi.mocked(getQuestionBankSummary);
const mockListConcepts = vi.mocked(listCourseConcepts);
const mockListSourceLabels = vi.mocked(listSourceLabels);
const mockBatchUpdate = vi.mocked(batchUpdateQuestionBankProblems);
const mockReconcileChapters = vi.mocked(reconcileCourseChapters);
const mockBatchArchive = vi.mocked(batchArchiveProblems);

function makeItem(id: string, overrides: Partial<QuestionBankItem> = {}): QuestionBankItem {
  return {
    id,
    course_id: "course-1",
    content_node_id: null,
    chapter_title: null,
    question_type: "mc",
    question: `Question ${id}`,
    options: { A: "A", B: "B" },
    difficulty_layer: 2,
    knowledge_points: [],
    source: "imported",
    source_category: "imported",
    source_priority: "exercise",
    source_label: "2026真题",
    source_weight: 1.5,
    bank_status: "in_bank",
    is_daily_eligible: true,
    has_answer: true,
    has_explanation: true,
    is_unclassified: false,
    review_suspended: false,
    note_coverage: null,
    total_attempts: 0,
    correct_attempts: 0,
    accuracy: null,
    created_at: null,
    ...overrides,
  };
}

describe("QuestionBankPage v0.41.0 batch management", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockShellState = { courseId: "course-1", isGuest: false, canEditCourse: true, aiActionsEnabled: true };
    lastQuizImportProps = null;
    mockGetSummary.mockResolvedValue({
      course_id: "course-1",
      total_in_bank: 2,
      unclassified_count: 0,
      missing_solution_count: 0,
      staging_ai_count: 0,
      by_type: { mc: 2 },
      by_difficulty: { "2": 2 },
      by_priority: { exercise: 2 },
      difficulty_structure: { "1": 5, "2": 3, "3": 2 },
    });
    mockListConcepts.mockResolvedValue({
      course_id: "course-1",
      concepts: [],
      metrics: {
        total_concepts: 0,
        concepts_without_problem: 0,
        problems_without_concept: 0,
        total_active_problems: 2,
        unextracted_content_nodes: 0,
      },
    });
    mockListSourceLabels.mockResolvedValue({
      course_id: "course-1",
      labels: [{ label: "2026真题", count: 2 }],
    });
    mockListQuestionBank.mockResolvedValue({
      course_id: "course-1",
      total: 2,
      limit: 100,
      offset: 0,
      items: [makeItem("p1"), makeItem("p2", { source_label: null })],
    });
  });

  it("renders source_label badges, top reconcile button, and normalizes unassigned filter for QuizImportDialog", async () => {
    mockReconcileChapters.mockResolvedValue({
      problems_assigned: 2,
      problems_still_unassigned: 0,
      problems_unchanged: 0,
      flashcards_assigned: 0,
      flashcards_still_unassigned: 0,
      flashcards_unchanged: 0,
      knowledge_node_count: 2,
    });

    render(<QuestionBankPage />);

    await waitFor(() => {
      expect(screen.getByTestId("bank-item-source-label")).toHaveTextContent("2026真题");
    });

    // 顶栏「智能匹配章节」调用全课 unassigned_only
    fireEvent.click(screen.getByTestId("bank-reconcile-chapters-btn"));
    await waitFor(() => {
      expect(mockReconcileChapters).toHaveBeenCalledWith("course-1", {
        mode: "unassigned_only",
        useLlm: true,
      });
    });

    // 切换章节筛选到「未归属章节」：接口发送 unassignedChapterOnly=true，且不把 "__unassigned__" 传给 QuizImportDialog
    fireEvent.change(screen.getByTestId("bank-chapter-filter"), {
      target: { value: "__unassigned__" },
    });
    await waitFor(() => {
      expect(mockListQuestionBank).toHaveBeenLastCalledWith(
        "course-1",
        expect.objectContaining({
          contentNodeId: undefined,
          unassignedChapterOnly: true,
        }),
      );
    });
    expect(lastQuizImportProps?.contentNodeId).toBeUndefined();
  });

  it("supports batch chapter, priority, source label, archive, and distinct combobox aria-controls IDs", async () => {
    mockBatchUpdate.mockResolvedValue({
      updated_count: 2,
      updated_ids: ["p1", "p2"],
      skipped_count: 0,
    });
    mockBatchArchive.mockResolvedValue({
      archived_count: 2,
      problem_ids: ["p1", "p2"],
    });

    render(<QuestionBankPage />);
    await waitFor(() => expect(screen.getByText("Question p1")).toBeInTheDocument());

    // 勾选全部当前页题目
    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    expect(screen.getByTestId("bank-batch-action-bar")).toBeInTheDocument();

    // 验证筛选栏与批量栏两个 SourceLabelCombobox 的 aria-controls ID 互不冲突
    const filterCombo = screen.getByTestId("bank-filter-label-combobox");
    const batchCombo = screen.getByTestId("bank-batch-label-combobox");
    expect(filterCombo.getAttribute("aria-controls")).not.toBe(
      batchCombo.getAttribute("aria-controls"),
    );

    // 批量移至指定章节
    fireEvent.change(screen.getByTestId("bank-batch-chapter-select"), {
      target: { value: "ch-2" },
    });
    fireEvent.click(screen.getByTestId("bank-batch-chapter-apply-btn"));
    await waitFor(() => {
      expect(mockBatchUpdate).toHaveBeenCalledWith("course-1", {
        problem_ids: ["p1", "p2"],
        content_node_id: "ch-2",
      });
    });

    // 重新全选，测试批量改优先级
    await waitFor(() => expect(screen.queryByTestId("bank-batch-action-bar")).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    fireEvent.change(screen.getByTestId("bank-batch-priority-select"), {
      target: { value: "past_exam" },
    });
    fireEvent.click(screen.getByTestId("bank-batch-priority-apply-btn"));
    await waitFor(() => {
      expect(mockBatchUpdate).toHaveBeenLastCalledWith("course-1", {
        problem_ids: ["p1", "p2"],
        source_priority: "past_exam",
      });
    });

    // 重新全选，测试批量清空标签
    await waitFor(() => expect(screen.queryByTestId("bank-batch-action-bar")).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    fireEvent.click(screen.getByTestId("bank-batch-label-clear-btn"));
    await waitFor(() => {
      expect(mockBatchUpdate).toHaveBeenLastCalledWith("course-1", {
        problem_ids: ["p1", "p2"],
        source_label: null,
      });
    });

    // 重新全选，测试批量归档
    await waitFor(() => expect(screen.queryByTestId("bank-batch-action-bar")).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    fireEvent.click(screen.getByTestId("bank-batch-archive-btn"));
    await waitFor(() => {
      expect(mockBatchArchive).toHaveBeenCalledWith(["p1", "p2"]);
    });
  });

  it("chunks targeted chapter reconcile by 60, preserves selection on first-batch failure, and refreshes on partial failure", async () => {
    const firstPage = Array.from({ length: 100 }, (_, idx) => makeItem(`p-${idx + 1}`));
    const secondPage = Array.from({ length: 150 }, (_, idx) => makeItem(`p-${idx + 101}`));

    mockListQuestionBank
      .mockResolvedValueOnce({ course_id: "course-1", total: 250, limit: 100, offset: 0, items: firstPage })
      .mockResolvedValueOnce({ course_id: "course-1", total: 250, limit: 200, offset: 100, items: secondPage })
      .mockResolvedValue({ course_id: "course-1", total: 250, limit: 100, offset: 0, items: firstPage });

    render(<QuestionBankPage />);
    await waitFor(() => expect(screen.getByTestId("bank-select-all-filtered-btn")).toBeInTheDocument());

    // 全选当前筛选全部 250 题
    fireEvent.click(screen.getByTestId("bank-select-all-filtered-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("bank-selected-count")).toBeInTheDocument();
    });

    // 首批失败：保留 250 题选区，不触发 refreshAll
    const listCallsBeforeFail = mockListQuestionBank.mock.calls.length;
    mockBatchUpdate.mockRejectedValueOnce(new Error("Network down"));
    fireEvent.change(screen.getByTestId("bank-batch-priority-select"), {
      target: { value: "mock" },
    });
    fireEvent.click(screen.getByTestId("bank-batch-priority-apply-btn"));
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Network down");
    });
    expect(screen.getByTestId("bank-batch-action-bar")).toBeInTheDocument();
    expect(mockListQuestionBank.mock.calls.length).toBe(listCallsBeforeFail);

    // 部分失败（第 1 批 200 题成功、第 2 批 50 题失败）：应触发 refreshAll 刷新已生效数据
    mockBatchUpdate
      .mockResolvedValueOnce({
        updated_count: 200,
        updated_ids: Array.from({ length: 200 }, (_, i) => `p-${i + 1}`),
        skipped_count: 0,
      })
      .mockRejectedValueOnce(new Error("Batch 2 timeout"));
    fireEvent.click(screen.getByTestId("bank-batch-priority-apply-btn"));
    await waitFor(() => {
      expect(mockListQuestionBank.mock.calls.length).toBeGreaterThan(listCallsBeforeFail);
    });
    expect(mockBatchUpdate).toHaveBeenCalledTimes(3); // 1 失败 + 2（200 + 50）
    expect(mockBatchUpdate.mock.calls[1][1].problem_ids).toHaveLength(200);
    expect(mockBatchUpdate.mock.calls[2][1].problem_ids).toHaveLength(50);

    // 重新全选 250 题，验证定向章节匹配按 60 题/批分片 → 60 + 60 + 60 + 60 + 10（5 次调用）
    await waitFor(() => expect(screen.getByTestId("bank-select-all-filtered-btn")).toBeInTheDocument());
    mockListQuestionBank
      .mockResolvedValueOnce({ course_id: "course-1", total: 250, limit: 200, offset: 100, items: secondPage })
      .mockResolvedValue({ course_id: "course-1", total: 250, limit: 100, offset: 0, items: firstPage });
    fireEvent.click(screen.getByTestId("bank-select-all-filtered-btn"));
    await waitFor(() => expect(screen.getByTestId("bank-batch-ai-chapter-btn")).toBeInTheDocument());
    mockReconcileChapters.mockResolvedValue({
      problems_assigned: 10,
      problems_still_unassigned: 0,
      problems_unchanged: 50,
      flashcards_assigned: 0,
      flashcards_still_unassigned: 0,
      flashcards_unchanged: 0,
      knowledge_node_count: 2,
    });
    fireEvent.click(screen.getByTestId("bank-batch-ai-chapter-btn"));
    await waitFor(() => {
      expect(mockReconcileChapters).toHaveBeenCalledTimes(5);
    });
    expect(mockReconcileChapters.mock.calls[0][1]?.problemIds).toHaveLength(60);
    expect(mockReconcileChapters.mock.calls[4][1]?.problemIds).toHaveLength(10);
    expect(mockReconcileChapters.mock.calls[0][1]?.overrideManual).toBe(true);
  });

  it("keeps item checkboxes in guest mode while hiding top write buttons and batch action bar", async () => {
    mockShellState = { courseId: "course-1", isGuest: true, canEditCourse: false, aiActionsEnabled: false };

    render(<QuestionBankPage />);
    await waitFor(() => expect(screen.getByText("Question p1")).toBeInTheDocument());

    expect(screen.queryByTestId("bank-reconcile-chapters-btn")).not.toBeInTheDocument();
    // 访客仍可勾选题目用于本地练习
    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    expect(screen.getByTestId("bank-selected-count")).toBeInTheDocument();
    expect(screen.queryByTestId("bank-batch-action-bar")).not.toBeInTheDocument();
  });

  it("hides course edit buttons when read-only while allowing selected practice", async () => {
    mockShellState = { courseId: "course-1", isGuest: false, canEditCourse: false, aiActionsEnabled: true };

    render(<QuestionBankPage />);
    await waitFor(() => expect(screen.getByText("Question p1")).toBeInTheDocument());

    expect(screen.queryByTestId("bank-unified-import-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bank-reconcile-chapters-btn")).not.toBeInTheDocument();
    expect(screen.getByText("guest.readOnlyHint")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("bank-select-all-checkbox"));
    expect(screen.getByTestId("bank-selected-count")).toBeInTheDocument();
    expect(screen.queryByTestId("bank-batch-action-bar")).not.toBeInTheDocument();
    expect(screen.getByTestId("bank-practice-mode-btn")).toBeInTheDocument();
  });
});
