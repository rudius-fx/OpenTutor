"use client";

import { CheckCircle2, Sparkles, XCircle } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import type { AnswerResult } from "@/lib/api";

interface QuizResultProps {
  result: AnswerResult;
  aiActionsEnabled?: boolean;
  generatingExplanation?: boolean;
  onGenerateExplanation?: () => void;
}

/** 只有简短选项/判断/单词答案适合塞进徽章转大写；长简答、代码与含反斜杠公式答案绝不强转大写。 */
function isShortChoiceBadgeAnswer(answer: string | null | undefined): boolean {
  const trimmed = (answer || "").trim();
  if (!trimmed || trimmed.length > 16) return false;
  return !/[\s`$\n\\]/.test(trimmed);
}

export function QuizResult({
  result,
  aiActionsEnabled = true,
  generatingExplanation = false,
  onGenerateExplanation,
}: QuizResultProps) {
  const t = useT();
  const isManual = result.judge_mode === "manual";
  const hasShortBadgeAnswer = isShortChoiceBadgeAnswer(result.correct_answer);
  const badgeText = isManual
    ? t("quiz.manualGradingBadge")
    : result.is_correct
      ? t("quiz.correct")
      : hasShortBadgeAnswer && result.correct_answer
        ? result.correct_answer.toUpperCase()
        : result.correct_answer
          ? t("quiz.incorrect")
          : t("quiz.answerRecorded");

  const showDetailedReference =
    (isManual && Boolean(result.correct_answer)) ||
    (!result.is_correct && Boolean(result.correct_answer) && !hasShortBadgeAnswer);

  const fallbackCopy = isManual
    ? result.correct_answer
      ? t("quiz.manualSelfCheckHint")
      : t("quiz.noReferenceAnswerHint")
    : result.is_correct
      ? t("quiz.answerRecorded")
      : result.correct_answer
        ? `${t("quiz.correctAnswerLabel")} ${hasShortBadgeAnswer ? result.correct_answer.toUpperCase() : result.correct_answer}`
        : t("quiz.feedbackUnavailable");

  const hasJudgePoints = Boolean(result.judge_points && result.judge_points.length > 0);
  const scorePercent =
    typeof result.result_score === "number" && Number.isFinite(result.result_score)
      ? Math.round(result.result_score * 100)
      : null;

  return (
    <>
      <div className="space-y-2 pt-1" aria-live="assertive">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant={isManual ? "secondary" : result.is_correct ? "default" : "destructive"}>
            {badgeText}
          </Badge>
          {hasJudgePoints && scorePercent !== null ? (
            <Badge variant="secondary" data-testid="quiz-score-badge">
              {t("quiz.scoreLabel")} {scorePercent}%
            </Badge>
          ) : null}
        </div>

        {hasJudgePoints && result.judge_points ? (
          <div
            className="rounded-xl border border-border/60 bg-muted/20 px-3 py-2 text-xs space-y-1.5"
            data-testid="quiz-judge-points"
          >
            <p className="font-medium text-foreground">{t("quiz.judgePointsTitle")}</p>
            <ul className="space-y-1">
              {result.judge_points.map((pt) => (
                <li key={pt.id} className="flex items-start gap-1.5 leading-relaxed">
                  {pt.hit ? (
                    <CheckCircle2 className="size-3.5 mt-0.5 shrink-0 text-green-600 dark:text-green-400" />
                  ) : (
                    <XCircle className="size-3.5 mt-0.5 shrink-0 text-destructive" />
                  )}
                  <div className="min-w-0 flex flex-wrap items-baseline gap-1">
                    <MarkdownRenderer
                      content={pt.label}
                      inline
                      className="font-medium text-foreground"
                    />
                    {pt.note ? (
                      <span className="inline-flex flex-wrap items-baseline gap-1 text-muted-foreground">
                        <span className="shrink-0">—</span>
                        <MarkdownRenderer content={pt.note} inline />
                      </span>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {result.grading_feedback ? (
          <div
            className={`rounded-xl border px-3 py-2 text-xs leading-relaxed ${
              result.is_correct
                ? "border-green-500/30 bg-green-500/5 text-foreground"
                : "border-destructive/30 bg-destructive/5 text-foreground"
            }`}
            data-testid="quiz-grading-feedback"
          >
            <span className="font-medium mr-1">{t("quiz.gradingFeedbackLabel")}</span>
            <MarkdownRenderer content={result.grading_feedback} inline />
          </div>
        ) : null}

        {showDetailedReference && result.correct_answer ? (
          <div
            className="rounded-xl border border-emerald-200/70 dark:border-emerald-900/50 border-l-2 border-l-emerald-500 bg-emerald-50/40 dark:bg-emerald-950/20 px-3.5 py-2.5 text-[13px] space-y-1.5"
            data-testid="quiz-reference-answer"
          >
            <p className="text-xs font-medium text-foreground">{t("quiz.correctAnswerLabel")}</p>
            <MarkdownRenderer
              content={result.correct_answer}
              compact
              className="text-foreground/90 leading-relaxed"
            />
          </div>
        ) : null}

        {result.explanation ? (
          <div className="rounded-xl border border-border/70 border-l-2 border-l-brand/50 bg-muted/20 px-3.5 py-2.5 text-[13px] text-foreground/90 leading-relaxed space-y-1.5">
            <p className="text-xs font-medium text-foreground">{t("quiz.explanation")}</p>
            <MarkdownRenderer content={result.explanation} compact />
          </div>
        ) : !showDetailedReference ? (
          <p className="text-xs text-muted-foreground leading-relaxed whitespace-pre-wrap">
            {fallbackCopy}
          </p>
        ) : null}

        {!result.explanation && onGenerateExplanation ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 text-xs mt-1"
            disabled={!aiActionsEnabled || generatingExplanation}
            data-testid="quiz-generate-explanation-btn"
            onClick={onGenerateExplanation}
          >
            <Sparkles className="size-3 mr-1" />
            {generatingExplanation ? t("quiz.generatingExplanation") : t("quiz.generateExplanation")}
          </Button>
        ) : null}
      </div>

      {result.prerequisite_gaps && result.prerequisite_gaps.length > 0 ? (
        <div className="rounded-2xl border border-warning/30 bg-warning-muted/20 p-3.5 space-y-2">
          <p className="text-xs font-semibold text-warning">
            {t("quiz.prerequisiteGaps") !== "quiz.prerequisiteGaps"
              ? t("quiz.prerequisiteGaps")
              : "Prerequisite gaps detected"}
          </p>
          <div className="space-y-1.5">
            {result.prerequisite_gaps.map((gap) => (
              <div key={gap.concept_id} className="flex items-center justify-between text-xs">
                <span className="text-foreground">{gap.concept}</span>
                <div className="flex items-center gap-2">
                  <div className="w-16 h-1.5 bg-muted rounded-full overflow-hidden">
                    <div
                      className="h-full bg-warning rounded-full"
                      style={{ width: `${Math.round(gap.mastery * 100)}%` }}
                    />
                  </div>
                  <span className="text-muted-foreground w-8 text-right">
                    {Math.round(gap.mastery * 100)}%
                  </span>
                </div>
              </div>
            ))}
          </div>
          <p className="text-[10px] text-muted-foreground">
            {t("quiz.prerequisiteHint") !== "quiz.prerequisiteHint"
              ? t("quiz.prerequisiteHint")
              : "Strengthen these foundational concepts to improve your understanding."}
          </p>
        </div>
      ) : null}
    </>
  );
}
