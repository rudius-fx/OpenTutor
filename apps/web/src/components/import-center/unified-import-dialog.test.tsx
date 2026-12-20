import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";
import { UnifiedImportDialog } from "./unified-import-dialog";

const mockListUploadedSources = vi.fn();
const mockStartUnifiedImportJob = vi.fn();
const mockGetUnifiedImportJob = vi.fn();
const mockApplyUnifiedImportJob = vi.fn();
const mockCancelUnifiedImportJob = vi.fn();

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    listUploadedSources: (...args: unknown[]) => mockListUploadedSources(...args),
    uploadFileChunked: vi.fn(),
    startUnifiedImportJob: (...args: unknown[]) => mockStartUnifiedImportJob(...args),
    getUnifiedImportJob: (...args: unknown[]) => mockGetUnifiedImportJob(...args),
    applyUnifiedImportJob: (...args: unknown[]) => mockApplyUnifiedImportJob(...args),
    cancelUnifiedImportJob: (...args: unknown[]) => mockCancelUnifiedImportJob(...args),
    isSuspiciousChapterExplosion: actual.isSuspiciousChapterExplosion,
  };
});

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

    // 抽样校验告警卡片应高亮展示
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
});
