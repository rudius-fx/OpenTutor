import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ProblemBankCore, type ProblemBankAdapter } from "./index";

const stableT = (key: string) => key;
const stableTF = (key: string, params?: Record<string, string | number>) =>
  `${key}:${JSON.stringify(params ?? {})}`;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
}));

vi.mock("@/components/shared/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <span>{content}</span>,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

describe("ProblemBankCore", () => {
  it("renders 3-card empty onboarding guide when set has 0 problems", async () => {
    const onOpenImport = vi.fn();
    const adapter: ProblemBankAdapter = {
      mode: "problem_set",
      scopeKey: "set:s1",
      problemSetId: "s1",
      isGuest: false,
      canEdit: true,
      aiActionsEnabled: true,
      loadProblems: vi.fn().mockResolvedValue({
        total: 0,
        items: [],
        examProtectedHiddenCount: 0,
        shieldedPapers: [],
      }),
      buildPracticeSet: vi.fn(),
      onOpenImport,
    };

    render(<ProblemBankCore adapter={adapter} allowCreateProblem />);

    await waitFor(() => {
      expect(screen.getByText("problemBank.empty.title")).toBeTruthy();
    });
    fireEvent.click(screen.getByText("problemBank.empty.importTitle"));
    expect(onOpenImport).toHaveBeenCalledTimes(1);
  });

  it("shows ExamShieldBanner and collapses shielded rows until revealed", async () => {
    const loadProblems = vi
      .fn()
      .mockResolvedValueOnce({
        total: 0,
        items: [],
        examProtectedHiddenCount: 2,
        shieldedPapers: [
          {
            paper_id: "p-1",
            target_type: "section",
            title: "2025 真题卷",
            problem_set_id: "s1",
            hidden_count: 2,
            paper_kind: "past_exam",
            reason: "paper_default_lock",
          },
        ],
      })
      .mockResolvedValueOnce({
        total: 1,
        items: [
          {
            id: "q-1",
            course_id: null,
            content_node_id: null,
            chapter_title: null,
            question_type: "mc",
            question: "隐藏题干内容",
            options: { A: "1", B: "2" },
            difficulty_layer: 2,
            knowledge_points: [],
            source: "imported",
            source_category: "imported",
            source_priority: "past_exam",
            source_weight: 2.2,
            bank_status: "in_bank",
            is_daily_eligible: false,
            is_exam_protected: true,
            protected_paper_titles: ["2025 真题卷"],
            has_answer: true,
            has_explanation: true,
            is_unclassified: false,
            review_suspended: false,
            note_coverage: null,
            total_attempts: 0,
            correct_attempts: 0,
            accuracy: null,
            created_at: null,
          },
        ],
        examProtectedHiddenCount: 0,
        shieldedPapers: [
          {
            paper_id: "p-1",
            target_type: "section",
            title: "2025 真题卷",
            problem_set_id: "s1",
            hidden_count: 1,
            paper_kind: "past_exam",
            reason: "paper_default_lock",
          },
        ],
      });

    const adapter: ProblemBankAdapter = {
      mode: "problem_set",
      scopeKey: "set:s1",
      problemSetId: "s1",
      isGuest: false,
      canEdit: true,
      aiActionsEnabled: true,
      loadProblems,
      buildPracticeSet: vi.fn(),
    };

    render(<ProblemBankCore adapter={adapter} />);

    await waitFor(() => {
      expect(screen.getByTestId("exam-shield-banner")).toBeTruthy();
    });

    fireEvent.click(screen.getByText("problemBank.shield.showProtected"));

    await waitFor(() => {
      expect(screen.getByText("problemBank.shield.revealRow")).toBeTruthy();
    });
    // 折叠状态下绝不剧透真实题干
    expect(screen.queryByText("隐藏题干内容")).toBeNull();

    fireEvent.click(screen.getByText("problemBank.shield.revealRow"));
    await waitFor(() => {
      expect(screen.getByText("隐藏题干内容")).toBeTruthy();
    });
  });

  it("supports local attemptStatus filtering in guest mode using localStorage stats", async () => {
    const { recordGuestPracticeAttempt } = await import("@/lib/guest-local-store");
    const scopeKey = "set:guest-filter-test";
    window.localStorage.clear();
    recordGuestPracticeAttempt(scopeKey, "g-1", "A", true);
    recordGuestPracticeAttempt(scopeKey, "g-2", "B", false);

    const baseItem = (id: string, question: string) => ({
      id,
      course_id: null,
      content_node_id: null,
      chapter_title: null,
      question_type: "mc" as const,
      question,
      options: { A: "1", B: "2" },
      difficulty_layer: 2,
      knowledge_points: [],
      source: "imported",
      source_category: "imported" as const,
      source_priority: "exercise" as const,
      source_weight: 1.0,
      bank_status: "in_bank" as const,
      is_daily_eligible: true,
      is_exam_protected: false,
      protected_paper_titles: [],
      has_answer: true,
      has_explanation: true,
      is_unclassified: false,
      review_suspended: false,
      note_coverage: null,
      total_attempts: 0,
      correct_attempts: 0,
      accuracy: null,
      created_at: null,
    });

    const allItems = [
      baseItem("g-1", "访客已答对题"),
      baseItem("g-2", "访客曾答错题"),
      baseItem("g-3", "访客未答题"),
    ];

    const adapter: ProblemBankAdapter = {
      mode: "problem_set",
      scopeKey,
      problemSetId: "guest-filter-test",
      isGuest: true,
      canEdit: false,
      aiActionsEnabled: false,
      loadProblems: vi.fn().mockResolvedValue({
        total: allItems.length,
        items: allItems,
        examProtectedHiddenCount: 0,
        shieldedPapers: [],
      }),
      buildPracticeSet: vi.fn(),
    };

    render(<ProblemBankCore adapter={adapter} />);

    await waitFor(() => {
      expect(screen.getByText("访客已答对题")).toBeTruthy();
      expect(screen.getByText("访客未答题")).toBeTruthy();
    });

    const statusSelect = screen.getByTestId("problem-bank-attempt-status-select");
    fireEvent.change(statusSelect, { target: { value: "wrong_ever" } });

    await waitFor(() => {
      expect(screen.getByText("访客曾答错题")).toBeTruthy();
      expect(screen.queryByText("访客已答对题")).toBeNull();
      expect(screen.queryByText("访客未答题")).toBeNull();
    });

    fireEvent.change(statusSelect, { target: { value: "unanswered" } });
    await waitFor(() => {
      expect(screen.getByText("访客未答题")).toBeTruthy();
      expect(screen.queryByText("访客曾答错题")).toBeNull();
    });
  });
});
