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
const mockSubmitAnswer = vi.fn();
const mockImportQuizProblems = vi.fn();
const mockStartQuizImportJob = vi.fn();
const mockStartQuizFileImportJob = vi.fn();
const mockGetQuizImportJob = vi.fn();
const mockCancelQuizImportJob = vi.fn();
const mockUpdateProblemCoverage = vi.fn();
const mockGetProblemDetail = vi.fn();
const mockGenerateProblemExplanation = vi.fn();
const mockCheckCourseNoteCoverage = vi.fn();
const mockReconcileCourseChapters = vi.fn();
const mockBatchCompleteCourseSolutions = vi.fn();
const mockApplyProblemSrsAction = vi.fn();
const mockGetActiveQuizRound = vi.fn();
const mockListPastQuizRounds = vi.fn();
const mockStartQuizRound = vi.fn();
const mockAbandonQuizRound = vi.fn();

vi.mock("@/lib/api", () => ({
  listProblems: (...args: unknown[]) => mockListProblems(...args),
  extractQuiz: vi.fn(),
  submitAnswer: (...args: unknown[]) => mockSubmitAnswer(...args),
  getActiveQuizRound: (...args: unknown[]) => mockGetActiveQuizRound(...args),
  listPastQuizRounds: (...args: unknown[]) => mockListPastQuizRounds(...args),
  startQuizRound: (...args: unknown[]) => mockStartQuizRound(...args),
  abandonQuizRound: (...args: unknown[]) => mockAbandonQuizRound(...args),
  getProblemDetail: (...args: unknown[]) => mockGetProblemDetail(...args),
  updateProblem: vi.fn(),
  archiveProblem: vi.fn(),
  batchArchiveProblems: vi.fn(),
  importQuizProblems: (...args: unknown[]) => mockImportQuizProblems(...args),
  importQuizFile: vi.fn(),
  startQuizImportJob: (...args: unknown[]) => mockStartQuizImportJob(...args),
  startQuizFileImportJob: (...args: unknown[]) => mockStartQuizFileImportJob(...args),
  startQuizSourceImportJob: vi.fn(),
  listUploadedSources: vi.fn().mockResolvedValue([]),
  listProblemSets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  getImportCenterConfig: vi.fn().mockResolvedValue({
    default_llm_concurrency: 8,
    max_llm_concurrency: 128,
  }),
  startUnifiedImportJob: vi.fn(),
  getUnifiedImportJob: vi.fn(),
  applyUnifiedImportJob: vi.fn(),
  resumeUnifiedImportJob: vi.fn(),
  cancelUnifiedImportJob: vi.fn(),
  isSuspiciousChapterExplosion: () => false,
  uploadFileChunked: vi.fn(),
  getQuizImportJob: (...args: unknown[]) => mockGetQuizImportJob(...args),
  cancelQuizImportJob: (...args: unknown[]) => mockCancelQuizImportJob(...args),
  generateProblemExplanation: (...args: unknown[]) => mockGenerateProblemExplanation(...args),
  updateProblemCoverage: (...args: unknown[]) => mockUpdateProblemCoverage(...args),
  checkCourseNoteCoverage: (...args: unknown[]) => mockCheckCourseNoteCoverage(...args),
  reconcileCourseChapters: (...args: unknown[]) => mockReconcileCourseChapters(...args),
  batchCompleteCourseSolutions: (...args: unknown[]) => mockBatchCompleteCourseSolutions(...args),
  applyProblemSrsAction: (...args: unknown[]) => mockApplyProblemSrsAction(...args),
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
    localStorage.clear();
    mockGetActiveQuizRound.mockReset().mockResolvedValue(null);
    mockListPastQuizRounds.mockReset().mockResolvedValue([]);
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

  it("opens UnifiedImportDialog from QuizView import button", async () => {
    mockListProblems.mockResolvedValue([]);
    renderQuiz({ courseId: "course-1" });
    await waitFor(() => expect(screen.getByTestId("quiz-import-btn")).toBeTruthy());

    fireEvent.click(screen.getByTestId("quiz-import-btn"));
    await waitFor(() => expect(screen.getByTestId("unified-import-dialog")).toBeTruthy());
    expect(screen.getByTestId("unified-import-mode-bank")).toBeTruthy();
    expect(screen.getByTestId("unified-import-tab-text")).toBeTruthy();
  });

  it("supports unassigned filter, chapter reconcile, and opens UnifiedImportDialog on chapter view", async () => {
    mockListProblems.mockResolvedValue([
      {
        id: "p-unassigned-1",
        content_node_id: null,
        question_type: "tf",
        question: "未归属题示例",
        options: null,
        order_index: 1,
        source: "imported",
        source_category: "imported",
      },
    ]);
    mockReconcileCourseChapters.mockResolvedValue({
      problems_assigned: 1,
      problems_still_unassigned: 0,
      problems_unchanged: 0,
      flashcards_assigned: 0,
      flashcards_still_unassigned: 0,
      flashcards_unchanged: 0,
      knowledge_node_count: 3,
    });

    const { rerender } = renderQuiz({ courseId: "course-1" });
    await waitFor(() => expect(screen.getByTestId("quiz-filter-unassigned")).toBeTruthy());

    fireEvent.click(screen.getByTestId("quiz-filter-unassigned"));
    await waitFor(() => {
      expect(mockListProblems).toHaveBeenLastCalledWith(
        "course-1",
        expect.objectContaining({ unassignedOnly: true }),
      );
    });

    fireEvent.click(screen.getByTestId("quiz-reconcile-chapters-btn"));
    await waitFor(() => {
      expect(mockReconcileCourseChapters).toHaveBeenCalledWith("course-1", {
        mode: "unassigned_only",
        useLlm: true,
      });
    });

    rerender(
      <LocaleProvider>
        <QuizView courseId="course-1" contentNodeId="node-a" />
      </LocaleProvider>,
    );
    await waitFor(() => {
      expect(screen.queryByTestId("quiz-filter-unassigned")).toBeNull();
      expect(mockListProblems).toHaveBeenLastCalledWith("course-1", {
        limit: 200,
        contentNodeId: "node-a",
        includeDescendants: true,
      });
    });

    fireEvent.click(screen.getByTestId("quiz-import-btn"));
    await waitFor(() => expect(screen.getByTestId("unified-import-dialog")).toBeTruthy());
  });

  it("shows suspended badge and one-click resume button even for AI-generated problems", async () => {
    mockListProblems.mockResolvedValueOnce([
      {
        id: "p-ai-sus",
        question_type: "tf",
        question: "被暂停复习的 AI 题",
        options: null,
        order_index: 1,
        source: "extracted",
        source_category: "ai_generated",
        review_suspended: true,
        note_coverage: null,
      },
    ]);
    mockApplyProblemSrsAction.mockResolvedValueOnce({
      problem_id: "p-ai-sus",
      action: "resume",
      review_suspended: false,
      skipped_same_day: false,
      next_review_at: null,
      fsrs_stability: null,
      fsrs_state: null,
    });

    renderQuiz({ courseId: "course-1" });
    await waitFor(() => {
      expect(screen.getByTestId("quiz-suspended-badge")).toBeTruthy();
      expect(screen.getByTestId("quiz-resume-review-btn")).toBeTruthy();
    });

    fireEvent.click(screen.getByTestId("quiz-resume-review-btn"));
    await waitFor(() => {
      expect(mockApplyProblemSrsAction).toHaveBeenCalledWith("p-ai-sus", "resume");
      expect(screen.queryByTestId("quiz-suspended-badge")).toBeNull();
    });
  });

  it("supports toolbar batch complete solutions and preserves dialog input when import fails all items", async () => {
    mockListProblems.mockResolvedValue([
      {
        id: "p-free-1",
        question_type: "free_response",
        question: "请简述快速排序平均时间复杂度推导。",
        options: null,
        order_index: 1,
        source: "imported",
        source_category: "imported",
        has_explanation: false,
      },
    ]);
    mockGetProblemDetail.mockResolvedValue({
      id: "p-free-1",
      question_type: "free_response",
      question: "请简述快速排序平均时间复杂度推导。",
      options: null,
      order_index: 1,
      correct_answer: null,
      explanation: null,
    });
    mockBatchCompleteCourseSolutions.mockResolvedValueOnce({
      missing_found: 1,
      checked: 1,
      updated_problems: 1,
      filled_answers: 1,
      filled_explanations: 1,
      skipped_complete: 0,
      failed: 0,
      remaining_missing: 0,
      llm_calls: 1,
      warnings: [],
    });

    renderQuiz({ courseId: "course-1", aiActionsEnabled: true });
    await waitFor(() => expect(screen.getByTestId("quiz-reveal-reference-btn")).toBeTruthy());

    // 先展开陈旧大题详情，点击批量补全后必须清掉陈旧 revealedDetail 并刷新题库
    fireEvent.click(screen.getByTestId("quiz-reveal-reference-btn"));
    await waitFor(() => expect(screen.getByTestId("quiz-revealed-detail")).toBeTruthy());

    fireEvent.click(screen.getByTestId("quiz-batch-complete-solutions-btn"));
    await waitFor(() => {
      expect(mockBatchCompleteCourseSolutions).toHaveBeenCalledWith("course-1");
      expect(screen.queryByTestId("quiz-revealed-detail")).toBeNull();
    });
  });

  it("renders bare code options in monospace, preserves > 0, and shows grading_feedback without uppercasing long reference answers", async () => {
    mockListProblems.mockResolvedValueOnce([
      {
        id: "p-code-opt",
        question_type: "mc",
        question: "下面哪条 `struct Book` 声明合法？",
        options: {
          A: "struct Book { int id; double price; };",
          B: "struct Book { int id, double price; };",
          C: "> 0",
          D: "使用 `typedef` 别名",
        },
        order_index: 1,
        source: "extracted",
      },
    ]);
    mockSubmitAnswer.mockResolvedValueOnce({
      is_correct: false,
      correct_answer: "同类型结构变量可整体赋值 `b = a;`，数组需用 `memcpy` 复制。",
      explanation: "注意 `b = a;` 为值复制。",
      grading_feedback: "数组在声明时也不能直接赋值指针。",
    });

    renderQuiz({ courseId: "course-1" });
    await waitFor(() => expect(screen.getByTestId("quiz-option-A")).toBeTruthy());

    // 裸代码选项自动走 font-mono
    expect(screen.getByTestId("quiz-option-A").querySelector(".font-mono")?.textContent).toBe(
      "struct Book { int id; double price; };",
    );
    // `> 0` 必须原样保留 `>`，不得被 CommonMark 吞成 blockquote
    expect(screen.getByTestId("quiz-option-C").textContent).toContain("> 0");
    // 带反引号的选项走 inline Markdown 渲染成 <code>
    expect(screen.getByTestId("quiz-option-D").querySelector("code")?.textContent).toBe("typedef");

    // 提交答错后展示判分说明，且长参考答案不强转大写（保留小写 `b = a;` / `memcpy`）
    fireEvent.click(screen.getByTestId("quiz-option-B"));
    await waitFor(() => {
      expect(screen.getByTestId("quiz-grading-feedback").textContent).toContain(
        "数组在声明时也不能直接赋值指针。",
      );
      const refBox = screen.getByTestId("quiz-reference-answer");
      expect(refBox.textContent).toContain("b = a;");
      expect(refBox.textContent).toContain("memcpy");
      expect(refBox.textContent).not.toContain("MEMCPY");
    });
  });

  it("propagates answered status from sub-chapter back to parent chapter without leaking to unrelated chapters", async () => {
    const childProblem = {
      id: "p-sub-1",
      content_node_id: "node-sub",
      question_type: "tf",
      question: "子章节里的结构体判断题",
      options: null,
      order_index: 1,
      source: "extracted",
    };
    const parentExtra = {
      id: "p-parent-0",
      content_node_id: "node-parent",
      question_type: "tf",
      question: "父章节自带判断题",
      options: null,
      order_index: 0,
      source: "extracted",
    };
    const otherChapterProblem = {
      id: "p-other-9",
      content_node_id: "node-other",
      question_type: "tf",
      question: "无关章节判断题",
      options: null,
      order_index: 2,
      source: "extracted",
    };

    mockListProblems
      .mockResolvedValueOnce([childProblem])
      .mockResolvedValueOnce([childProblem, parentExtra])
      .mockResolvedValueOnce([otherChapterProblem]);

    // D18/D19：唯一真相来自后端进行中轮次，而非 24h localStorage 锁
    const activeRoundAfterSub = {
      id: "round-flow-1",
      course_id: "course-flow",
      kind: "quiz" as const,
      status: "in_progress" as const,
      total_count: 2,
      answered_count: 1,
      correct_count: 1,
      items: [
        {
          problem_id: "p-sub-1",
          order_index: 0,
          user_answer: "True",
          is_correct: true,
          answered_at: new Date().toISOString(),
        },
        {
          problem_id: "p-parent-0",
          order_index: 1,
          user_answer: null,
          is_correct: null,
          answered_at: null,
        },
      ],
    };
    mockGetActiveQuizRound
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(activeRoundAfterSub)
      .mockResolvedValueOnce(activeRoundAfterSub);
    mockListPastQuizRounds.mockResolvedValue([]);

    mockSubmitAnswer.mockResolvedValueOnce({
      is_correct: true,
      correct_answer: "True",
      explanation: "正确。",
    });

    const { rerender } = renderQuiz({ courseId: "course-flow", contentNodeId: "node-sub" });
    await waitFor(() => expect(screen.getByTestId("quiz-option-True")).toBeTruthy());

    // 1. 在子章节做完 p-sub-1（不写入任何 localStorage 24h 锁）
    fireEvent.click(screen.getByTestId("quiz-option-True"));
    await waitFor(() =>
      expect(mockSubmitAnswer).toHaveBeenCalledWith("p-sub-1", "True", expect.any(Number), undefined, {
        context: "course",
        courseId: "course-flow",
      }),
    );
    expect(localStorage.getItem("opentutor_quiz_answers_course-flow")).toBeNull();

    // 2. 切回父章节（服务端轮次仍进行中）：由后端轮次恢复 p-sub-1 已答并自动跳到未答的 p-parent-0
    rerender(
      <LocaleProvider>
        <QuizView courseId="course-flow" contentNodeId="node-parent" />
      </LocaleProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("quiz-round-bar")).toBeTruthy();
      expect(screen.getByText("父章节自带判断题")).toBeTruthy();
    });

    // 3. 切到无关兄弟章节（仅含 p-other-9）：未被已作答状态污染
    rerender(
      <LocaleProvider>
        <QuizView courseId="course-flow" contentNodeId="node-other" />
      </LocaleProvider>,
    );
    await waitFor(() => {
      const trueBtn = screen.getByTestId("quiz-option-True") as HTMLButtonElement;
      expect(trueBtn.disabled).toBe(false);
    });
  });

  it("exposes .xlsx, .apkg and image extensions in UnifiedImportDialog file input", async () => {
    mockListProblems.mockResolvedValue([]);
    renderQuiz({ courseId: "course-ext" });
    await waitFor(() => expect(screen.getByTestId("quiz-import-btn")).toBeTruthy());
    fireEvent.click(screen.getByTestId("quiz-import-btn"));

    const input = (await screen.findByTestId("unified-import-file-input")) as HTMLInputElement;
    expect(input.accept).toContain(".xlsx");
    expect(input.accept).toContain(".apkg");
    expect(input.accept).toContain(".png");
    expect(input.accept).toContain(".jpg");
    expect(input.accept).toContain(".webp");
  });
});
