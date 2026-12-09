"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { ListChecks, Pencil, Trash2 } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import {
  archiveProblem,
  extractQuiz,
  getProblemDetail,
  listProblems,
  submitAnswer,
  type AnswerResult,
  type QuizProblem,
  type QuizProblemDetail,
} from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";
import type { BlockType } from "@/lib/block-system/types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "sonner";
import { AiFeatureBlocked } from "@/components/shared/ai-feature-blocked";
import { SkeletonCard } from "@/components/ui/skeleton";
import { updateUnlockContext, getUnlockContext } from "@/lib/block-system/feature-unlock";
import { QuizOptions, parseChoiceAnswer } from "./quiz-options";
import { QuizResult } from "./quiz-result";
import { QuizEditDialog } from "./quiz-edit-dialog";
import { QuizManageDialog } from "./quiz-manage-dialog";
import { useQuizPersistence } from "./use-quiz-persistence";

interface QuizViewProps {
  courseId: string;
  aiActionsEnabled?: boolean;
  initialProblemId?: string;
  contentNodeId?: string;
  includeDescendants?: boolean;
  hideInlineGenerate?: boolean;
  onExtractOverride?: () => Promise<void>;
  focusNewestTrigger?: number;
  modeHint?: "course_following" | "self_paced" | "exam_prep" | "maintenance";
  difficultyHint?: "easy" | "medium" | "hard";
}

function layerBadgeClass(layer: number): string {
  if (layer >= 3) return "bg-destructive/10 text-destructive";
  if (layer === 2) return "bg-warning/10 text-warning";
  return "bg-success/10 text-success";
}

function recomputeScore(
  answeredMap: Record<string, string>,
  answeredResults: Record<string, boolean>,
  fallbackScore: { correct: number; total: number },
): { correct: number; total: number } {
  const resultValues = Object.values(answeredResults);
  if (resultValues.length > 0) {
    return {
      correct: resultValues.filter(Boolean).length,
      total: resultValues.length,
    };
  }
  const answeredCount = Object.keys(answeredMap).length;
  if (answeredCount === 0) return { correct: 0, total: 0 };
  return {
    correct: Math.min(fallbackScore.correct, answeredCount),
    total: Math.min(fallbackScore.total, answeredCount),
  };
}

export function QuizView({
  courseId,
  aiActionsEnabled = true,
  initialProblemId,
  contentNodeId,
  includeDescendants = true,
  hideInlineGenerate = false,
  onExtractOverride,
  focusNewestTrigger = 0,
  modeHint,
  difficultyHint,
}: QuizViewProps) {
  const t = useT();
  const refreshKey = useWorkspaceStore((s) => s.sectionRefreshKey["practice"]);
  const scopeKey = contentNodeId
    ? `${courseId}_${contentNodeId}_${includeDescendants ? "tree" : "self"}`
    : courseId;

  const [problems, setProblems] = useState<QuizProblem[]>([]);
  const [currentIdx, setCurrentIdx] = useState(0);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [extractStatus, setExtractStatus] = useState<string | null>(null);
  const [selectedOption, setSelectedOption] = useState<string | null>(null);
  const [selectedOptions, setSelectedOptions] = useState<string[]>([]);
  const [answerInput, setAnswerInput] = useState<string>("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [result, setResult] = useState<AnswerResult | null>(null);
  const [score, setScore] = useState({ correct: 0, total: 0 });
  const [answeredMap, setAnsweredMap] = useState<Record<string, string>>({});
  const [answeredResults, setAnsweredResults] = useState<Record<string, boolean>>({});

  // Edit / Delete / Batch manage states
  const [editOpen, setEditOpen] = useState(false);
  const [editLoading, setEditLoading] = useState(false);
  const [editDetail, setEditDetail] = useState<QuizProblemDetail | null>(null);
  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);

  const consecutiveWrongRef = useRef(0);
  const questionStartTimeRef = useRef(Date.now());
  const restoredRef = useRef(false);
  const requestIdRef = useRef(0);
  const prevProblemIdsRef = useRef<Set<string>>(new Set());
  const pendingFocusNewestRef = useRef(false);
  const lastFocusTriggerRef = useRef(focusNewestTrigger);
  const prevScopeKeyRef = useRef(scopeKey);
  const { save, load } = useQuizPersistence(scopeKey);

  // Track external focusNewestTrigger increments
  if (focusNewestTrigger !== lastFocusTriggerRef.current) {
    lastFocusTriggerRef.current = focusNewestTrigger;
    pendingFocusNewestRef.current = true;
  }

  // Reset ephemeral state whenever the active scope changes
  useEffect(() => {
    if (prevScopeKeyRef.current === scopeKey) return;
    prevScopeKeyRef.current = scopeKey;
    restoredRef.current = false;
    consecutiveWrongRef.current = 0;
    prevProblemIdsRef.current = new Set();
    pendingFocusNewestRef.current = false;
    setCurrentIdx(0);
    setScore({ correct: 0, total: 0 });
    setAnsweredMap({});
    setAnsweredResults({});
    setResult(null);
    setSelectedOption(null);
    setSelectedOptions([]);
    setAnswerInput("");
    setSubmitError(null);
    setExtractStatus(null);
  }, [scopeKey]);

  const fetchData = useCallback(async () => {
    const reqId = ++requestIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const listOpts = contentNodeId
        ? { limit: 200, contentNodeId, includeDescendants }
        : { limit: 200 };
      const items = await listProblems(courseId, listOpts);
      if (reqId !== requestIdRef.current) return;

      const knownIds = prevProblemIdsRef.current;
      prevProblemIdsRef.current = new Set(items.map((item) => item.id));
      setProblems(items);

      if (!restoredRef.current) {
        restoredRef.current = true;
        const targetIdx = initialProblemId
          ? items.findIndex((item) => item.id === initialProblemId)
          : -1;
        const saved = load();
        if (saved) {
          setScore(saved.score);
          setAnsweredMap(saved.answeredMap);
          setAnsweredResults(saved.answeredResults ?? {});
          consecutiveWrongRef.current = saved.consecutiveWrong;
        }
        if (targetIdx >= 0) {
          setCurrentIdx(targetIdx);
        } else if (saved && saved.currentIdx < items.length) {
          setCurrentIdx(saved.currentIdx);
        } else {
          setCurrentIdx(0);
        }
      } else if (pendingFocusNewestRef.current) {
        pendingFocusNewestRef.current = false;
        const firstNewIdx = items.findIndex((item) => !knownIds.has(item.id));
        if (firstNewIdx >= 0) {
          setCurrentIdx(firstNewIdx);
        } else {
          setCurrentIdx((prev) => Math.min(prev, Math.max(0, items.length - 1)));
        }
      } else {
        setCurrentIdx((prev) => Math.min(prev, Math.max(0, items.length - 1)));
      }
    } catch (error) {
      if (reqId !== requestIdRef.current) return;
      // An API failure is not "the course has no quiz yet" — surface it
      // instead of silently rendering the empty state.
      setProblems([]);
      setCurrentIdx(0);
      setLoadError((error as Error).message || t("quiz.loadFailed"));
    } finally {
      if (reqId === requestIdRef.current) {
        setLoading(false);
      }
    }
  }, [courseId, contentNodeId, includeDescendants, initialProblemId, load, t]);

  useEffect(() => {
    void fetchData();
  }, [fetchData, refreshKey, focusNewestTrigger]);

  const currentProblemId = problems[currentIdx]?.id ?? null;

  useEffect(() => {
    setResult(null);
    setAnswerInput("");
    setSelectedOptions([]);
    setSubmitError(null);
    questionStartTimeRef.current = Date.now();
    // Show previously-selected option for already-answered questions
    setSelectedOption(currentProblemId && answeredMap[currentProblemId] ? answeredMap[currentProblemId] : null);
    // Note: persistence is handled in handleOptionClick with fresh values
  }, [currentIdx, currentProblemId]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleExtract = async () => {
    if (onExtractOverride) {
      setExtracting(true);
      setExtractStatus(null);
      try {
        await onExtractOverride();
      } finally {
        setExtracting(false);
      }
      return;
    }

    setExtracting(true);
    setExtractStatus(null);
    try {
      const layoutMode = useWorkspaceStore.getState().spaceLayout.mode ?? undefined;
      const mode = modeHint ?? layoutMode;
      const res = await extractQuiz(courseId, contentNodeId, mode, difficultyHint);
      let status = t("quiz.extract.success").replace("{count}", String(res.problems_created));
      if (res.discarded_count > 0) {
        status += ` (${res.discarded_count} discarded)`;
      }
      if (res.warnings?.length) {
        status += ` (${res.warnings[0]})`;
      }
      setExtractStatus(status);
      pendingFocusNewestRef.current = true;
      await fetchData();
    } catch (error) {
      const message = (error as Error).message;
      setExtractStatus(`${t("quiz.extract.failed")} ${message}`);
    } finally {
      setExtracting(false);
    }
  };

  const handleOptionClick = async (option: string) => {
    const activeProblem = problems[currentIdx];
    if (!activeProblem || result || submitting) return;

    const problemId = activeProblem.id;

    // Idempotency: if already answered (e.g. after refresh), don't re-submit
    if (answeredMap[problemId]) return;

    setSubmitError(null);
    setSelectedOption(option);
    setSubmitting(true);
    try {
      const answerTimeMs = Date.now() - questionStartTimeRef.current;
      const res = await submitAnswer(problemId, option, answerTimeMs);
      setResult(res);
      // Show toast if backend reported warnings (e.g. progress tracking failed)
      if (res.warnings && res.warnings.length > 0) {
        toast.warning(t("quiz.progressWarning"));
      } else if (!res.explanation || (!res.is_correct && !res.correct_answer)) {
        toast.warning(t("quiz.feedbackWarning"));
      }
      const newScore = {
        correct: score.correct + (res.is_correct ? 1 : 0),
        total: score.total + 1,
      };
      setScore(newScore);
      const newAnswered = { ...answeredMap, [problemId]: option };
      setAnsweredMap(newAnswered);
      const newResults = { ...answeredResults, [problemId]: res.is_correct };
      setAnsweredResults(newResults);

      // Persist immediately after answer
      save({
        currentIdx,
        score: newScore,
        answeredMap: newAnswered,
        answeredResults: newResults,
        consecutiveWrong: consecutiveWrongRef.current,
      });

      // Track feature-unlock context
      const ctx = getUnlockContext(courseId, 0);
      updateUnlockContext(courseId, {
        practiceAttempts: ctx.practiceAttempts + 1,
        hasWrongAnswer: ctx.hasWrongAnswer || !res.is_correct,
      });
      // Track consecutive wrong answers to surface wrong_answers block
      if (!res.is_correct) {
        consecutiveWrongRef.current += 1;
        if (consecutiveWrongRef.current >= 3) {
          const store = useWorkspaceStore.getState();
          const blocks = store.spaceLayout.blocks;
          const hasWrongAnswersBlock = blocks.some((b) => b.type === "wrong_answers");
          if (!hasWrongAnswersBlock) {
            store.addBlock("wrong_answers", {}, "agent");
          } else {
            const wrongFirst = ["wrong_answers", ...blocks.filter((b) => b.type !== "wrong_answers").map((b) => b.type)];
            store.reorderBlocks(wrongFirst as BlockType[]);
          }
          consecutiveWrongRef.current = 0;
        }
      } else {
        consecutiveWrongRef.current = 0;
      }
    } catch {
      setSelectedOption(null);
      setSubmitError(t("quiz.submitFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleOpenEdit = async (problemId: string) => {
    setEditOpen(true);
    setEditLoading(true);
    setEditDetail(null);
    try {
      const detail = await getProblemDetail(problemId);
      setEditDetail(detail);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.edit.loadFailed"));
      setEditOpen(false);
    } finally {
      setEditLoading(false);
    }
  };

  const handleProblemSaved = (updated: QuizProblemDetail) => {
    setProblems((prev) =>
      prev.map((item) =>
        item.id === updated.id
          ? {
              ...item,
              question: updated.question,
              options: updated.options,
              difficulty_layer: updated.difficulty_layer,
              content_node_id: updated.content_node_id,
            }
          : item,
      ),
    );
    // Clear prior answer/verdict for the edited question so the user can re-verify cleanly
    const nextAnswered = { ...answeredMap };
    delete nextAnswered[updated.id];
    const nextResults = { ...answeredResults };
    delete nextResults[updated.id];
    const nextScore = recomputeScore(nextAnswered, nextResults, score);
    setAnsweredMap(nextAnswered);
    setAnsweredResults(nextResults);
    setScore(nextScore);
    if (problems[currentIdx]?.id === updated.id) {
      setResult(null);
      setSelectedOption(null);
      setSelectedOptions([]);
      setAnswerInput("");
      setSubmitError(null);
    }
    save({
      currentIdx,
      score: nextScore,
      answeredMap: nextAnswered,
      answeredResults: nextResults,
      consecutiveWrong: consecutiveWrongRef.current,
    });
  };

  const applyRemovedIds = (removedIds: string[]) => {
    if (removedIds.length === 0) return;
    const removedSet = new Set(removedIds);
    const nextProblems = problems.filter((item) => !removedSet.has(item.id));
    const nextIdx = Math.min(currentIdx, Math.max(0, nextProblems.length - 1));
    const nextAnswered: Record<string, string> = {};
    for (const [key, val] of Object.entries(answeredMap)) {
      if (!removedSet.has(key)) nextAnswered[key] = val;
    }
    const nextResults: Record<string, boolean> = {};
    for (const [key, val] of Object.entries(answeredResults)) {
      if (!removedSet.has(key)) nextResults[key] = val;
    }
    const nextScore = recomputeScore(nextAnswered, nextResults, score);
    prevProblemIdsRef.current = new Set(nextProblems.map((item) => item.id));
    setProblems(nextProblems);
    setCurrentIdx(nextIdx);
    setAnsweredMap(nextAnswered);
    setAnsweredResults(nextResults);
    setScore(nextScore);
    save({
      currentIdx: nextIdx,
      score: nextScore,
      answeredMap: nextAnswered,
      answeredResults: nextResults,
      consecutiveWrong: consecutiveWrongRef.current,
    });
  };

  const handleConfirmDelete = async () => {
    if (!deleteConfirmId || deleting) return;
    setDeleting(true);
    try {
      await archiveProblem(deleteConfirmId);
      applyRemovedIds([deleteConfirmId]);
      toast.success(t("quiz.delete.success"));
      setDeleteConfirmId(null);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.delete.failed"));
    } finally {
      setDeleting(false);
    }
  };

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center p-8" data-testid="quiz-panel" role="status" aria-live="polite">
        <SkeletonCard className="w-full max-w-md" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div
        className="flex-1 flex flex-col items-center justify-center p-8 text-center"
        data-testid="quiz-panel"
        role="alert"
      >
        <h3 className="text-sm font-medium mb-1">{t("quiz.title")}</h3>
        <p className="text-xs text-destructive" data-testid="quiz-load-error">{t("quiz.loadFailed")}</p>
        <p className="mt-1 text-xs text-muted-foreground max-w-xs">{loadError}</p>
        <Button className="mt-3" size="sm" variant="outline" onClick={() => void fetchData()}>
          {t("quiz.retry")}
        </Button>
      </div>
    );
  }

  if (problems.length === 0) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-center" data-testid="quiz-panel">
        <h3 className="text-sm font-medium mb-1">{t("quiz.title")}</h3>
        <p className="text-xs text-muted-foreground max-w-xs">
          {contentNodeId ? t("quiz.emptyChapter") : t("quiz.empty")}
        </p>
        {!aiActionsEnabled ? <AiFeatureBlocked compact className="mt-3 w-full max-w-sm text-left" /> : null}
        <Button className="mt-3" size="sm" onClick={() => void handleExtract()} disabled={!aiActionsEnabled || extracting}>
          {extracting ? `${t("quiz.generating")}...` : t("quiz.generate")}
        </Button>
        {extractStatus ? (
          <p role="status" aria-live="polite" className="mt-3 text-xs text-muted-foreground" data-testid="quiz-extract-status">
            {extractStatus}
          </p>
        ) : null}
      </div>
    );
  }

  const safeIdx = Math.min(currentIdx, problems.length - 1);
  const problem = problems[safeIdx];
  const isTrueFalse = problem.question_type === "tf" || problem.question_type === "true_false";
  const hasRawOptions = Boolean(problem.options && Object.keys(problem.options).length > 0);
  const resolvedOptions: Record<string, string> = hasRawOptions
    ? (problem.options as Record<string, string>)
    : isTrueFalse
      ? { True: t("quiz.trueOption"), False: t("quiz.falseOption") }
      : {};
  const rawOptionKeys = Object.keys(resolvedOptions);
  const optionKeys = isTrueFalse
    ? [...rawOptionKeys].sort((a, b) => {
        const aRank = a.toLowerCase() === "true" ? 0 : 1;
        const bRank = b.toLowerCase() === "true" ? 0 : 1;
        return aRank - bRank;
      })
    : [...rawOptionKeys].sort();
  const accuracy = score.total > 0 ? Math.round((score.correct / score.total) * 100) : null;
  const difficultyLayer = problem.difficulty_layer ?? null;
  const metadata = (problem.problem_metadata ?? {}) as Record<string, unknown>;
  const coreConcept = typeof metadata.core_concept === "string" ? metadata.core_concept : null;
  const bloomLevel = typeof metadata.bloom_level === "string" ? metadata.bloom_level : null;
  const isMultiSelect = problem.question_type === "select_all";
  const multiSelection = answeredMap[problem.id] ? parseChoiceAnswer(answeredMap[problem.id]) : selectedOptions;
  const isCoding = problem.question_type === "coding";
  const isFillBlank = problem.question_type === "fill_blank";
  const usesTextInput = isCoding || isFillBlank || problem.question_type === "short_answer";
  const answerInputProps = {
    placeholder: t(isCoding ? "quiz.coding.placeholder" : isFillBlank ? "quiz.fillBlank.placeholder" : "quiz.text.placeholder"),
    value: answeredMap[problem.id] ?? answerInput,
    onChange: (event: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setAnswerInput(event.target.value),
    disabled: !!result || submitting || !!answeredMap[problem.id],
    "aria-label": t(isCoding ? "quiz.coding.ariaLabel" : "quiz.text.ariaLabel"),
    "aria-describedby": "quiz-question-text",
    className: `w-full rounded-lg border border-border bg-muted/30 text-sm p-3 focus:outline-none focus:ring-2 focus:ring-ring disabled:opacity-50 ${isCoding ? "font-mono min-h-[140px] resize-y" : isFillBlank ? "" : "min-h-[100px] resize-y"}`,
  };

  return (
    <div role="form" aria-label={t("quiz.ariaLabel")} className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="quiz-panel">
      <div className="flex items-center gap-1.5 px-3 py-2 border-b border-border/60 shrink-0">
        {accuracy !== null ? <Badge variant="outline">{accuracy}%</Badge> : null}
        {Object.keys(answeredMap).length > 0 ? (
          <Badge variant="outline" className="text-muted-foreground">
            {score.total}/{Object.keys(answeredMap).length}
          </Badge>
        ) : null}
        <span className="ml-auto text-xs text-muted-foreground">
          {t("quiz.question")} {safeIdx + 1} {t("quiz.of")} {problems.length}
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-xs h-6 px-1.5 text-muted-foreground hover:text-foreground"
          title={t("quiz.manage.action")}
          aria-label={t("quiz.manage.action")}
          data-testid="quiz-manage-btn"
          disabled={submitting}
          onClick={() => setManageOpen(true)}
        >
          <ListChecks className="size-3.5" />
        </Button>
        {aiActionsEnabled && !hideInlineGenerate ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="text-xs h-6 px-2"
            title={t("quiz.generateMoreTooltip")}
            aria-label={t("quiz.generateMoreTooltip")}
            disabled={extracting || submitting}
            onClick={() => void handleExtract()}
          >
            {extracting ? "..." : `+ ${t("quiz.generateMore")}`}
          </Button>
        ) : null}
      </div>

      {problems.length > 1 ? (
        <div
          className="flex items-center gap-1 px-3 py-1.5 border-b border-border/40 overflow-x-auto scrollbar-thin shrink-0"
          data-testid="quiz-jump-bar"
          aria-label={t("quiz.jumpBarLabel")}
        >
          {problems.map((item, idx) => {
            const isCurrent = idx === safeIdx;
            const hasResult = item.id in answeredResults;
            const isCorrect = answeredResults[item.id];
            const isAnsweredLegacy = item.id in answeredMap;
            let pillClass = "border-border bg-background text-muted-foreground hover:border-primary/40";
            if (isCurrent) {
              pillClass = "border-primary bg-primary text-primary-foreground font-semibold";
            } else if (hasResult && isCorrect) {
              pillClass = "border-green-500/40 bg-green-500/15 text-green-700 dark:text-green-400";
            } else if (hasResult && !isCorrect) {
              pillClass = "border-destructive/40 bg-destructive/15 text-destructive";
            } else if (isAnsweredLegacy) {
              pillClass = "border-brand/40 bg-brand/10 text-brand";
            }
            return (
              <button
                key={item.id}
                type="button"
                disabled={submitting}
                onClick={() => setCurrentIdx(idx)}
                aria-current={isCurrent ? "step" : undefined}
                aria-label={`${t("quiz.question")} ${idx + 1}`}
                className={`h-6 min-w-6 px-1.5 rounded-md border text-[11px] shrink-0 transition-colors ${pillClass}`}
              >
                {idx + 1}
              </button>
            );
          })}
        </div>
      ) : null}

      <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin p-4 space-y-4">
        <div className="flex flex-wrap items-center gap-1.5">
          {difficultyHint ? (
            <Badge variant="outline" className="text-[10px]">
              {t("quiz.strategy")}: {t(`quiz.difficulty.${difficultyHint}`)}
            </Badge>
          ) : null}
          {difficultyLayer ? (
            <Badge variant="outline" className={`text-[10px] ${layerBadgeClass(difficultyLayer)}`}>
              {t("quiz.layer").replace("{layer}", String(difficultyLayer))}
            </Badge>
          ) : null}
          {coreConcept ? (
            <Badge variant="outline" className="text-[10px]">
              {coreConcept}
            </Badge>
          ) : null}
          {bloomLevel ? (
            <Badge variant="outline" className="text-[10px]">
              {t("quiz.bloom").replace("{level}", bloomLevel)}
            </Badge>
          ) : null}
          <div className="ml-auto flex items-center gap-0.5">
            <button
              type="button"
              onClick={() => void handleOpenEdit(problem.id)}
              disabled={submitting}
              title={t("quiz.edit.action")}
              aria-label={t("quiz.edit.action")}
              data-testid="quiz-edit-btn"
              className="rounded-md p-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors disabled:opacity-40"
            >
              <Pencil className="size-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setDeleteConfirmId(problem.id)}
              disabled={submitting}
              title={t("quiz.delete.action")}
              aria-label={t("quiz.delete.action")}
              data-testid="quiz-delete-btn"
              className="rounded-md p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-colors disabled:opacity-40"
            >
              <Trash2 className="size-3.5" />
            </button>
          </div>
        </div>

        <p id="quiz-question-text" className="text-sm font-medium leading-relaxed" data-testid="quiz-question">
          {problem.question}
        </p>

        {usesTextInput ? (
          <div className="space-y-2">
            {isFillBlank ? (
              <input type="text" {...answerInputProps} />
            ) : (
              <textarea {...answerInputProps} spellCheck={!isCoding} />
            )}
            {!result && !answeredMap[problem.id] && (
              <Button
                type="button"
                size="sm"
                disabled={submitting || answerInput.trim().length === 0}
                onClick={() => void handleOptionClick(answerInput.trim())}
              >
                {submitting ? `${t(isCoding ? "quiz.coding.submitting" : "quiz.text.submitting")}...` : t(isCoding ? "quiz.coding.submit" : "quiz.text.submit")}
              </Button>
            )}
          </div>
        ) : optionKeys.length > 0 ? (
          <div className="space-y-3">
            {isMultiSelect && <p className="text-xs text-muted-foreground">{t("quiz.multiSelectHint")}</p>}
            <QuizOptions
              optionKeys={optionKeys}
              options={resolvedOptions}
              selectedOption={answeredMap[problem.id] ?? selectedOption}
              multiple={isMultiSelect}
              selectedOptions={multiSelection}
              disabled={!!answeredMap[problem.id]}
              result={result}
              submitting={submitting}
              onOptionClick={isMultiSelect ? (key) => {
                if (result || submitting || answeredMap[problem.id]) return;
                setSelectedOptions((keys) => keys.includes(key) ? keys.filter((item) => item !== key) : [...keys, key]);
              } : handleOptionClick}
            />
            {isMultiSelect && !result && !answeredMap[problem.id] && (
              <Button
                type="button"
                size="sm"
                disabled={submitting || selectedOptions.length === 0}
                onClick={() => void handleOptionClick(optionKeys.filter((key) => selectedOptions.includes(key)).join(","))}
              >
                {submitting ? `${t("quiz.text.submitting")}...` : t("quiz.text.submit")}
              </Button>
            )}
          </div>
        ) : (
          <div className="rounded-lg border border-border/60 bg-muted/30 p-3 text-xs text-muted-foreground">
            {t("quiz.unsupportedTypeHint")}
          </div>
        )}

        {submitError && (
          <p role="alert" className="text-xs text-destructive mt-2">{submitError}</p>
        )}

        {result ? <QuizResult result={result} /> : null}
      </div>

      <div className="flex items-center justify-between px-3 py-2 border-t border-border/60 shrink-0">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={submitting || safeIdx === 0}
          onClick={() => setCurrentIdx((i) => Math.max(0, i - 1))}
        >
          {t("quiz.prev")}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={submitting || safeIdx >= problems.length - 1}
          onClick={() => setCurrentIdx((i) => Math.min(problems.length - 1, i + 1))}
        >
          {t("quiz.next")}
        </Button>
      </div>

      <QuizEditDialog
        open={editOpen}
        detail={editDetail}
        loading={editLoading}
        onOpenChange={setEditOpen}
        onSaved={handleProblemSaved}
      />

      <QuizManageDialog
        open={manageOpen}
        problems={problems}
        onOpenChange={setManageOpen}
        onBatchArchived={applyRemovedIds}
      />

      <Dialog open={deleteConfirmId !== null} onOpenChange={(open) => !open && setDeleteConfirmId(null)}>
        <DialogContent data-testid="quiz-delete-dialog">
          <DialogHeader>
            <DialogTitle>{t("quiz.delete.confirmTitle")}</DialogTitle>
            <DialogDescription>{t("quiz.delete.confirmDesc")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteConfirmId(null)} disabled={deleting}>
              {t("general.cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              data-testid="quiz-delete-confirm-btn"
              onClick={() => void handleConfirmDelete()}
              disabled={deleting}
            >
              {deleting ? t("quiz.delete.deleting") : t("quiz.delete.confirmAction")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
