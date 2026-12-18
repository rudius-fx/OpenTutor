"use client";

import { useCallback, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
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
  type QuestionBankItem,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { QuizOptions } from "@/components/sections/practice/quiz-options";
import { QuizResult } from "@/components/sections/practice/quiz-result";

interface BankPracticeRunnerProps {
  items: QuestionBankItem[];
  isGuest?: boolean;
  aiActionsEnabled?: boolean;
  onExit: () => void;
  onReconfigure: () => void;
}

function isTrueFalseType(qtype: string): boolean {
  return qtype === "tf" || qtype === "true_false";
}

function isCodingType(qtype: string): boolean {
  return qtype === "coding" || qtype === "code_external";
}

function resolveOptions(
  item: QuestionBankItem,
  t: (key: string) => string,
): { optionKeys: string[]; options: Record<string, string> } | null {
  if (isTrueFalseType(item.question_type)) {
    const raw = item.options && Object.keys(item.options).length > 0
      ? item.options
      : { True: t("quiz.trueOption"), False: t("quiz.falseOption") };
    const keys = Object.keys(raw).sort((a, b) => {
      const aTrue = a.toLowerCase() === "true";
      const bTrue = b.toLowerCase() === "true";
      if (aTrue && !bTrue) return -1;
      if (!aTrue && bTrue) return 1;
      return a.localeCompare(b);
    });
    return { optionKeys: keys, options: raw };
  }
  if (item.options && Object.keys(item.options).length > 0) {
    return { optionKeys: Object.keys(item.options), options: item.options };
  }
  return null;
}

export function BankPracticeRunner({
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
  const [srsActing, setSrsActing] = useState(false);
  const [generatingExp, setGeneratingExp] = useState(false);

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
    async (answer: string) => {
      if (!currentItem || submitting || resultsById[currentItem.id]) return;
      const cleaned = answer.trim();
      if (!cleaned) return;
      const submittedProblemId = currentItem.id;
      setSubmitting(true);
      setSubmitError(null);
      try {
        const elapsed = Date.now() - startTimeRef.current;
        const res = await submitAnswer(submittedProblemId, cleaned, elapsed);
        setAnswersById((prev) => ({ ...prev, [submittedProblemId]: cleaned }));
        setResultsById((prev) => ({ ...prev, [submittedProblemId]: res }));
      } catch (err) {
        setSubmitError(err instanceof Error ? err.message : t("quiz.submitFailed"));
      } finally {
        setSubmitting(false);
      }
    },
    [currentItem, resultsById, submitting, t],
  );

  const handleSrsAction = useCallback(
    async (action: "easy" | "suspend" | "resume") => {
      if (isGuest || !currentItem || srsActing || submitting) return;
      const pid = currentItem.id;
      setSrsActing(true);
      try {
        const res = await applyProblemSrsAction(pid, action);
        if (action === "easy") {
          toast.success(
            res.skipped_same_day
              ? t("today.runner.easySkippedSameDay")
              : t("today.runner.easySuccess"),
          );
        } else if (action === "suspend") {
          setSuspendedById((prev) => ({ ...prev, [pid]: true }));
          toast.success(t("today.runner.suspendSuccess"));
        } else {
          setSuspendedById((prev) => ({ ...prev, [pid]: false }));
          toast.success(t("quiz.srs.resumeSuccess"));
        }
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("today.runner.srsActionFailed"));
      } finally {
        setSrsActing(false);
      }
    },
    [currentItem, isGuest, srsActing, submitting, t],
  );

  const handleGenerateExplanation = useCallback(async () => {
    if (isGuest || !currentItem || !currentResult || generatingExp) return;
    const pid = currentItem.id;
    setGeneratingExp(true);
    try {
      const res = await generateProblemExplanation(pid);
      setResultsById((prev) => {
        const existing = prev[pid];
        if (!existing) return prev;
        return { ...prev, [pid]: { ...existing, explanation: res.explanation } };
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("quiz.submitFailed"));
    } finally {
      setGeneratingExp(false);
    }
  }, [currentItem, currentResult, generatingExp, isGuest, t]);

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

  const resolvedOpts = resolveOptions(currentItem, t);
  const qtype = currentItem.question_type;
  const isChoiceSingle = (qtype === "mc" || isTrueFalseType(qtype)) && resolvedOpts !== null;
  const isChoiceMulti = qtype === "select_all" && resolvedOpts !== null;
  const isMatchingOrOrdering = qtype === "matching" || qtype === "ordering";
  const isFillBlank = qtype === "fill_blank";
  const isMultilineText =
    isCodingType(qtype) ||
    qtype === "short_answer" ||
    isMatchingOrOrdering ||
    (!isChoiceSingle && !isChoiceMulti && !isFillBlank);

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

        {/* 配对/排序题：若有 options 则展示只读待选项参考 */}
        {isMatchingOrOrdering && resolvedOpts && (
          <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-1.5 text-xs">
            {resolvedOpts.optionKeys.map((k) => (
              <div key={k} className="flex gap-2">
                <span className="font-semibold text-foreground shrink-0">{k}.</span>
                <span className="text-muted-foreground">{resolvedOpts.options[k]}</span>
              </div>
            ))}
          </div>
        )}

        {/* 单选 / 判断 */}
        {isChoiceSingle && resolvedOpts && (
          <QuizOptions
            optionKeys={resolvedOpts.optionKeys}
            options={resolvedOpts.options}
            selectedOption={currentAnswer || null}
            result={currentResult}
            submitting={submitting}
            onOptionClick={(key) => void handleSubmit(key)}
          />
        )}

        {/* 多选 */}
        {isChoiceMulti && resolvedOpts && (
          <div className="space-y-3">
            <QuizOptions
              optionKeys={resolvedOpts.optionKeys}
              options={resolvedOpts.options}
              selectedOption={null}
              multiple
              selectedOptions={
                currentResult ? currentAnswer.split(",").filter(Boolean) : currentMultiDraft
              }
              result={currentResult}
              submitting={submitting}
              onOptionClick={(key) => {
                if (currentResult || submitting) return;
                setMultiDraftById((prev) => {
                  const list = prev[currentItem.id] ?? [];
                  const next = list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
                  return { ...prev, [currentItem.id]: next };
                });
              }}
            />
            {!currentResult && (
              <button
                type="button"
                disabled={submitting || currentMultiDraft.length === 0}
                onClick={() => {
                  const ordered = resolvedOpts.optionKeys.filter((k) =>
                    currentMultiDraft.includes(k),
                  );
                  void handleSubmit(ordered.join(","));
                }}
                className="h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
              >
                {submitting ? t("auth.submitting") : t("bank.practice.submitAnswer")}
              </button>
            )}
          </div>
        )}

        {/* 填空单行输入 */}
        {isFillBlank && (
          <div className="flex flex-wrap gap-2">
            <input
              type="text"
              disabled={Boolean(currentResult) || submitting}
              value={currentResult ? currentAnswer : currentTextDraft}
              onChange={(e) =>
                setTextDraftById((prev) => ({ ...prev, [currentItem.id]: e.target.value }))
              }
              onKeyDown={(e) => {
                if (e.key === "Enter" && !currentResult && !submitting && currentTextDraft.trim()) {
                  e.preventDefault();
                  void handleSubmit(currentTextDraft);
                }
              }}
              placeholder={t("bank.practice.textPlaceholder")}
              className="flex-1 min-w-[200px] h-10 rounded-xl border border-border bg-background px-3 text-sm"
            />
            {!currentResult && (
              <button
                type="button"
                disabled={submitting || !currentTextDraft.trim()}
                onClick={() => void handleSubmit(currentTextDraft)}
                className="h-10 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
              >
                {submitting ? t("auth.submitting") : t("bank.practice.submitAnswer")}
              </button>
            )}
          </div>
        )}

        {/* 简答 / 编程 / 配对 / 排序 / 无选项降级文本输入 */}
        {isMultilineText && (
          <div className="space-y-2">
            <textarea
              rows={isCodingType(qtype) ? 6 : 3}
              disabled={Boolean(currentResult) || submitting}
              value={currentResult ? currentAnswer : currentTextDraft}
              onChange={(e) =>
                setTextDraftById((prev) => ({ ...prev, [currentItem.id]: e.target.value }))
              }
              placeholder={t("bank.practice.textPlaceholder")}
              className={`w-full rounded-xl border border-border bg-background p-3 text-sm ${
                isCodingType(qtype) ? "font-mono" : ""
              }`}
            />
            {!currentResult && (
              <button
                type="button"
                disabled={submitting || !currentTextDraft.trim()}
                onClick={() => void handleSubmit(currentTextDraft)}
                className="h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
              >
                {submitting ? t("auth.submitting") : t("bank.practice.submitAnswer")}
              </button>
            )}
          </div>
        )}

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
