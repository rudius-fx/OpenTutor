import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";
import { QuizView } from "./quiz-view";

function renderQuiz(props: Parameters<typeof QuizView>[0]) {
  return render(
    <LocaleProvider>
      <QuizView {...props} />
    </LocaleProvider>,
  );
}

const mockListProblems = vi.fn();
const mockImportQuizProblems = vi.fn();
const mockUpdateProblemCoverage = vi.fn();
const mockGetProblemDetail = vi.fn();
const mockGenerateProblemExplanation = vi.fn();
const mockCheckCourseNoteCoverage = vi.fn();

vi.mock("@/lib/api", () => ({
  listProblems: (...args: unknown[]) => mockListProblems(...args),
  extractQuiz: vi.fn(),
  submitAnswer: vi.fn(),
  getProblemDetail: (...args: unknown[]) => mockGetProblemDetail(...args),
  updateProblem: vi.fn(),
  archiveProblem: vi.fn(),
  batchArchiveProblems: vi.fn(),
  importQuizProblems: (...args: unknown[]) => mockImportQuizProblems(...args),
  importQuizFile: vi.fn(),
  generateProblemExplanation: (...args: unknown[]) => mockGenerateProblemExplanation(...args),
  updateProblemCoverage: (...args: unknown[]) => mockUpdateProblemCoverage(...args),
  checkCourseNoteCoverage: (...args: unknown[]) => mockCheckCourseNoteCoverage(...args),
}));

vi.mock("@/store/workspace", () => ({
  useWorkspaceStore: Object.assign(
    (selector: (s: Record<string, unknown>) => unknown) =>
      selector({ sectionRefreshKey: { practice: 0 }, spaceLayout: { mode: "self_paced", blocks: [] } }),
    {
      getState: () => ({
        spaceLayout: { mode: "self_paced", blocks: [] },
        addBlock: vi.fn(),
        reorderBlocks: vi.fn(),
      }),
    },
  ),
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
  },
}));

describe("QuizView Phase 2A features", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
  });

  it("renders imported badge, uncovered alert and lets user mark out_of_scope", async () => {
    mockListProblems.mockResolvedValue([
      {
        id: "p-imp-1",
        question_type: "free_response",
        question: "请证明斯托克斯公式。",
        options: null,
        order_index: 1,
        source: "imported",
        source_category: "imported",
        source_weight: 1.5,
        has_explanation: false,
        note_coverage: {
          status: "uncovered",
          matched_node_ids: [],
          matched_node_titles: [],
          matched_keywords: [],
          missing_concepts: ["斯托克斯公式"],
        },
      },
    ]);
    mockUpdateProblemCoverage.mockResolvedValue({
      problem_id: "p-imp-1",
      note_coverage: {
        status: "out_of_scope",
        matched_node_ids: [],
        matched_node_titles: [],
        matched_keywords: [],
        missing_concepts: ["斯托克斯公式"],
      },
    });
    mockGetProblemDetail.mockResolvedValue({
      id: "p-imp-1",
      question_type: "free_response",
      question: "请证明斯托克斯公式。",
      options: null,
      order_index: 1,
      correct_answer: "利用格林公式与参数曲面。",
      explanation: null,
    });
    mockGenerateProblemExplanation.mockResolvedValue({
      problem_id: "p-imp-1",
      explanation: "缓存后的分步证明解析。",
      cached: false,
      source: "ai_cached",
    });

    renderQuiz({ courseId: "course-1", aiActionsEnabled: true });

    await waitFor(() => {
      expect(screen.getByTestId("quiz-source-badge")).toBeTruthy();
    });
    expect(screen.getByTestId("quiz-coverage-alert")).toBeTruthy();

    // 标为超纲
    fireEvent.click(screen.getByTestId("quiz-mark-out-of-scope"));
    await waitFor(() => {
      expect(mockUpdateProblemCoverage).toHaveBeenCalledWith("p-imp-1", "out_of_scope");
    });

    // 大题按需查看参考答案，再按需生成持久化解析
    fireEvent.click(screen.getByTestId("quiz-reveal-reference-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("quiz-revealed-detail")).toBeTruthy();
    });

    fireEvent.click(screen.getByTestId("quiz-generate-explanation-btn"));
    await waitFor(() => {
      expect(mockGenerateProblemExplanation).toHaveBeenCalledWith("p-imp-1", false);
      expect(screen.getByText("缓存后的分步证明解析。")).toBeTruthy();
    });
  });

  it("never traps user in empty filter state and provides reset button", async () => {
    mockListProblems
      .mockResolvedValueOnce([
        {
          id: "p-ai-1",
          question_type: "tf",
          question: "测试题",
          options: null,
          order_index: 0,
          source_category: "ai_generated",
        },
      ])
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          id: "p-ai-1",
          question_type: "tf",
          question: "测试题",
          options: null,
          order_index: 0,
          source_category: "ai_generated",
        },
      ]);

    renderQuiz({ courseId: "course-1" });
    await waitFor(() => expect(screen.getByTestId("quiz-question")).toBeTruthy());

    // 切到“原题”返回 0 题：筛选栏常驻且提供重置筛选按钮
    fireEvent.click(screen.getByTestId("quiz-filter-imported"));
    await waitFor(() => {
      expect(screen.getByTestId("quiz-filter-reset-btn")).toBeTruthy();
      expect(screen.getByTestId("quiz-filter-bar")).toBeTruthy();
    });

    // 重置筛选恢复全部题目
    fireEvent.click(screen.getByTestId("quiz-filter-reset-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("quiz-question")).toBeTruthy();
    });
  });

  it("supports two-step preview and confirm import via QuizImportDialog", async () => {
    mockListProblems
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          id: "p-imp-new",
          question_type: "tf",
          question: "可导必连续。",
          options: null,
          order_index: 1,
          source: "imported",
          source_category: "imported",
          source_weight: 1.5,
        },
      ]);
    mockImportQuizProblems
      .mockResolvedValueOnce({
        dry_run: true,
        detected_format: "text",
        parsed_count: 1,
        created_count: 0,
        skipped_duplicates: 0,
        failed_items: [],
        preview_items: [
          {
            index: 1,
            question_type: "tf",
            question: "可导必连续。",
            options: null,
            correct_answer: "True",
            has_explanation: false,
            knowledge_points: ["可导与连续"],
            difficulty_layer: 2,
          },
        ],
        problems: [],
        coverage_summary: {},
      })
      .mockResolvedValueOnce({
        dry_run: false,
        detected_format: "text",
        parsed_count: 1,
        created_count: 1,
        skipped_duplicates: 0,
        failed_items: [],
        preview_items: [],
        problems: [],
        coverage_summary: { covered: 1, uncovered: 0 },
      });

    renderQuiz({ courseId: "course-1" });
    await waitFor(() => expect(screen.getByTestId("quiz-import-btn")).toBeTruthy());

    fireEvent.click(screen.getByTestId("quiz-import-btn"));
    await waitFor(() => expect(screen.getByTestId("quiz-import-textarea")).toBeTruthy());

    fireEvent.change(screen.getByTestId("quiz-import-textarea"), {
      target: { value: "1. 可导必连续。\n答案：对" },
    });
    fireEvent.click(screen.getByTestId("quiz-import-preview-btn"));
    await waitFor(() => {
      expect(mockImportQuizProblems).toHaveBeenCalledWith(
        expect.objectContaining({ course_id: "course-1", dry_run: true }),
      );
      expect(screen.getByTestId("quiz-import-preview")).toBeTruthy();
    });

    fireEvent.click(screen.getByTestId("quiz-import-confirm-btn"));
    await waitFor(() => {
      // 预览成功后确认导入直接复用结构化 items，不再二次走 LLM
      expect(mockImportQuizProblems).toHaveBeenLastCalledWith(
        expect.objectContaining({
          course_id: "course-1",
          dry_run: false,
          use_llm_parser: false,
          items: [
            expect.objectContaining({
              question: "可导必连续。",
              question_type: "tf",
              correct_answer: "True",
            }),
          ],
        }),
      );
      expect(screen.getByTestId("quiz-question").textContent).toBe("可导必连续。");
    });
  });
});
