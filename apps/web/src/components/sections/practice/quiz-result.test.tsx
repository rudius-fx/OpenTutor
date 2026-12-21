import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QuizResult } from "./quiz-result";

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

vi.mock("@/components/shared/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <span>{content}</span>,
}));

describe("QuizResult structured grading checkpoints", () => {
  it("renders score badge and judge_points checklist when judge_points is present", () => {
    render(
      <QuizResult
        result={{
          is_correct: true,
          correct_answer: "f'(x)=2x，代入 x=3 得 6",
          explanation: "由幂函数求导法则可得。",
          grading_feedback: "步骤完整",
          result_score: 0.8,
          quality_score: 0.85,
          judge_mode: "rubric_llm",
          judge_points: [
            { id: "p1", label: "公式正确", hit: true, note: "写出 f'(x)=2x" },
            { id: "p2", label: "化简最终结果", hit: false, note: "未化简" },
          ],
        }}
      />,
    );

    expect(screen.getByTestId("quiz-score-badge")).toHaveTextContent("quiz.scoreLabel 80%");
    const checklist = screen.getByTestId("quiz-judge-points");
    expect(checklist).toHaveTextContent("quiz.judgePointsTitle");
    expect(checklist).toHaveTextContent("公式正确");
    expect(checklist).toHaveTextContent("写出 f'(x)=2x");
    expect(checklist).toHaveTextContent("化简最终结果");
    expect(checklist).toHaveTextContent("未化简");
  });

  it("does not render score badge or checklist for objective questions without judge_points", () => {
    render(
      <QuizResult
        result={{
          is_correct: true,
          correct_answer: "A",
          explanation: "基础选择题",
          result_score: 1.0,
          judge_mode: "deterministic",
          judge_points: null,
        }}
      />,
    );

    expect(screen.queryByTestId("quiz-score-badge")).toBeNull();
    expect(screen.queryByTestId("quiz-judge-points")).toBeNull();
  });

  it("does not uppercase short LaTeX answers containing backslashes into a choice badge", () => {
    render(
      <QuizResult
        result={{
          is_correct: false,
          correct_answer: "\\(x^2\\)",
          explanation: null,
          result_score: 0,
          judge_mode: "deterministic",
          judge_points: null,
        }}
      />,
    );

    const refBox = screen.getByTestId("quiz-reference-answer");
    expect(refBox).toHaveTextContent("\\(x^2\\)");
    expect(screen.queryByText("\\(X^2\\)")).toBeNull();
  });
});
