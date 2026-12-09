import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { reviewFlashcard, submitAnswer } from "@/lib/api/practice";
import type { TodayQueueCardItem, TodayQueueCardPayload, TodayQueueProblem } from "@/lib/api/today";
import { TodaySessionRunner } from "./today-session-runner";

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/lib/api/practice", () => ({
  submitAnswer: vi.fn(),
  reviewFlashcard: vi.fn(),
}));

const mockSubmitAnswer = vi.mocked(submitAnswer);
const mockReviewFlashcard = vi.mocked(reviewFlashcard);

const mcProblem: TodayQueueProblem = {
  kind: "problem",
  problem_id: "p1",
  course_id: "c1",
  course_name: "408 OS",
  content_node_id: null,
  question_type: "mc",
  question: "Which algorithm suffers from Belady's anomaly?",
  options: { A: "FIFO", B: "LRU" },
  knowledge_points: [],
  fsrs_state: "review",
  fsrs_stability: 1,
  fsrs_difficulty: 5,
  due_at: "2026-12-09T00:00:00Z",
  last_reviewed_at: null,
  overdue: false,
  overdue_days: 0,
  accuracy: null,
  est_seconds: 45,
  sprint: false,
  days_to_exam: null,
  fsrs_reps: 1,
  fsrs_lapses: 0,
  total_reviews: 1,
  total_correct: 0,
};

const cardItem: TodayQueueCardItem = {
  kind: "card",
  card_key: "batch-1:0",
  batch_id: "batch-1",
  card_index: 0,
  course_id: "c1",
  course_name: "408 OS",
  question_type: "flashcard",
  question: "What is thrashing?",
  knowledge_points: [],
  fsrs_state: "new",
  fsrs_stability: 0,
  fsrs_difficulty: 0,
  due_at: null,
  overdue: false,
  overdue_days: 0,
  accuracy: null,
  est_seconds: 25,
  sprint: false,
  days_to_exam: null,
  new: true,
};

const rawCard: TodayQueueCardPayload = {
  id: "card-1",
  front: "What is thrashing?",
  back: "Excessive paging activity.",
  difficulty: "medium",
  batch_id: "batch-1",
  card_index: 0,
  course_id: "c1",
  fsrs: {
    difficulty: 5,
    stability: 0,
    reps: 0,
    lapses: 0,
    state: "new",
    due: null,
  },
};

const freeRespProblem: TodayQueueProblem = {
  ...mcProblem,
  problem_id: "p2",
  question_type: "free_response",
  question: "Prove the mean value theorem.",
  options: null,
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe("TodaySessionRunner", () => {
  it("runs problem submission, flashcard keyboard rating with batch_id/card_index, and skips free_response", async () => {
    mockSubmitAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: "A",
      explanation: "FIFO can have more page faults with more frames.",
    });
    mockReviewFlashcard.mockResolvedValue({
      card: rawCard,
      next_review: "2026-12-10T00:00:00Z",
    });
    const onExit = vi.fn();
    const onCompleted = vi.fn();

    render(
      <TodaySessionRunner
        items={[mcProblem, cardItem, freeRespProblem]}
        cards={[rawCard]}
        startIndex={0}
        onExit={onExit}
        onCompleted={onCompleted}
      />,
    );

    // 1. 选择题提交并进入下一条
    fireEvent.click(screen.getByTestId("quiz-option-A"));
    await waitFor(() => {
      expect(mockSubmitAnswer).toHaveBeenCalledWith("p1", "A", expect.any(Number));
    });
    expect(await screen.findByText(/FIFO can have more page faults/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("today.runner.next"));

    // 2. 闪卡翻转并用快捷键 3 评分（校验透传 batchId 与 cardIndex）
    expect(await screen.findByText("What is thrashing?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "flashcard.ariaQuestion" }));
    fireEvent.keyDown(document, { key: "3" });
    await waitFor(() => {
      expect(mockReviewFlashcard).toHaveBeenCalledWith(rawCard, 3, {
        batchId: "batch-1",
        cardIndex: 0,
      });
    });

    // 3. free_response 展示提示且可跳过进入完成页
    expect(await screen.findByText("today.runner.unsupportedType")).toBeInTheDocument();
    fireEvent.click(screen.getByText("today.runner.skip"));
    expect(await screen.findByTestId("today-runner-complete")).toBeInTheDocument();

    fireEvent.click(screen.getByText("today.runner.backToQueue"));
    expect(onCompleted).toHaveBeenCalledTimes(1);
  });
});
