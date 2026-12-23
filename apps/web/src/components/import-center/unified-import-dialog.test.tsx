import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";
import { UnifiedImportDialog } from "./unified-import-dialog";

const mockListUploadedSources = vi.fn();
const mockGetImportCenterConfig = vi.fn();
const mockStartUnifiedImportJob = vi.fn();
const mockGetUnifiedImportJob = vi.fn();
const mockApplyUnifiedImportJob = vi.fn();
const mockResumeUnifiedImportJob = vi.fn();
const mockCancelUnifiedImportJob = vi.fn();

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    listUploadedSources: (...args: unknown[]) => mockListUploadedSources(...args),
    listProblemSets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    getImportCenterConfig: (...args: unknown[]) => mockGetImportCenterConfig(...args),
    uploadFileChunked: vi.fn(),
    startUnifiedImportJob: (...args: unknown[]) => mockStartUnifiedImportJob(...args),
    getUnifiedImportJob: (...args: unknown[]) => mockGetUnifiedImportJob(...args),
    applyUnifiedImportJob: (...args: unknown[]) => mockApplyUnifiedImportJob(...args),
    resumeUnifiedImportJob: (...args: unknown[]) => mockResumeUnifiedImportJob(...args),
    cancelUnifiedImportJob: (...args: unknown[]) => mockCancelUnifiedImportJob(...args),
    isSuspiciousChapterExplosion: actual.isSuspiciousChapterExplosion,
  };
});

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => ({
    role: "admin",
    isAdmin: true,
    isGuest: false,
    roleReady: true,
    userId: "u-admin",
  }),
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

describe("UnifiedImportDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    mockGetImportCenterConfig.mockResolvedValue({
      default_llm_concurrency: 8,
      max_llm_concurrency: 128,
    });
    mockListUploadedSources.mockResolvedValue([
      {
        source_id: "src-1",
        course_id: "c1",
        filename: "workbook.pdf",
        ext: ".pdf",
        size_bytes: 5 * 1024 * 1024,
        sha256: "abc",
        pdf_info: { page_count: 40, is_scanned: true, sample_chars_per_page: 0 },
      },
    ]);
  });

  it("renders review panel with chapter alignment, default-off reorder checkbox, and QA warning", async () => {
    mockGetUnifiedImportJob.mockResolvedValue({
      job_id: "job-1",
      course_id: "c1",
      center_task_id: "task-1",
      status: "ready_for_review",
      phase: "分析完成，等待确认应用",
      completed_steps: 3,
      total_steps: 3,
      error: null,
      options: { reorder_by_file: false },
      sources_summary: [
        { source_id: "src-1", filename: "questions.md", role: "questions", chapters_found: 2, problems_found: 2, answers_found: 0 },
        { source_id: "src-2", filename: "answers.md", role: "answers", chapters_found: 2, problems_found: 0, answers_found: 2 },
      ],
      chapter_plan: {
        reorder_by_file: false,
        matched_count: 1,
        new_count: 1,
        existing_count: 2,
        items: [
          {
            file_title: "第1章 数组",
            normalized_key: "数组",
            action: "match",
            matched_node_id: "n1",
            matched_node_title: "数组基础",
            confidence: 0.9,
            parent_id: null,
            level: 0,
            insert_after_node_id: null,
            insert_before_node_id: null,
          },
          {
            file_title: "第2章 指针",
            normalized_key: "指针",
            action: "create",
            matched_node_id: null,
            matched_node_title: null,
            confidence: 0,
            parent_id: null,
            level: 0,
            insert_after_node_id: "n1",
            insert_before_node_id: null,
          },
        ],
      },
      qa_match_report: {
        total_problems: 2,
        total_answers: 2,
        matched_count: 2,
        matched_by_chapter_and_no: 2,
        matched_by_unique_no: 0,
        unmatched_problems: 0,
        unmatched_answers: 0,
        already_had_answer: 0,
      },
      qa_verification: {
        status: "warning",
        sampled_count: 2,
        passed_count: 1,
        pass_rate: 0.5,
        flagged_samples: [
          { question_no: "2", question: "指针存储什么？", matched_answer: "A", reason: "Possible offset" },
        ],
      },
      problem_count: 2,
      preview_duplicates_skipped: 5,
      problem_previews: [
        {
          index: 1,
          question_no: "1",
          chapter_hint: "第1章 数组",
          question_type: "mc",
          question: "数组下标从几开始？",
          correct_answer: "A",
          has_explanation: true,
          qa_match_strategy: "chapter_and_no",
        },
      ],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    });

    mockApplyUnifiedImportJob.mockResolvedValue({
      job_id: "job-1",
      course_id: "c1",
      status: "applied",
      phase: "已应用入库",
      completed_steps: 3,
      total_steps: 3,
      options: {},
      sources_summary: [],
      problem_count: 2,
      preview_duplicates_skipped: 5,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: {
        chapters_created: 1,
        chapters_matched: 1,
        chapters_reordered: false,
        problems_created: 2,
        problems_skipped_duplicates: 0,
        flashcards_created: 0,
      },
    });

    const onApplied = vi.fn();
    const onOpenChange = vi.fn();

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-1"
          onOpenChange={onOpenChange}
          onApplied={onApplied}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-review-panel")).toBeInTheDocument();
    });

    // 重排开关必须默认关闭
    const reorderCheckbox = screen.getByTestId("unified-import-reorder-checkbox") as HTMLInputElement;
    expect(reorderCheckbox.checked).toBe(false);

    // 抽样校验告警卡片与预去重徽章应展示
    expect(screen.getByTestId("unified-import-preview-duplicates-badge")).toHaveTextContent(/已去重：5 道|5 duplicates removed/);
    expect(screen.getByTestId("unified-import-qa-report")).toBeInTheDocument();
    expect(screen.getByText(/Possible offset/)).toBeInTheDocument();

    // 点击确认应用
    fireEvent.click(screen.getByTestId("unified-import-apply-btn"));
    await waitFor(() => {
      expect(mockApplyUnifiedImportJob).toHaveBeenCalledWith(
        "job-1",
        expect.objectContaining({
          apply_chapters: true,
          create_new_chapters: true,
          reorder_by_file: false,
          apply_problems: true,
        }),
      );
    });
    expect(onApplied).toHaveBeenCalledTimes(1);
  });

  it("keeps createNewChapters enabled for structured 25-node hierarchy tree and renders indentation", async () => {
    const items = [
      {
        file_title: "第一部分 一元函数微积分学",
        normalized_key: "一元函数微积分学",
        action: "create" as const,
        matched_node_id: null,
        matched_node_title: null,
        confidence: 0,
        parent_id: null,
        parent_title: null,
        level: 0,
        insert_after_node_id: null,
        insert_before_node_id: null,
      },
      ...Array.from({ length: 24 }, (_, idx) => ({
        file_title: `第${idx + 1}节 小节${idx + 1}`,
        normalized_key: `小节${idx + 1}`,
        action: "create" as const,
        matched_node_id: null,
        matched_node_title: null,
        confidence: 0,
        parent_id: null,
        parent_title: "第一部分 一元函数微积分学",
        level: 1,
        insert_after_node_id: null,
        insert_before_node_id: null,
      })),
    ];

    mockGetUnifiedImportJob.mockResolvedValue({
      job_id: "job-tree",
      course_id: "c1",
      center_task_id: "t-tree",
      status: "ready_for_review",
      phase: "分析完成，等待确认应用",
      completed_steps: 2,
      total_steps: 2,
      error: null,
      options: {},
      sources_summary: [
        {
          source_id: "src-1",
          filename: "math.pdf",
          role: "mixed",
          parser_engine: "mineru",
          chapters_found: 25,
          problems_found: 10,
          answers_found: 0,
        },
      ],
      chapter_plan: {
        reorder_by_file: false,
        matched_count: 0,
        new_count: 25,
        existing_count: 0,
        items,
      },
      qa_match_report: null,
      qa_verification: null,
      problem_count: 10,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    });
    mockApplyUnifiedImportJob.mockResolvedValue({
      job_id: "job-tree",
      course_id: "c1",
      center_task_id: "t-tree",
      status: "applied",
      phase: "已完成",
      completed_steps: 2,
      total_steps: 2,
      error: null,
      options: {},
      sources_summary: [],
      chapter_plan: null,
      qa_match_report: null,
      qa_verification: null,
      problem_count: 10,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: {
        chapters_created: 25,
        chapters_matched: 0,
        chapters_reordered: false,
        problems_created: 10,
        problems_skipped_duplicates: 0,
        flashcards_created: 0,
      },
    });

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-tree"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-review-panel")).toBeInTheDocument();
    });

    // 子节点应渲染树形符号 └
    expect(screen.getAllByText("└").length).toBeGreaterThanOrEqual(1);

    // 25 节点层级树不应触发误关，点击应用时 create_new_chapters 应保持 true
    fireEvent.click(screen.getByTestId("unified-import-apply-btn"));
    await waitFor(() => {
      expect(mockApplyUnifiedImportJob).toHaveBeenCalledWith(
        "job-tree",
        expect.objectContaining({
          apply_chapters: true,
          create_new_chapters: true,
        }),
      );
    });
  });

  it("allows up to 100 hierarchical chapters on empty course and resets applyChapters on reopen", async () => {
    const { isSuspiciousChapterExplosion } = await import("@/lib/api");
    const items75 = [
      {
        file_title: "第一部分",
        normalized_key: "第一部分",
        action: "create" as const,
        matched_node_id: null,
        matched_node_title: null,
        confidence: 0,
        parent_id: null,
        parent_title: null,
        level: 0,
        insert_after_node_id: null,
        insert_before_node_id: null,
      },
      ...Array.from({ length: 74 }, (_, idx) => ({
        file_title: `第${idx + 1}节`,
        normalized_key: `节${idx + 1}`,
        action: "create" as const,
        matched_node_id: null,
        matched_node_title: null,
        confidence: 0,
        parent_id: null,
        parent_title: "第一部分",
        level: 1,
        insert_after_node_id: null,
        insert_before_node_id: null,
      })),
    ];
    expect(
      isSuspiciousChapterExplosion({
        reorder_by_file: false,
        matched_count: 0,
        new_count: 75,
        existing_count: 0,
        items: items75,
      }),
    ).toBe(false);
    expect(
      isSuspiciousChapterExplosion({
        reorder_by_file: false,
        matched_count: 0,
        new_count: 75,
        existing_count: 5,
        items: items75,
      }),
    ).toBe(true);

    // 验证取消勾选 applyChapters 后，关闭并重开新任务时 applyChapters 自动复位为 true
    const makeReviewJob = (jobId: string) => ({
      job_id: jobId,
      course_id: "c1",
      center_task_id: `t-${jobId}`,
      status: "ready_for_review" as const,
      phase: "分析完成，等待确认应用",
      completed_steps: 2,
      total_steps: 2,
      error: null,
      options: {},
      sources_summary: [],
      chapter_plan: {
        reorder_by_file: false,
        matched_count: 0,
        new_count: 2,
        existing_count: 0,
        items: items75.slice(0, 2),
      },
      qa_match_report: null,
      qa_verification: null,
      problem_count: 1,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    });

    mockGetUnifiedImportJob.mockResolvedValueOnce(makeReviewJob("job-reset-1"));
    const { rerender } = render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-reset-1"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("unified-import-review-panel")).toBeInTheDocument();
    });
    const applyChaptersCheckbox = screen.getByLabelText(/应用章节对齐|Apply chapter/i) as HTMLInputElement;
    expect(applyChaptersCheckbox.checked).toBe(true);
    fireEvent.click(applyChaptersCheckbox);
    expect(applyChaptersCheckbox.checked).toBe(false);

    // 关闭弹窗再重新打开新任务
    rerender(
      <LocaleProvider>
        <UnifiedImportDialog
          open={false}
          courseId="c1"
          initialJobId={null}
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );
    mockGetUnifiedImportJob.mockResolvedValueOnce(makeReviewJob("job-reset-2"));
    rerender(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-reset-2"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("unified-import-review-panel")).toBeInTheDocument();
    });
    const reopenedCheckbox = screen.getByLabelText(/应用章节对齐|Apply chapter/i) as HTMLInputElement;
    expect(reopenedCheckbox.checked).toBe(true);
  });

  it("shows applying status banner during apply and reports skipped duplicates in success toast", async () => {
    const { toast } = await import("sonner");
    mockGetUnifiedImportJob.mockResolvedValue({
      job_id: "job-apply-ux",
      course_id: "c1",
      center_task_id: "t-ux",
      status: "ready_for_review",
      phase: "分析完成，等待确认应用",
      completed_steps: 2,
      total_steps: 2,
      error: null,
      options: {},
      sources_summary: [],
      chapter_plan: null,
      qa_match_report: null,
      qa_verification: null,
      problem_count: 10,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    });

    let resolveApply!: (val: unknown) => void;
    mockApplyUnifiedImportJob.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveApply = resolve;
        }),
    );

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-apply-ux"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-review-panel")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("unified-import-apply-btn"));

    // 应用请求进行中必须显示同步入库横幅与加载按钮文案
    await waitFor(() => {
      expect(screen.getByTestId("unified-import-applying-banner")).toBeInTheDocument();
    });
    expect(screen.getByTestId("unified-import-apply-btn")).toBeDisabled();

    resolveApply({
      job_id: "job-apply-ux",
      course_id: "c1",
      center_task_id: "t-ux",
      status: "applied",
      phase: "已应用入库",
      completed_steps: 2,
      total_steps: 2,
      error: null,
      options: {},
      sources_summary: [],
      chapter_plan: null,
      qa_match_report: null,
      qa_verification: null,
      problem_count: 10,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: {
        chapters_created: 2,
        chapters_matched: 0,
        chapters_reordered: false,
        problems_created: 7,
        problems_skipped_duplicates: 3,
        flashcards_created: 0,
      },
    });

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/跳过重复 3 道|3 duplicates skipped/));
    });
  });

  it("renders paused LLM banner, resumes with retry_llm and restarts polling into diagnostic log review", async () => {
    const pausedSnap = {
      job_id: "job-paused",
      course_id: "c1",
      center_task_id: "t-paused",
      status: "paused" as const,
      phase: "LLM 调用中断，等待处理",
      completed_steps: 1,
      total_steps: 4,
      error: null,
      options: {},
      sources_summary: [],
      chapter_plan: null,
      qa_match_report: null,
      qa_verification: null,
      pause_info: {
        stage: "file_parsing",
        category: "quota_exhausted",
        status_code: 402,
        message: "402 Payment Required",
        detail: "Account balance is insufficient.",
        saved_problems_count: 120,
        saved_answers_count: 0,
      },
      diagnostic_log: null,
      problem_count: 120,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    };

    const readySnap = {
      ...pausedSnap,
      status: "ready_for_review" as const,
      phase: "分析完成，等待确认应用",
      pause_info: null,
      problem_count: 150,
      diagnostic_log: {
        total_issues: 2,
        truncated: false,
        summary_by_reason: [
          { code: "missing_sub_group", count: 1 },
          { code: "answer_subgroup_missing", count: 1 },
        ],
        items: [
          {
            index: 1,
            question_no: "3",
            chapter_hint: "第一节 函数",
            sub_group: null,
            question_type: "mc",
            question: "求 $f(x)=x^2$ 定义域",
            severity: "warning" as const,
            reason_code: "missing_sub_group",
            detail: "同章答案池存在分组",
          },
          {
            index: 2,
            question_no: "4",
            chapter_hint: "第三节 隐函数",
            sub_group: "advanced",
            question_type: "calculation",
            question: "求隐函数导数",
            severity: "warning" as const,
            reason_code: "answer_subgroup_missing",
            detail: "答案池分组 advanced 缺失",
          },
        ],
      },
    };

    mockGetUnifiedImportJob
      .mockResolvedValueOnce(pausedSnap)
      .mockResolvedValueOnce(readySnap);

    mockResumeUnifiedImportJob.mockResolvedValueOnce({
      ...pausedSnap,
      status: "running",
      phase: "已恢复，继续 LLM 解析...",
      pause_info: null,
    });

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open
          courseId="c1"
          initialJobId="job-paused"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-paused-banner")).toBeInTheDocument();
    });
    expect(screen.getByText("HTTP 402")).toBeInTheDocument();
    expect(screen.getByText(/Account balance is insufficient/)).toBeInTheDocument();

    // 点击“已处理好，继续 LLM 解析”后应调用 resume 并重启轮询拿到 ready_for_review
    fireEvent.click(screen.getByTestId("unified-import-resume-llm-btn"));

    await waitFor(() => {
      expect(mockResumeUnifiedImportJob).toHaveBeenCalledWith("job-paused", "retry_llm");
    });

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-diagnostic-log")).toBeInTheDocument();
    });

    // 点击按原因筛选按钮并验证只展示对应明细
    fireEvent.click(screen.getByTestId("diag-filter-answer_subgroup_missing"));
    expect(screen.getByText(/答案池分组 advanced 缺失/)).toBeInTheDocument();
    expect(screen.queryByText(/同章答案池存在分组/)).toBeNull();
  });

  it("allows configuring AI concurrency with non-destructive server config merge and submits llm_concurrency", async () => {
    let resolveConfig!: (val: { default_llm_concurrency: number; max_llm_concurrency: number }) => void;
    mockGetImportCenterConfig.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveConfig = resolve;
        }),
    );
    mockStartUnifiedImportJob.mockResolvedValue({
      job_id: "job-conc",
      course_id: "c1",
      status: "running",
      phase: "准备分析...",
      completed_steps: 0,
      total_steps: 3,
      options: { llm_concurrency: 32 },
      sources_summary: [],
      problem_count: 0,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
    });
    mockGetUnifiedImportJob.mockResolvedValue({
      job_id: "job-conc",
      course_id: "c1",
      status: "ready_for_review",
      phase: "分析完成，等待确认应用",
      completed_steps: 3,
      total_steps: 3,
      options: { llm_concurrency: 32 },
      sources_summary: [],
      problem_count: 0,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
    });

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    // 展开高级解析设置，用户先于异步 config 返回点击 32 档位，随后 config 返回默认值 16 不得覆盖用户选择
    fireEvent.click(screen.getByTestId("unified-import-advanced-toggle"));
    fireEvent.click(screen.getByTestId("unified-import-concurrency-preset-32"));
    expect((screen.getByTestId("unified-import-concurrency-input") as HTMLInputElement).value).toBe("32");

    resolveConfig({ default_llm_concurrency: 16, max_llm_concurrency: 64 });
    await waitFor(() => {
      expect(mockGetImportCenterConfig).toHaveBeenCalledTimes(1);
    });
    expect((screen.getByTestId("unified-import-concurrency-input") as HTMLInputElement).value).toBe("32");
    expect(window.localStorage.getItem("opentutor.import.llm_concurrency")).toBe("32");

    // 选中一个已有文件并启动分析，验证 payload 携带 llm_concurrency: 32
    await waitFor(() => {
      expect(screen.getByText(/workbook\.pdf/)).toBeInTheDocument();
    });
    const selectEl = screen.getByTestId("unified-import-reuse-select");
    fireEvent.change(selectEl, { target: { value: "src-1" } });

    fireEvent.click(screen.getByTestId("unified-import-start-btn"));
    await waitFor(() => {
      expect(mockStartUnifiedImportJob).toHaveBeenCalledWith(
        expect.objectContaining({
          course_id: "c1",
          use_llm_parser: true,
          llm_concurrency: 32,
        }),
      );
    });
  });

  it("supports R7 multi-paper mode and inline pasted text submission", async () => {
    mockStartUnifiedImportJob.mockResolvedValue({
      job_id: "job-multi-text",
      course_id: null,
      status: "running",
      phase: "分析中",
      completed_steps: 0,
      total_steps: 2,
      options: { import_mode: "multi_paper" },
      sources_summary: [],
      problem_count: 0,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
    });

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId={null}
          defaultTargetMode="new_set"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    fireEvent.click(screen.getByTestId("unified-import-mode-multi_paper"));
    fireEvent.click(screen.getByTestId("unified-import-tab-text"));
    fireEvent.change(screen.getByTestId("unified-import-paste-title"), {
      target: { value: "2023真题卷" },
    });
    fireEvent.change(screen.getByTestId("unified-import-paste-content"), {
      target: { value: "1. 测试题？\nA. 1\nB. 2\n答案：A" },
    });
    fireEvent.click(screen.getByTestId("unified-import-add-text-btn"));
    fireEvent.click(screen.getByTestId("unified-import-start-btn"));

    await waitFor(() => {
      expect(mockStartUnifiedImportJob).toHaveBeenCalledWith(
        expect.objectContaining({
          import_mode: "multi_paper",
          inline_texts: [
            expect.objectContaining({
              title: "2023真题卷",
              paper_group_id: "paper-2023",
            }),
          ],
          paper_groups: [
            expect.objectContaining({
              group_id: "paper-2023",
              year: 2023,
            }),
          ],
        }),
      );
    });
  });

  it("allows lowering AI concurrency in paused banner before resuming with retry_llm", async () => {
    const pausedSnap = {
      job_id: "job-paused-rl",
      course_id: "c1",
      center_task_id: "t-rl",
      status: "paused" as const,
      phase: "LLM 调用中断，等待处理",
      completed_steps: 1,
      total_steps: 3,
      error: null,
      options: { llm_concurrency: 32 },
      sources_summary: [],
      chapter_plan: null,
      qa_match_report: null,
      qa_verification: null,
      pause_info: {
        stage: "file_parsing",
        category: "rate_limit",
        status_code: 429,
        message: "429 Too Many Requests",
        detail: "Rate limit exceeded",
        saved_problems_count: 20,
        saved_answers_count: 0,
      },
      diagnostic_log: null,
      problem_count: 20,
      problem_previews: [],
      flashcard_count: 0,
      warnings: [],
      apply_result: null,
    };

    mockGetUnifiedImportJob
      .mockResolvedValueOnce(pausedSnap)
      .mockResolvedValueOnce({ ...pausedSnap, status: "ready_for_review", pause_info: null });
    mockResumeUnifiedImportJob.mockResolvedValueOnce({
      ...pausedSnap,
      status: "running",
      options: { llm_concurrency: 4 },
      pause_info: null,
    });

    render(
      <LocaleProvider>
        <UnifiedImportDialog
          open={true}
          courseId="c1"
          initialJobId="job-paused-rl"
          onOpenChange={vi.fn()}
          onApplied={vi.fn()}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("unified-import-paused-banner")).toBeInTheDocument();
    });
    expect(
      (screen.getByTestId("unified-import-paused-concurrency-input") as HTMLInputElement).value,
    ).toBe("32");

    // 调低并发至 4 再续跑，应向 resumeUnifiedImportJob 传入第 3 参数 4
    fireEvent.click(screen.getByTestId("unified-import-paused-preset-4"));
    expect(
      (screen.getByTestId("unified-import-paused-concurrency-input") as HTMLInputElement).value,
    ).toBe("4");

    fireEvent.click(screen.getByTestId("unified-import-resume-llm-btn"));
    await waitFor(() => {
      expect(mockResumeUnifiedImportJob).toHaveBeenCalledWith("job-paused-rl", "retry_llm", 4);
    });
  });
});
