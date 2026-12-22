"use client";

/**
 * 今日队列原地连刷器：跨课程按顺序连续复习题目与闪卡，免去来回跳转。
 *
 * - 与 TodayQueueSection 共用同一份 `items` 数组与起始下标，杜绝索引错位；
 * - 全题型兜底（含 free_response 提示与任意异常可跳过），永不死锁；
 * - 闪卡自挂 1–4 / 左右方向键快捷键，并通过 reviewFlashcard 顶层透传 batch_id/card_index 真实落盘。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeConfig } from "@/lib/question-types";
import {
  applyProblemSrsAction,
  generateProblemExplanation,
  reviewFlashcard,
  submitAnswer,
  type AnswerResult,
  type ExecutionEvidencePayload,
} from "@/lib/api/practice";
import type {
  TodayQueueCardItem,
  TodayQueueCardPayload,
  TodayQueueItem,
  TodayQueueProblem,
} from "@/lib/api/today";
import { LocalCodingToolbar } from "./practice/local-coding-toolbar";
import { QuestionInputRenderer } from "./practice/question-input-renderer";
import { QuizResult } from "./practice/quiz-result";
import { FlashcardCard } from "./practice/flashcard-card";
import { useProblemActions } from "./practice/use-problem-actions";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";

interface TodaySessionRunnerProps {
  items: TodayQueueItem[];
  cards: TodayQueueCardPayload[];
  startIndex: number;
  onExit: () => void;
  onCompleted: () => void;
}

export function TodaySessionRunner({
  items,
  cards,
  startIndex,
  onExit,
  onCompleted,
}: TodaySessionRunnerProps) {
  const t = useT();
  const router = useRouter();

  const safeStart = Math.max(0, Math.min(startIndex, Math.max(0, items.length - 1)));
  const [index, setIndex] = useState(safeStart);
  const [finished, setFinished] = useState(items.length === 0);
  const [stats, setStats] = useState({ completed: 0, correct: 0, skipped: 0 });

  // 题目作答状态
  const [selectedOption, setSelectedOption] = useState<string | null>(null);
  const [selectedOptions, setSelectedOptions] = useState<string[]>([]);
  const [answerInput, setAnswerInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [result, setResult] = useState<AnswerResult | null>(null);
  const startTimeRef = useRef<number>(Date.now());
  const {
    srsActing: srsActionLoading,
    generatingExplanation,
    runSrsAction,
    runGenerateExplanation,
  } = useProblemActions({
    applySrsActionFn: applyProblemSrsAction,
    generateExplanationFn: generateProblemExplanation,
  });

  // 闪卡翻转与报错状态
  const [flipped, setFlipped] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  const cardLookup = useMemo(() => {
    const map = new Map<string, TodayQueueCardPayload>();
    for (const c of cards) {
      map.set(`${c.batch_id}:${c.card_index}`, c);
    }
    return map;
  }, [cards]);

  const currentItem: TodayQueueItem | null = !finished ? (items[index] ?? null) : null;

  useEffect(() => {
    setSelectedOption(null);
    setSelectedOptions([]);
    setAnswerInput("");
    setSubmitting(false);
    setSubmitError(null);
    setResult(null);
    setFlipped(false);
    setReviewError(null);
    startTimeRef.current = Date.now();
  }, [index]);

  const advance = useCallback(
    (delta?: { completed?: number; correct?: number; skipped?: number }) => {
      if (delta) {
        setStats((prev) => ({
          completed: prev.completed + (delta.completed ?? 0),
          correct: prev.correct + (delta.correct ?? 0),
          skipped: prev.skipped + (delta.skipped ?? 0),
        }));
      }
      if (index + 1 >= items.length) {
        setFinished(true);
      } else {
        setIndex((i) => i + 1);
      }
    },
    [index, items.length],
  );

  const handleSubmitAnswer = useCallback(
    async (answer: string, executionEvidence?: ExecutionEvidencePayload): Promise<boolean> => {
      if (!currentItem || currentItem.kind !== "problem" || submitting || result) return false;
      setSubmitting(true);
      setSubmitError(null);
      try {
        const elapsed = Date.now() - startTimeRef.current;
        const isStandaloneSet =
          currentItem.source_type === "problem_set" || (!currentItem.course_id && Boolean(currentItem.problem_set_id));
        const submitOpts =
          executionEvidence || isStandaloneSet || currentItem.course_id
            ? {
                ...(executionEvidence ? { executionEvidence } : {}),
                ...(isStandaloneSet
                  ? {
                      context: "problem_set" as const,
                      problemSetId: currentItem.problem_set_id ?? undefined,
                    }
                  : currentItem.course_id
                    ? {
                        context: "course" as const,
                        courseId: currentItem.course_id,
                      }
                    : {}),
              }
            : undefined;
        const res = submitOpts
          ? await submitAnswer(currentItem.problem_id, answer, elapsed, undefined, submitOpts)
          : await submitAnswer(currentItem.problem_id, answer, elapsed);
        setResult(res);
        return true;
      } catch (err) {
        setSelectedOption(null);
        setSubmitError(err instanceof Error ? err.message : t("quiz.submitFailed"));
        return false;
      } finally {
        setSubmitting(false);
      }
    },
    [currentItem, result, submitting, t],
  );

  const handleProblemSrsAction = useCallback(
    async (action: "easy" | "suspend") => {
      if (!currentItem || currentItem.kind !== "problem" || submitting || srsActionLoading) return;
      const isStandaloneSet =
        currentItem.source_type === "problem_set" || (!currentItem.course_id && Boolean(currentItem.problem_set_id));
      const res = isStandaloneSet
        ? await runSrsAction(currentItem.problem_id, action, {
            context: "problem_set",
            problemSetId: currentItem.problem_set_id ?? undefined,
          })
        : currentItem.course_id
          ? await runSrsAction(currentItem.problem_id, action, {
              context: "course",
              courseId: currentItem.course_id,
            })
          : await runSrsAction(currentItem.problem_id, action);
      if (!res) return;
      if (action === "easy") {
        advance({ completed: 1, correct: 1 });
      } else {
        advance({ skipped: 1 });
      }
    },
    [advance, currentItem, runSrsAction, srsActionLoading, submitting],
  );

  const handleGenerateExplanation = useCallback(async () => {
    if (!currentItem || currentItem.kind !== "problem" || generatingExplanation) return;
    const res = await runGenerateExplanation(currentItem.problem_id, false);
    if (!res) return;
    setResult((prev) =>
      prev
        ? {
            ...prev,
            explanation: res.explanation,
            explanation_cached: res.cached,
          }
        : prev,
    );
    toast.success(t("quiz.explanationGenerated"));
  }, [currentItem, generatingExplanation, runGenerateExplanation, t]);

  const handleOptionClick = useCallback(
    (key: string) => {
      if (!currentItem || currentItem.kind !== "problem" || submitting || result) return;
      if (currentItem.question_type === "select_all") {
        setSelectedOptions((prev) =>
          prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
        );
        return;
      }
      setSelectedOption(key);
      void handleSubmitAnswer(key);
    },
    [currentItem, handleSubmitAnswer, result, submitting],
  );

  const handleCardRate = useCallback(
    async (rating: number) => {
      if (!currentItem || currentItem.kind !== "card" || submitting) return;
      const rawCard = cardLookup.get(`${currentItem.batch_id}:${currentItem.card_index}`);
      if (!rawCard) {
        setReviewError(t("today.runner.cardMissing"));
        return;
      }
      setSubmitting(true);
      setReviewError(null);
      try {
        await reviewFlashcard(rawCard, rating, {
          batchId: currentItem.batch_id,
          cardIndex: currentItem.card_index,
        });
        advance({ completed: 1 });
      } catch (err) {
        setReviewError(err instanceof Error ? err.message : t("flashcard.reviewFailed"));
      } finally {
        setSubmitting(false);
      }
    },
    [advance, cardLookup, currentItem, submitting, t],
  );

  // 闪卡快捷键（1–4 评分，左右方向键快速评 Again/Good）
  useEffect(() => {
    if (!currentItem || currentItem.kind !== "card") return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLSelectElement
      ) {
        return;
      }
      if (!flipped || submitting) return;
      const digit = parseInt(e.key, 10);
      if (digit >= 1 && digit <= 4) {
        e.preventDefault();
        void handleCardRate(digit);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        void handleCardRate(1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        void handleCardRate(3);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [currentItem, flipped, handleCardRate, submitting]);

  const openInCoursePage = useCallback(
    (item: TodayQueueItem) => {
      if (item.kind === "card") {
        if (item.course_id) {
          router.push(`/course/${item.course_id}/practice?tab=flashcards`);
        }
      } else if (item.source_type === "problem_set" || (!item.course_id && item.problem_set_id)) {
        if (item.problem_set_id) {
          router.push(`/sets/${item.problem_set_id}`);
        }
      } else if (item.course_id) {
        router.push(
          `/course/${item.course_id}/practice?tab=quiz&problemId=${encodeURIComponent(item.problem_id)}`,
        );
      }
    },
    [router],
  );

  if (finished || !currentItem) {
    return (
      <div
        data-testid="today-runner-complete"
        className="flex flex-col items-center gap-3 rounded-xl border border-border bg-muted/20 px-5 py-8 text-center"
      >
        <h3 className="text-base font-semibold text-foreground">
          {t("today.runner.doneTitle")}
        </h3>
        <p className="text-sm text-muted-foreground">
          {t("today.runner.doneSummary")
            .replace("{completed}", String(stats.completed))
            .replace("{skipped}", String(stats.skipped))}
        </p>
        <Button size="sm" onClick={onCompleted}>
          {t("today.runner.backToQueue")}
        </Button>
      </div>
    );
  }

  const isCard = currentItem.kind === "card";

  return (
    <div data-testid="today-session-runner" className="flex flex-col gap-4">
      {/* 顶部进度与课程入口 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-3">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span className="rounded-full bg-muted px-2.5 py-0.5 font-medium text-foreground tabular-nums">
            {index + 1} / {items.length}
          </span>
          <span className="font-medium text-foreground">{currentItem.course_name}</span>
          {isCard && (
            <span className="rounded-full bg-info-muted px-1.5 py-0.5 text-[10px] font-medium text-info">
              {t("today.kind.card")}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => openInCoursePage(currentItem)}
            className="text-xs text-muted-foreground hover:text-foreground underline-offset-2 hover:underline"
          >
            {t("today.runner.openInCourse")}
          </button>
          <Button variant="outline" size="sm" onClick={onExit}>
            {t("today.runner.exit")}
          </Button>
        </div>
      </div>

      {/* 主体：闪卡 或 题目 */}
      {isCard ? (
        <CardStep
          item={currentItem}
          rawCard={cardLookup.get(`${currentItem.batch_id}:${currentItem.card_index}`) ?? null}
          flipped={flipped}
          submitting={submitting}
          reviewError={reviewError}
          onFlip={() => {
            if (!submitting) setFlipped((v) => !v);
          }}
          onRate={(rating) => void handleCardRate(rating)}
          onSkip={() => advance({ skipped: 1 })}
          t={t}
        />
      ) : (
        <ProblemStep
          item={currentItem}
          selectedOption={selectedOption}
          selectedOptions={selectedOptions}
          answerInput={answerInput}
          onAnswerInputChange={setAnswerInput}
          submitting={submitting}
          srsActionLoading={srsActionLoading}
          generatingExplanation={generatingExplanation}
          submitError={submitError}
          result={result}
          onOptionClick={handleOptionClick}
          onSubmitSelectAll={() => {
            if (selectedOptions.length > 0) {
              void handleSubmitAnswer(selectedOptions.join(","));
            }
          }}
          onSubmitText={() => {
            if (answerInput.trim()) {
              void handleSubmitAnswer(answerInput.trim());
            }
          }}
          onSubmitWithEvidence={(ans, evidence) => handleSubmitAnswer(ans, evidence)}
          onNext={() =>
            advance({
              completed: 1,
              correct: result?.is_correct ? 1 : 0,
            })
          }
          onSkip={() => advance({ skipped: 1 })}
          onEasy={() => void handleProblemSrsAction("easy")}
          onSuspend={() => void handleProblemSrsAction("suspend")}
          onGenerateExplanation={() => void handleGenerateExplanation()}
          onOpenCourse={() => openInCoursePage(currentItem)}
          t={t}
        />
      )}
    </div>
  );
}

function CardStep({
  item,
  rawCard,
  flipped,
  submitting,
  reviewError,
  onFlip,
  onRate,
  onSkip,
  t,
}: {
  item: TodayQueueCardItem;
  rawCard: TodayQueueCardPayload | null;
  flipped: boolean;
  submitting: boolean;
  reviewError: string | null;
  onFlip: () => void;
  onRate: (rating: number) => void;
  onSkip: () => void;
  t: (key: string) => string;
}) {
  if (!rawCard) {
    return (
      <div className="flex flex-col items-center gap-3 py-6 text-center">
        <MarkdownRenderer
          content={item.question}
          compact
          className="text-sm font-medium text-foreground"
        />
        <p className="text-xs text-muted-foreground">{t("today.runner.cardMissing")}</p>
        <Button variant="outline" size="sm" onClick={onSkip}>
          {t("today.runner.skip")}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-4 py-2">
      <FlashcardCard
        card={rawCard}
        flipped={flipped}
        submitting={submitting}
        reviewError={reviewError}
        onFlip={onFlip}
        onRate={onRate}
        t={t}
      />
      <div className="flex justify-end w-full">
        <Button variant="ghost" size="sm" onClick={onSkip} disabled={submitting}>
          {t("today.runner.skip")}
        </Button>
      </div>
    </div>
  );
}

function ProblemStep({
  item,
  selectedOption,
  selectedOptions,
  answerInput,
  onAnswerInputChange,
  submitting,
  srsActionLoading,
  generatingExplanation,
  submitError,
  result,
  onOptionClick,
  onSubmitSelectAll,
  onSubmitText,
  onSubmitWithEvidence,
  onNext,
  onSkip,
  onEasy,
  onSuspend,
  onGenerateExplanation,
  onOpenCourse,
  t,
}: {
  item: TodayQueueProblem;
  selectedOption: string | null;
  selectedOptions: string[];
  answerInput: string;
  onAnswerInputChange: (v: string) => void;
  submitting: boolean;
  srsActionLoading: boolean;
  generatingExplanation: boolean;
  submitError: string | null;
  result: AnswerResult | null;
  onOptionClick: (key: string) => void;
  onSubmitSelectAll: () => void;
  onSubmitText: () => void;
  onSubmitWithEvidence: (answer: string, evidence: ExecutionEvidencePayload) => Promise<boolean>;
  onNext: () => void;
  onSkip: () => void;
  onEasy: () => void;
  onSuspend: () => void;
  onGenerateExplanation: () => void;
  onOpenCourse: () => void;
  t: (key: string) => string;
}) {
  const cfg = getQuestionTypeConfig(item.question_type);
  const isCoding = cfg.canonical === "coding";

  return (
    <div className="flex flex-col gap-4">
      <div id="quiz-question-text" className="text-sm font-medium text-foreground leading-relaxed">
        <MarkdownRenderer content={item.question} compact />
      </div>

      {isCoding ? (
        <LocalCodingToolbar
          problemId={item.problem_id}
          initialCode={null}
          answerText={answerInput}
          locked={Boolean(result)}
          submitting={submitting}
          onSubmitWithEvidence={onSubmitWithEvidence}
        />
      ) : null}

      <QuestionInputRenderer
        questionType={item.question_type}
        options={item.options}
        singleValue={selectedOption}
        multiValue={selectedOptions}
        textValue={answerInput}
        result={result}
        submitting={submitting}
        locked={Boolean(result)}
        textPlaceholder={t("today.runner.answerPlaceholder")}
        submitLabel={t("today.runner.submit")}
        fallbackMode="multiline"
        onSingleSubmit={onOptionClick}
        onMultiToggle={onOptionClick}
        onMultiSubmit={onSubmitSelectAll}
        onTextChange={onAnswerInputChange}
        onTextSubmit={onSubmitText}
        renderFreeResponse={() => (
          <div className="rounded-xl border border-border bg-muted/30 p-4 space-y-2">
            <p className="text-xs text-muted-foreground">{t("today.runner.unsupportedType")}</p>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" onClick={onOpenCourse}>
                {t("today.runner.openInCourse")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={srsActionLoading}
                data-testid="today-runner-easy-btn"
                onClick={onEasy}
              >
                {t("today.runner.easyAction")}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                disabled={srsActionLoading}
                data-testid="today-runner-suspend-btn"
                onClick={onSuspend}
              >
                {t("today.runner.suspendAction")}
              </Button>
              <Button size="sm" onClick={onSkip} disabled={srsActionLoading}>
                {t("today.runner.skip")}
              </Button>
            </div>
          </div>
        )}
      />

      {submitError && (
        <p role="alert" className="text-xs text-destructive">
          {submitError}
        </p>
      )}

      {result && (
        <QuizResult
          result={result}
          aiActionsEnabled={true}
          generatingExplanation={generatingExplanation}
          onGenerateExplanation={onGenerateExplanation}
        />
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          {!result ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <Button variant="ghost" size="sm" onClick={onSkip} disabled={submitting || srsActionLoading}>
                {t("today.runner.skip")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={onEasy}
                disabled={submitting || srsActionLoading}
                data-testid="today-runner-easy-btn"
              >
                {t("today.runner.easyAction")}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={onSuspend}
                disabled={submitting || srsActionLoading}
                data-testid="today-runner-suspend-btn"
              >
                {t("today.runner.suspendAction")}
              </Button>
            </div>
          ) : (
            <Button
              variant="ghost"
              size="sm"
              onClick={onSuspend}
              disabled={srsActionLoading}
              data-testid="today-runner-suspend-btn"
            >
              {t("today.runner.suspendAction")}
            </Button>
          )}
          {result && (
            <Button size="sm" onClick={onNext} disabled={srsActionLoading}>
              {t("today.runner.next")}
            </Button>
          )}
        </div>
    </div>
  );
}
