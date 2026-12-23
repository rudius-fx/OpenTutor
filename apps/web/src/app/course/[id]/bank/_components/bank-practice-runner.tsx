"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Grid2X2,
  Pause,
  Play,
  RotateCcw,
  SlidersHorizontal,
  Zap,
} from "lucide-react";
import {
  applyProblemSrsAction,
  generateProblemExplanation,
  submitAnswer,
  type AnswerResult,
  type ExecutionEvidencePayload,
  type QuestionBankItem,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";
import { recordGuestPracticeAttempt } from "@/lib/guest-local-store";
import { getQuestionTypeConfig, getQuestionTypeLabel } from "@/lib/question-types";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { LocalCodingToolbar } from "@/components/sections/practice/local-coding-toolbar";
import { QuestionInputRenderer } from "@/components/sections/practice/question-input-renderer";
import { QuizResult } from "@/components/sections/practice/quiz-result";
import { useProblemActions } from "@/components/sections/practice/use-problem-actions";
import { QuickCollectPopover } from "@/components/problem-bank";

interface BankPracticeRunnerProps {
  courseId?: string;
  problemSetId?: string;
  guestScopeKey?: string;
  items: QuestionBankItem[];
  isGuest?: boolean;
  aiActionsEnabled?: boolean;
  onExit: () => void;
  onReconfigure: () => void;
}

export function BankPracticeRunner({
  courseId,
  problemSetId,
  guestScopeKey,
  items: initialItems,
  isGuest = false,
  aiActionsEnabled = true,
  onExit,
  onReconfigure,
}: BankPracticeRunnerProps) {
  const t = useT();

  const [queue, setQueue] = useState<QuestionBankItem[]>(initialItems);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [showSummary, setShowSummary] = useState(false);
  const [showGrid, setShowGrid] = useState(false);

  // 按 problem.id 缓存已提交结果、已选答案与草稿，切换题号不丢状态
  const [resultsById, setResultsById] = useState<Record<string, AnswerResult>>({});
  const [answersById, setAnswersById] = useState<Record<string, string>>({});
  const [multiDraftById, setMultiDraftById] = useState<Record<string, string[]>>({});
  const [textDraftById, setTextDraftById] = useState<Record<string, string>>({});
  const [suspendedById, setSuspendedById] = useState<Record<string, boolean>>(() => {
    const map: Record<string, boolean> = {};
    for (const it of initialItems) {
      map[it.id] = Boolean(it.review_suspended);
    }
    return map;
  });

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const {
    srsActing,
    generatingExplanation: generatingExp,
    runSrsAction,
    runGenerateExplanation,
  } = useProblemActions({
    applySrsActionFn: applyProblemSrsAction,
    generateExplanationFn: generateProblemExplanation,
  });

  const startTimeRef = useRef<number>(Date.now());

  const currentItem = queue[currentIndex] ?? null;
  const currentResult = currentItem ? (resultsById[currentItem.id] ?? null) : null;
  const currentAnswer = currentItem ? (answersById[currentItem.id] ?? "") : "";
  const currentMultiDraft = currentItem ? (multiDraftById[currentItem.id] ?? []) : [];
  const currentTextDraft = currentItem ? (textDraftById[currentItem.id] ?? "") : "";
  const currentSuspended = currentItem ? Boolean(suspendedById[currentItem.id]) : false;

  const stats = useMemo(() => {
    let answered = 0;
    let correct = 0;
    let wrong = 0;
    for (const item of queue) {
      const res = resultsById[item.id];
      if (!res) continue;
      answered += 1;
      if (res.is_correct) correct += 1;
      else wrong += 1;
    }
    return {
      total: queue.length,
      answered,
      correct,
      wrong,
      remaining: Math.max(0, queue.length - answered),
      accuracy: answered > 0 ? Math.round((correct / answered) * 100) : 0,
    };
  }, [queue, resultsById]);

  const wrongItems = useMemo(
    () => queue.filter((it) => resultsById[it.id] && !resultsById[it.id].is_correct),
    [queue, resultsById],
  );

  const jumpTo = useCallback(
    (idx: number) => {
      if (submitting) return;
      if (idx < 0 || idx >= queue.length) return;
      setCurrentIndex(idx);
      setSubmitError(null);
      startTimeRef.current = Date.now();
    },
    [queue.length, submitting],
  );

  const handleSubmit = useCallback(
    async (answer: string, executionEvidence?: ExecutionEvidencePayload): Promise<boolean> => {
      if (!currentItem || submitting || resultsById[currentItem.id]) return false;
      const cleaned = answer.trim();
      if (!cleaned) return false;
      const submittedProblemId = currentItem.id;
      setSubmitting(true);
      setSubmitError(null);
      try {
        const elapsed = Date.now() - startTimeRef.current;
        const effectiveEvidence = isGuest ? undefined : executionEvidence;
        const submitOpts =
          effectiveEvidence || problemSetId || courseId
            ? {
                ...(effectiveEvidence ? { executionEvidence: effectiveEvidence } : {}),
                ...(problemSetId
                  ? { context: "problem_set" as const, problemSetId }
                  : courseId
                    ? { context: "course" as const, courseId }
                    : {}),
              }
            : undefined;
        const res = submitOpts
          ? await submitAnswer(submittedProblemId, cleaned, elapsed, undefined, submitOpts)
          : await submitAnswer(submittedProblemId, cleaned, elapsed);
        setAnswersById((prev) => ({ ...prev, [submittedProblemId]: cleaned }));
        setResultsById((prev) => ({ ...prev, [submittedProblemId]: res }));
        if (isGuest) {
          // 严格优先 guestScopeKey（例如 set:{problemSetId}），杜绝退回存量 course_id 导致作用域串号
          const effectiveScope = guestScopeKey || courseId || currentItem.course_id || "";
          if (effectiveScope) {
            // manual（未自动判分，需自评）也计入「已答」，但不计入对错与正确率
            recordGuestPracticeAttempt(
              effectiveScope,
              submittedProblemId,
              cleaned,
              res.is_correct,
              { manual: res.judge_mode === "manual" },
            );
          }
        }
        return true;
      } catch (err) {
        setSubmitError(err instanceof Error ? err.message : t("quiz.submitFailed"));
        return false;
      } finally {
        setSubmitting(false);
      }
    },
    [courseId, currentItem, guestScopeKey, isGuest, problemSetId, resultsById, submitting, t],
  );

  const handleSrsAction = useCallback(
    async (action: "easy" | "suspend" | "resume") => {
      if (isGuest || !currentItem || srsActing || submitting) return;
      const pid = currentItem.id;
      const res = problemSetId
        ? await runSrsAction(pid, action, { context: "problem_set", problemSetId })
        : await runSrsAction(pid, action);
      if (!res) return;
      if (action === "suspend") {
        setSuspendedById((prev) => ({ ...prev, [pid]: true }));
      } else if (action === "resume") {
        setSuspendedById((prev) => ({ ...prev, [pid]: false }));
      }
    },
    [currentItem, isGuest, problemSetId, runSrsAction, srsActing, submitting],
  );

  const handleGenerateExplanation = useCallback(async () => {
    if (isGuest || !currentItem || !currentResult || generatingExp) return;
    const pid = currentItem.id;
    const res = await runGenerateExplanation(pid);
    if (!res) return;
    setResultsById((prev) => {
      const existing = prev[pid];
      if (!existing) return prev;
      return { ...prev, [pid]: { ...existing, explanation: res.explanation } };
    });
  }, [currentItem, currentResult, generatingExp, isGuest, runGenerateExplanation]);

  const handleRetryWrong = () => {
    if (wrongItems.length === 0) return;
    setQueue(wrongItems);
    setResultsById({});
    setAnswersById({});
    setMultiDraftById({});
    setTextDraftById({});
    setCurrentIndex(0);
    setShowSummary(false);
    setSubmitError(null);
    startTimeRef.current = Date.now();
  };

  if (showSummary || !currentItem) {
    return (
      <div
        data-testid="bank-practice-summary"
        className="rounded-2xl border border-border bg-card p-6 card-shadow space-y-5 max-w-2xl mx-auto"
      >
        <div className="space-y-1">
          <h2 className="text-lg font-semibold text-foreground">
            {t("bank.practice.summaryTitle")}
          </h2>
          <p className="text-xs text-muted-foreground">
            {isGuest ? t("bank.practice.guestSummarySubtitle") : t("bank.practice.summarySubtitle")}
          </p>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
          <div className="rounded-xl border border-border bg-muted/20 p-3">
            <div className="text-xs text-muted-foreground">{t("bank.practice.statTotal")}</div>
            <div className="mt-1 text-xl font-semibold tabular-nums">{stats.total}</div>
          </div>
          <div className="rounded-xl border border-border bg-emerald-500/10 p-3">
            <div className="text-xs text-emerald-700 dark:text-emerald-300">
              {t("bank.practice.statCorrect")}
            </div>
            <div className="mt-1 text-xl font-semibold tabular-nums text-emerald-700 dark:text-emerald-300">
              {stats.correct}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-destructive/10 p-3">
            <div className="text-xs text-destructive">{t("bank.practice.statWrong")}</div>
            <div className="mt-1 text-xl font-semibold tabular-nums text-destructive">
              {stats.wrong}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-brand/10 p-3">
            <div className="text-xs text-brand">{t("bank.practice.statAccuracy")}</div>
            <div className="mt-1 text-xl font-semibold tabular-nums text-brand">
              {stats.accuracy}%
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-border/60">
          {wrongItems.length > 0 && (
            <button
              type="button"
              onClick={handleRetryWrong}
              data-testid="bank-practice-retry-wrong"
              className="inline-flex items-center gap-1.5 h-9 rounded-full bg-brand px-4 text-xs font-medium text-brand-foreground hover:opacity-90"
            >
              <RotateCcw className="size-3.5" />
              {t("bank.practice.retryWrongBtn").replace("{count}", String(wrongItems.length))}
            </button>
          )}
          <button
            type="button"
            onClick={onReconfigure}
            className="inline-flex items-center gap-1.5 h-9 rounded-full border border-border px-4 text-xs hover:bg-muted"
          >
            <SlidersHorizontal className="size-3.5" />
            {t("bank.practice.reconfigureBtn")}
          </button>
          <button
            type="button"
            onClick={onExit}
            className="inline-flex items-center gap-1.5 h-9 rounded-full border border-border px-4 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" />
            {t("bank.practice.backToBank")}
          </button>
        </div>
      </div>
    );
  }

  const qtype = currentItem.question_type;

  return (
    <div data-testid="bank-practice-runner" className="space-y-4 max-w-3xl mx-auto">
      {/* 顶部控制栏与进度条 */}
      <div className="rounded-2xl border border-border bg-card p-4 card-shadow space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={submitting}
              onClick={onExit}
              className="inline-flex items-center gap-1 rounded-full border border-border px-3 py-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            >
              <ArrowLeft className="size-3.5" />
              {t("bank.practice.backToBank")}
            </button>
            <span className="font-semibold text-foreground tabular-nums">
              {currentIndex + 1} / {stats.total}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="text-emerald-600 dark:text-emerald-400 tabular-nums">
              ✓ {stats.correct}
            </span>
            <span className="text-destructive tabular-nums">✗ {stats.wrong}</span>
            {!isGuest && <QuickCollectPopover problemId={currentItem.id} compact />}
            <button
              type="button"
              disabled={submitting}
              onClick={() => setShowGrid((v) => !v)}
              className="inline-flex items-center gap-1 rounded-full border border-border px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            >
              <Grid2X2 className="size-3.5" />
              {t("bank.practice.questionGrid")}
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={() => setShowSummary(true)}
              className="rounded-full border border-border px-3 py-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
            >
              {t("bank.practice.finishNow")}
            </button>
          </div>
        </div>

        <div className="h-1.5 w-full rounded-full bg-muted overflow-hidden">
          <div
            className="h-full bg-brand transition-all duration-300"
            style={{ width: `${stats.total > 0 ? Math.round((stats.answered / stats.total) * 100) : 0}%` }}
          />
        </div>

        {showGrid && (
          <div className="flex flex-wrap gap-1.5 pt-2 border-t border-border/60">
            {queue.map((it, idx) => {
              const res = resultsById[it.id];
              const isCurr = idx === currentIndex;
              const style = isCurr
                ? "border-brand bg-brand text-brand-foreground"
                : res
                  ? res.is_correct
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                    : "border-destructive/40 bg-destructive/15 text-destructive"
                  : "border-border bg-background text-muted-foreground hover:bg-muted";
              return (
                <button
                  key={it.id}
                  type="button"
                  disabled={submitting}
                  onClick={() => jumpTo(idx)}
                  className={`size-7 rounded-lg border text-xs font-medium tabular-nums transition-colors ${style} disabled:opacity-40`}
                >
                  {idx + 1}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* 主答题卡片 */}
      <div className="rounded-2xl border border-border bg-card p-5 card-shadow space-y-4">
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="rounded-full bg-brand/10 px-2.5 py-0.5 font-medium text-brand">
            {getQuestionTypeLabel(qtype, t)}
          </span>
          <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
            {t(`bank.priority.${currentItem.source_priority}`)}
          </span>
          <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
            {t(`bank.difficulty.${currentItem.difficulty_layer}`)}
          </span>
          {currentItem.source_label && (
            <span className="rounded-full border border-border px-2 py-0.5 text-muted-foreground">
              {currentItem.source_label}
            </span>
          )}
          {currentItem.chapter_title && (
            <span className="rounded-full border border-border px-2 py-0.5 text-muted-foreground">
              {currentItem.chapter_title}
            </span>
          )}
          {currentItem.knowledge_points.map((kp) => (
            <span
              key={kp}
              className="rounded-full bg-muted/60 px-2 py-0.5 text-muted-foreground"
            >
              #{kp}
            </span>
          ))}
        </div>

        <div id="quiz-question-text" className="text-sm text-foreground leading-relaxed">
          <MarkdownRenderer content={currentItem.question} />
        </div>

        {!isGuest && getQuestionTypeConfig(qtype).canonical === "coding" ? (
          <LocalCodingToolbar
            problemId={currentItem.id}
            initialCode={null}
            answerText={currentTextDraft}
            locked={Boolean(currentResult)}
            submitting={submitting}
            onSubmitWithEvidence={(ans, evidence) => handleSubmit(ans, evidence)}
          />
        ) : null}

        <QuestionInputRenderer
          questionType={qtype}
          options={currentItem.options}
          singleValue={currentAnswer || null}
          multiValue={currentResult ? currentAnswer.split(",").filter(Boolean) : currentMultiDraft}
          textValue={currentResult ? currentAnswer : currentTextDraft}
          result={currentResult}
          submitting={submitting}
          locked={Boolean(currentResult)}
          textPlaceholder={t("bank.practice.textPlaceholder")}
          submitLabel={t("bank.practice.submitAnswer")}
          submittingLabel={t("auth.submitting")}
          fallbackMode="multiline"
          onSingleSubmit={(ans) => void handleSubmit(ans)}
          onMultiToggle={(key) => {
            setMultiDraftById((prev) => {
              const list = prev[currentItem.id] ?? [];
              const next = list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
              return { ...prev, [currentItem.id]: next };
            });
          }}
          onMultiSubmit={(ans) => void handleSubmit(ans)}
          onTextChange={(val) =>
            setTextDraftById((prev) => ({ ...prev, [currentItem.id]: val }))
          }
          onTextSubmit={(ans) => void handleSubmit(ans)}
        />

        {submitError && (
          <p className="rounded-xl bg-destructive/10 px-3 py-2 text-xs text-destructive">
            {submitError}
          </p>
        )}

        {/* 判分结果与解析 */}
        {currentResult && (
          <div className="space-y-3 border-t border-border/60 pt-3">
            <QuizResult
              result={currentResult}
              aiActionsEnabled={!isGuest && aiActionsEnabled}
              generatingExplanation={generatingExp}
              onGenerateExplanation={isGuest ? undefined : () => void handleGenerateExplanation()}
            />

            {!isGuest && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button
                  type="button"
                  disabled={srsActing}
                  onClick={() => void handleSrsAction("easy")}
                  className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
                >
                  <Zap className="size-3" />
                  {t("today.runner.easyAction")}
                </button>
                <button
                  type="button"
                  disabled={srsActing}
                  onClick={() => void handleSrsAction(currentSuspended ? "resume" : "suspend")}
                  className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
                >
                  {currentSuspended ? <Play className="size-3" /> : <Pause className="size-3" />}
                  {currentSuspended
                    ? t("quiz.srs.resumeAction")
                    : t("today.runner.suspendAction")}
                </button>
              </div>
            )}
          </div>
        )}

        {/* 底部上下题导航 */}
        <div className="flex items-center justify-between pt-3 border-t border-border/60">
          <button
            type="button"
            disabled={submitting || currentIndex === 0}
            onClick={() => jumpTo(currentIndex - 1)}
            className="inline-flex items-center gap-1 h-9 rounded-full border border-border px-4 text-xs text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40"
          >
            <ChevronLeft className="size-3.5" />
            {t("bank.practice.prevQuestion")}
          </button>

          {currentIndex + 1 < stats.total ? (
            <button
              type="button"
              disabled={submitting}
              onClick={() => jumpTo(currentIndex + 1)}
              className="inline-flex items-center gap-1 h-9 rounded-full bg-brand px-4 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
            >
              {t("bank.practice.nextQuestion")}
              <ChevronRight className="size-3.5" />
            </button>
          ) : (
            <button
              type="button"
              disabled={submitting}
              onClick={() => setShowSummary(true)}
              className="inline-flex items-center gap-1 h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
            >
              {t("bank.practice.viewSummary")}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
