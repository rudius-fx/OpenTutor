import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { getProblemCode, submitAnswer, type QuestionBankItem } from "@/lib/api";
import { BankPracticeRunner } from "./bank-practice-runner";

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
  useTF: () => (key: string) => key,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("@/lib/api", () => ({
  submitAnswer: vi.fn(),
  getProblemCode: vi.fn(),
  applyProblemSrsAction: vi.fn(),
  generateProblemExplanation: vi.fn(),
  listProblemSets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  transferProblems: vi.fn(),
  createProblemSet: vi.fn(),
}));

const mockSubmitAnswer = vi.mocked(submitAnswer);

function makeItem(overrides: Partial<QuestionBankItem> & { id: string }): QuestionBankItem {
  return {
    course_id: "c1",
    content_node_id: null,
    chapter_title: "Ch1",
    question_type: "mc",
    question: "Sample question?",
    options: { A: "Alpha", B: "Beta" },
    difficulty_layer: 1,
    knowledge_points: ["Pointers"],
    source: "imported",
    source_category: "imported",
    source_priority: "exercise",
    source_label: "Homework",
    source_weight: 1,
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

describe("BankPracticeRunner", () => {
  beforeEach(() => {
    mockSubmitAnswer.mockReset();
  });

  it("supports mc, select_all, fill_blank and retries wrong items with cleared cache", async () => {
    const items: QuestionBankItem[] = [
      makeItem({ id: "p1", question_type: "mc", question: "MC Q1", options: { A: "Yes", B: "No" } }),
      makeItem({
        id: "p2",
        question_type: "select_all",
        question: "Multi Q2",
        options: { A: "One", B: "Two", C: "Three" },
      }),
      makeItem({
        id: "p3",
        question_type: "fill_blank",
        question: "Fill Q3 ____",
        options: null,
      }),
    ];

    mockSubmitAnswer
      .mockResolvedValueOnce({ is_correct: false, correct_answer: "A", explanation: "A is right" })
      .mockResolvedValueOnce({ is_correct: true, correct_answer: "A,C", explanation: "AC" })
      .mockResolvedValueOnce({ is_correct: true, correct_answer: "struct", explanation: "struct" })
      .mockResolvedValueOnce({ is_correct: true, correct_answer: "A", explanation: "A is right" });

    render(
      <BankPracticeRunner
        items={items}
        onExit={vi.fn()}
        onReconfigure={vi.fn()}
      />,
    );

    // Q1: answer wrong (B)
    fireEvent.click(screen.getByTestId("quiz-option-B"));
    await waitFor(() => expect(mockSubmitAnswer).toHaveBeenCalledWith("p1", "B", expect.any(Number)));
    await waitFor(() => expect(screen.getByText("bank.practice.nextQuestion")).not.toBeDisabled());

    // Next -> Q2 (select_all)
    fireEvent.click(screen.getByText("bank.practice.nextQuestion"));
    fireEvent.click(screen.getByTestId("quiz-option-C"));
    fireEvent.click(screen.getByTestId("quiz-option-A"));
    fireEvent.click(screen.getByText("bank.practice.submitAnswer"));
    await waitFor(() => expect(mockSubmitAnswer).toHaveBeenCalledWith("p2", "A,C", expect.any(Number)));
    await waitFor(() => expect(screen.getByText("bank.practice.nextQuestion")).not.toBeDisabled());

    // Next -> Q3 (fill_blank)
    fireEvent.click(screen.getByText("bank.practice.nextQuestion"));
    const input = screen.getByPlaceholderText("bank.practice.textPlaceholder");
    fireEvent.change(input, { target: { value: "struct" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(mockSubmitAnswer).toHaveBeenCalledWith("p3", "struct", expect.any(Number)));
    await waitFor(() => expect(screen.getByText("bank.practice.viewSummary")).not.toBeDisabled());

    // Summary -> Retry wrong (1 item: p1)
    fireEvent.click(screen.getByText("bank.practice.viewSummary"));
    expect(screen.getByTestId("bank-practice-summary")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("bank-practice-retry-wrong"));
    expect(screen.getByText("MC Q1")).toBeInTheDocument();

    // Retry p1 with correct option A (must not be locked by previous round cache)
    fireEvent.click(screen.getByTestId("quiz-option-A"));
    await waitFor(() => expect(mockSubmitAnswer).toHaveBeenLastCalledWith("p1", "A", expect.any(Number)));
  });

  it("renders tf with fallback options and matching with reference options + text input", () => {
    const items: QuestionBankItem[] = [
      makeItem({ id: "p-tf", question_type: "tf", question: "TF Q", options: null }),
      makeItem({
        id: "p-match",
        question_type: "matching",
        question: "Match Q",
        options: { A: "Item A", B: "Item B" },
      }),
    ];

    render(
      <BankPracticeRunner
        items={items}
        onExit={vi.fn()}
        onReconfigure={vi.fn()}
      />,
    );

    expect(screen.getByTestId("quiz-option-True")).toBeInTheDocument();
    expect(screen.getByTestId("quiz-option-False")).toBeInTheDocument();

    fireEvent.click(screen.getByText("bank.practice.nextQuestion"));
    expect(screen.getByText("Item A")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("bank.practice.textPlaceholder")).toBeInTheDocument();
  });

  it("hides SRS actions and AI explanation generator in guest mode", async () => {
    const items: QuestionBankItem[] = [
      makeItem({ id: "p-guest", question_type: "mc", question: "Guest Q", options: { A: "Yes", B: "No" } }),
    ];
    mockSubmitAnswer.mockResolvedValueOnce({
      is_correct: true,
      correct_answer: "A",
      explanation: null,
    });

    render(
      <BankPracticeRunner
        items={items}
        isGuest
        aiActionsEnabled={false}
        onExit={vi.fn()}
        onReconfigure={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId("quiz-option-A"));
    await waitFor(() => expect(mockSubmitAnswer).toHaveBeenCalledWith("p-guest", "A", expect.any(Number)));

    expect(screen.queryByTestId("quiz-generate-explanation-btn")).not.toBeInTheDocument();
    expect(screen.queryByText("today.runner.easyAction")).not.toBeInTheDocument();
    expect(screen.queryByText("today.runner.suspendAction")).not.toBeInTheDocument();
  });

  it("renders LocalCodingToolbar for coding items in owner mode and hides it for guests", async () => {
    const codingItem = makeItem({
      id: "code-bank-1",
      question_type: "coding",
      question: "SELECT * FROM students;",
      options: null,
    });
    vi.mocked(getProblemCode).mockResolvedValueOnce({
      problem_id: "code-bank-1",
      code: "CD-BANK01",
    });
    mockSubmitAnswer.mockResolvedValueOnce({
      is_correct: true,
      correct_answer: "SELECT * FROM students;",
      explanation: null,
      result_score: 1,
      quality_score: 1,
      judge_mode: "local_execution",
    });

    const { rerender } = render(
      <BankPracticeRunner
        items={[codingItem]}
        isGuest
        onExit={vi.fn()}
        onReconfigure={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("quiz-local-coding-bar")).not.toBeInTheDocument();

    rerender(
      <BankPracticeRunner
        items={[codingItem]}
        isGuest={false}
        onExit={vi.fn()}
        onReconfigure={vi.fn()}
      />,
    );
    expect(screen.getByTestId("quiz-local-coding-bar")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("quiz-copy-problem-code-btn"));
    expect(await screen.findByTestId("quiz-problem-code-badge")).toHaveTextContent("otp do CD-BANK01");

    fireEvent.change(screen.getByPlaceholderText("bank.practice.textPlaceholder"), {
      target: { value: "SELECT * FROM students;" },
    });
    fireEvent.click(screen.getByTestId("quiz-toggle-paste-evidence-btn"));
    fireEvent.change(screen.getByTestId("quiz-evidence-passed-input"), { target: { value: "2" } });
    fireEvent.change(screen.getByTestId("quiz-evidence-total-input"), { target: { value: "2" } });
    fireEvent.click(screen.getByTestId("quiz-submit-with-evidence-btn"));

    await waitFor(() =>
      expect(mockSubmitAnswer).toHaveBeenCalledWith(
        "code-bank-1",
        "SELECT * FROM students;",
        expect.any(Number),
        undefined,
        {
          executionEvidence: {
            source: "web_paste",
            runner: "manual",
            passed: 2,
            total: 2,
            exit_code: 0,
            stdout: undefined,
          },
        },
      ),
    );
  });
});
