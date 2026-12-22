import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { PaperComposerWorkbench } from "./paper-composer-workbench";
import type { ProblemSetDetail, QuestionBankItem } from "@/lib/api";

const mockListQuestionBank = vi.fn();
const mockListProblemSetProblems = vi.fn();
const mockCreateManualExamPaper = vi.fn();
const mockCreateProblemSetSection = vi.fn();
const mockAutofillWorkbench = vi.fn();

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    listQuestionBank: (...args: unknown[]) => mockListQuestionBank(...args),
    listProblemSetProblems: (...args: unknown[]) => mockListProblemSetProblems(...args),
    createManualExamPaper: (...args: unknown[]) => mockCreateManualExamPaper(...args),
    createProblemSetSection: (...args: unknown[]) => mockCreateProblemSetSection(...args),
    autofillExamPaperWorkbench: (...args: unknown[]) => mockAutofillWorkbench(...args),
  };
});

vi.mock("@/components/shared/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <span>{content}</span>,
}));

vi.mock("@/components/shared/source-label-combobox", () => ({
  SourceLabelCombobox: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (v: string) => void;
  }) => <input value={value} onChange={(e) => onChange(e.target.value)} />,
}));

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => ({ isAdmin: false, isGuest: false, roleReady: true }),
}));

const stableT = (key: string) => key;
const stableTF = (key: string, params?: Record<string, string | number>) =>
  `${key}:${JSON.stringify(params ?? {})}`;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

const SAMPLE_ITEMS: QuestionBankItem[] = [
  {
    id: "prob-1",
    course_id: "course-1",
    problem_set_id: "ps-1",
    problem_set_title: "默认题库",
    content_node_id: null,
    chapter_title: "第一章",
    question_type: "mc",
    question: "TCP 属于 OSI 哪一层？",
    options: { A: "传输层", B: "网络层" },
    difficulty_layer: 1,
    knowledge_points: ["TCP"],
    source: "imported",
    source_category: "imported",
    source_priority: "past_exam",
    source_label: "2025期末",
    source_weight: 5,
    bank_status: "in_bank",
    is_daily_eligible: false,
    has_answer: true,
    has_explanation: true,
    is_unclassified: false,
    review_suspended: false,
    note_coverage: null,
    total_attempts: 0,
    correct_attempts: 0,
    accuracy: null,
    created_at: "2026-01-01T00:00:00Z",
  },
  {
    id: "prob-2",
    course_id: null,
    problem_set_id: "ps-2",
    problem_set_title: "挂载真题集",
    content_node_id: null,
    chapter_title: null,
    question_type: "short_answer",
    question: "简述滑动窗口协议的作用。",
    options: null,
    difficulty_layer: 2,
    knowledge_points: ["流量控制"],
    source: "imported",
    source_category: "imported",
    source_priority: "mock",
    source_label: null,
    source_weight: 3,
    bank_status: "in_bank",
    is_daily_eligible: true,
    has_answer: true,
    has_explanation: false,
    is_unclassified: false,
    review_suspended: false,
    note_coverage: null,
    total_attempts: 2,
    correct_attempts: 1,
    accuracy: 0.5,
    created_at: "2026-01-02T00:00:00Z",
  },
];

describe("PaperComposerWorkbench (v0.46.0)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockListQuestionBank.mockResolvedValue({
      course_id: "course-1",
      total: 2,
      limit: 40,
      offset: 0,
      items: SAMPLE_ITEMS,
    });
    mockListProblemSetProblems.mockResolvedValue({
      total: 2,
      items: SAMPLE_ITEMS,
    });
    mockCreateManualExamPaper.mockResolvedValue({ id: "paper-new" });
    mockCreateProblemSetSection.mockResolvedValue({ id: "sec-new" });
  });

  it("supports course dual-pane add, add section, transfer, real-time total points, and save", async () => {
    const onSaved = vi.fn();
    render(
      <PaperComposerWorkbench
        mode="course"
        courseId="course-1"
        onSaved={onSaved}
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("pool-item-prob-1")).toBeTruthy();
    });

    // 验证默认以 examEligibleOnly=true 拉取课程题池
    expect(mockListQuestionBank).toHaveBeenCalledWith(
      "course-1",
      expect.objectContaining({ examEligibleOnly: true, attemptStatus: "all" }),
    );

    // 左栏加入 prob-1 与 prob-2
    fireEvent.click(within(screen.getByTestId("pool-item-prob-1")).getByText("exam.workbench.addToSectionBtn"));
    fireEvent.click(within(screen.getByTestId("pool-item-prob-2")).getByText("exam.workbench.addToSectionBtn"));

    // 右栏实时统计：2 题 * 2 分 = 4 分
    expect(screen.getByTestId("workbench-totals").textContent).toContain('"count":2');
    expect(screen.getByTestId("workbench-totals").textContent).toContain('"points":4');

    // 新增第二个大题，将 prob-2 跨大题移过去
    fireEvent.click(screen.getByText("exam.workbench.addSectionBtn"));
    const moveSelect = within(screen.getByTestId("structure-problem-prob-2")).getByLabelText(
      "exam.workbench.moveToSectionLabel",
    ) as HTMLSelectElement;
    const secondSecOption = moveSelect.options[1];
    fireEvent.change(moveSelect, { target: { value: secondSecOption.value } });

    // 填写卷名并保存
    const titleInput = screen.getByPlaceholderText("exam.paperTitlePlaceholder");
    fireEvent.change(titleInput, { target: { value: "2026 计网模拟卷" } });
    fireEvent.click(screen.getByText("exam.confirmManualPaperBtn"));

    await waitFor(() => {
      expect(mockCreateManualExamPaper).toHaveBeenCalledTimes(1);
    });
    const savedPayload = mockCreateManualExamPaper.mock.calls[0][1];
    expect(savedPayload.title).toBe("2026 计网模拟卷");
    expect(savedPayload.sections).toHaveLength(2);
    expect(savedPayload.sections[0].problem_ids).toEqual(["prob-1"]);
    expect(savedPayload.sections[1].problem_ids).toEqual(["prob-2"]);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("maps unified attempt status wrong_ever -> wrong in problem_set mode and saves paper section", async () => {
    const onSaved = vi.fn();
    const psDetail = {
      id: "ps-1",
      owner_id: "u-1",
      owner_name: "Owner",
      title: "计网真题集",
      description: null,
      organization_mode: "past_papers",
      visibility: "private",
      is_featured: false,
      is_course_default: false,
      tags: [],
      problem_count: 2,
      chapter_count: 0,
      paper_count: 0,
      mounted_course_count: 0,
      include_in_today_queue: false,
      user_answered_count: 0,
      user_wrong_count: 0,
      can_edit: true,
      can_moderate: false,
      can_publish_guest: false,
      sections: [],
      by_question_type: { mc: 1, short_answer: 1 },
      by_difficulty: { "1": 1, "2": 1 },
      knowledge_points: ["TCP"],
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    } as ProblemSetDetail;

    render(
      <PaperComposerWorkbench
        mode="problem_set"
        problemSet={psDetail}
        onSaved={onSaved}
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId("pool-item-prob-1")).toBeTruthy();
    });

    // 切换作答状态为 wrong_ever -> 工坊接口应映射为 status="wrong"
    const statusSelect = screen.getByLabelText("exam.workbench.filterStatus");
    fireEvent.change(statusSelect, { target: { value: "wrong_ever" } });

    await waitFor(() => {
      expect(mockListProblemSetProblems).toHaveBeenLastCalledWith(
        "ps-1",
        expect.objectContaining({ status: "wrong", exam_eligible_only: true }),
      );
    });

    // 加题、填标题并保存为 section_type="paper"
    fireEvent.click(within(screen.getByTestId("pool-item-prob-1")).getByText("exam.workbench.addToSectionBtn"));
    fireEvent.change(screen.getByPlaceholderText("exam.paperTitlePlaceholder"), {
      target: { value: "2025 计网期末真题" },
    });
    fireEvent.click(screen.getByText("exam.confirmManualPaperBtn"));

    await waitFor(() => {
      expect(mockCreateProblemSetSection).toHaveBeenCalledTimes(1);
    });
    expect(mockCreateProblemSetSection.mock.calls[0][0]).toBe("ps-1");
    expect(mockCreateProblemSetSection.mock.calls[0][1]).toMatchObject({
      title: "2025 计网期末真题",
      section_type: "paper",
      paper_config: expect.objectContaining({
        sections: [
          expect.objectContaining({
            problem_ids: ["prob-1"],
          }),
        ],
      }),
    });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });
});
