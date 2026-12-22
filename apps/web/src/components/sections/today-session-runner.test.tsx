import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  applyProblemSrsAction,
  generateProblemExplanation,
  reviewFlashcard,
  submitAnswer,
} from "@/lib/api/practice";
import type { TodayQueueCardItem, TodayQueueCardPayload, TodayQueueProblem } from "@/lib/api/today";
import { TodaySessionRunner } from "./today-session-runner";

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/lib/api/practice", () => ({
  submitAnswer: vi.fn(),
  reviewFlashcard: vi.fn(),
  applyProblemSrsAction: vi.fn(),
  generateProblemExplanation: vi.fn(),
}));

const mockSubmitAnswer = vi.mocked(submitAnswer);
const mockReviewFlashcard = vi.mocked(reviewFlashcard);
const mockApplyProblemSrsAction = vi.mocked(applyProblemSrsAction);
const mockGenerateProblemExplanation = vi.mocked(generateProblemExplanation);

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
      expect(mockSubmitAnswer).toHaveBeenCalledWith("p1", "A", expect.any(Number), undefined, {
        context: "course",
        courseId: "c1",
      });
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

    // 3. 历史 free_response 已归并为解答题（multiline 输入），可跳过进入完成页
    expect(await screen.findByText("Prove the mean value theorem.")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("today.runner.answerPlaceholder")).toBeInTheDocument();
    fireEvent.click(screen.getByText("today.runner.skip"));
    expect(await screen.findByTestId("today-runner-complete")).toBeInTheDocument();

    fireEvent.click(screen.getByText("today.runner.backToQueue"));
    expect(onCompleted).toHaveBeenCalledTimes(1);
  });

  it("exposes Easy and Suspend before submit, and only Suspend after submit", async () => {
    mockApplyProblemSrsAction
      .mockResolvedValueOnce({
        problem_id: "p1",
        action: "easy",
        review_suspended: false,
        skipped_same_day: false,
        next_review_at: "2026-12-20T00:00:00Z",
        fsrs_stability: 10.5,
        fsrs_state: "review",
      })
      .mockResolvedValueOnce({
        problem_id: "p3",
        action: "suspend",
        review_suspended: true,
        skipped_same_day: false,
        next_review_at: null,
        fsrs_stability: null,
        fsrs_state: null,
      });
    mockSubmitAnswer.mockResolvedValueOnce({
      is_correct: true,
      correct_answer: "A",
      explanation: null,
    });
    mockGenerateProblemExplanation.mockResolvedValueOnce({
      problem_id: "p3",
      explanation: "On-demand explanation",
      cached: false,
      source: "ai_cached",
    });

    const secondProblem: TodayQueueProblem = {
      ...mcProblem,
      problem_id: "p3",
      question: "Second question",
    };

    render(
      <TodaySessionRunner
        items={[mcProblem, secondProblem]}
        cards={[]}
        startIndex={0}
        onExit={vi.fn()}
        onCompleted={vi.fn()}
      />,
    );

    // 作答前同时展示太简单与暂停复习，点击太简单直接推进到下一题
    expect(screen.getByTestId("today-runner-easy-btn")).toBeInTheDocument();
    expect(screen.getByTestId("today-runner-suspend-btn")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("today-runner-easy-btn"));

    await waitFor(() => {
      expect(mockApplyProblemSrsAction).toHaveBeenCalledWith("p1", "easy", {
        context: "course",
        courseId: "c1",
      });
    });
    expect(await screen.findByText("Second question")).toBeInTheDocument();

    // 提交答案后，不再展示 Easy（规避 FSRS-5 同日复习），仅保留暂停复习与按需生成解析
    fireEvent.click(screen.getByTestId("quiz-option-A"));
    await waitFor(() => {
      expect(mockSubmitAnswer).toHaveBeenCalledWith("p3", "A", expect.any(Number), undefined, {
        context: "course",
        courseId: "c1",
      });
    });
    expect(screen.queryByTestId("today-runner-easy-btn")).not.toBeInTheDocument();
    expect(screen.getByTestId("today-runner-suspend-btn")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("today-runner-suspend-btn"));
    await waitFor(() => {
      expect(mockApplyProblemSrsAction).toHaveBeenCalledWith("p3", "suspend", {
        context: "course",
        courseId: "c1",
      });
    });
    expect(await screen.findByTestId("today-runner-complete")).toBeInTheDocument();
  });
});
