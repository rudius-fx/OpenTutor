"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import {
  abandonQuizRound,
  applyProblemSrsAction,
  archiveProblem,
  batchCompleteCourseSolutions,
  checkCourseNoteCoverage,
  extractQuiz,
  generateProblemExplanation,
  getActiveQuizRound,
  getProblemCode,
  getProblemDetail,
  listPastQuizRounds,
  listProblems,
  reconcileCourseChapters,
  startQuizRound,
  submitAnswer,
  updateProblemCoverage,
  type AnswerResult,
  type CoverageFilterStatus,
  type ExecutionEvidencePayload,
  type ProblemSourceCategory,
  type ProblemSrsAction,
  type QuizProblem,
  type QuizProblemDetail,
  type QuizRoundDetail,
  type QuizRoundSummary,
  type UserDecidableCoverageStatus,
} from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";
import type { BlockType } from "@/lib/block-system/types";
import { getUnlockContext, updateUnlockContext } from "@/lib/block-system/feature-unlock";

export type QuizSourceFilter = "all" | ProblemSourceCategory;
export type QuizCoverageFilter = "all" | CoverageFilterStatus;

export interface UseQuizSessionOptions {
  courseId: string;
  initialProblemId?: string;
  contentNodeId?: string;
  includeDescendants?: boolean;
  onExtractOverride?: () => Promise<void>;
  focusNewestTrigger?: number;
  modeHint?: "course_following" | "self_paced" | "exam_prep" | "maintenance";
  difficultyHint?: "easy" | "medium" | "hard";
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

export function useQuizSession({
  courseId,
  initialProblemId,
  contentNodeId,
  includeDescendants = true,
  onExtractOverride,
  focusNewestTrigger = 0,
  modeHint,
  difficultyHint,
}: UseQuizSessionOptions) {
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
  const [generateError, setGenerateError] = useState<string | null>(null);
  const [selectedOption, setSelectedOption] = useState<string | null>(null);
  const [selectedOptions, setSelectedOptions] = useState<string[]>([]);
  const [answerInput, setAnswerInput] = useState<string>("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [result, setResult] = useState<AnswerResult | null>(null);
  const [score, setScore] = useState({ correct: 0, total: 0 });
  const [answeredMap, setAnsweredMap] = useState<Record<string, string>>({});
  const [answeredResults, setAnsweredResults] = useState<Record<string, boolean>>({});
  const [activeRound, setActiveRound] = useState<QuizRoundDetail | null>(null);
  const [pastRounds, setPastRounds] = useState<QuizRoundSummary[]>([]);
  const [roundActionLoading, setRoundActionLoading] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);

  // Phase 2A / v0.8.4: 题源筛选、覆盖筛选、未归属筛选、章节智能匹配、按需解析、大题参考答案展开与导入弹窗
  const [sourceFilter, setSourceFilter] = useState<QuizSourceFilter>("all");
  const [coverageFilter, setCoverageFilter] = useState<QuizCoverageFilter>("all");
  const [unassignedOnly, setUnassignedOnly] = useState(false);
  const [reconcilingChapters, setReconcilingChapters] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [generatingExplanation, setGeneratingExplanation] = useState(false);
  const [updatingCoverageId, setUpdatingCoverageId] = useState<string | null>(null);
  const [updatingSrsId, setUpdatingSrsId] = useState<string | null>(null);
  const [checkingCoverage, setCheckingCoverage] = useState(false);
  const [completingSolutions, setCompletingSolutions] = useState(false);
  const [revealedDetail, setRevealedDetail] = useState<QuizProblemDetail | null>(null);
  const [revealingDetail, setRevealingDetail] = useState(false);
  const [problemCodes, setProblemCodes] = useState<Record<string, string>>({});
  const [loadingProblemCodeId, setLoadingProblemCodeId] = useState<string | null>(null);

  // 编辑 / 删除 / 批量管理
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
  const activeCourseIdRef = useRef(courseId);
  activeCourseIdRef.current = courseId;

  const hasActiveFilter =
    sourceFilter !== "all" || coverageFilter !== "all" || (!contentNodeId && unassignedOnly);

  if (focusNewestTrigger !== lastFocusTriggerRef.current) {
    lastFocusTriggerRef.current = focusNewestTrigger;
    pendingFocusNewestRef.current = true;
  }

  useEffect(() => {
    if (prevScopeKeyRef.current === scopeKey) return;
    prevScopeKeyRef.current = scopeKey;
    restoredRef.current = false;
    consecutiveWrongRef.current = 0;
    prevProblemIdsRef.current = new Set();
    pendingFocusNewestRef.current = false;
    setCurrentIdx(0);
    setSourceFilter("all");
    setCoverageFilter("all");
    setUnassignedOnly(false);
    setScore({ correct: 0, total: 0 });
    setAnsweredMap({});
    setAnsweredResults({});
    setActiveRound(null);
    setPastRounds([]);
    setHistoryOpen(false);
    setResult(null);
    setRevealedDetail(null);
    setSelectedOption(null);
    setSelectedOptions([]);
    setAnswerInput("");
    setSubmitError(null);
    setExtractStatus(null);
    setGenerateError(null);
  }, [scopeKey]);

  const hydrateFromRound = useCallback((round: QuizRoundDetail | null, items: QuizProblem[]) => {
    if (!round) return;
    const itemIds = new Set(items.map((item) => item.id));
    const nextAnswered: Record<string, string> = {};
    const nextResults: Record<string, boolean> = {};
    for (const rItem of round.items) {
      if (rItem.answered_at && itemIds.has(rItem.problem_id)) {
        nextAnswered[rItem.problem_id] = rItem.user_answer ?? "";
        if (typeof rItem.is_correct === "boolean") {
          nextResults[rItem.problem_id] = rItem.is_correct;
        }
      }
    }
    setAnsweredMap(nextAnswered);
    setAnsweredResults(nextResults);
    setScore(recomputeScore(nextAnswered, nextResults, { correct: round.correct_count, total: round.answered_count }));
  }, []);

  const refreshRounds = useCallback(async (itemsForHydration?: QuizProblem[]) => {
    const [activeRes, historyRes] = await Promise.allSettled([
      typeof getActiveQuizRound === "function" ? getActiveQuizRound(courseId, "quiz") : Promise.resolve(null),
      typeof listPastQuizRounds === "function" ? listPastQuizRounds(courseId, { limit: 10 }) : Promise.resolve([]),
    ]);
    const nextActive = activeRes.status === "fulfilled" ? activeRes.value : null;
    const nextHistory = historyRes.status === "fulfilled" && Array.isArray(historyRes.value) ? historyRes.value : [];
    setActiveRound(nextActive);
    setPastRounds(nextHistory);
    if (itemsForHydration) {
      hydrateFromRound(nextActive, itemsForHydration);
    }
    return nextActive;
  }, [courseId, hydrateFromRound]);

  const fetchData = useCallback(async () => {
    const reqId = ++requestIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const listOpts: Parameters<typeof listProblems>[1] = contentNodeId
        ? { limit: 200, contentNodeId, includeDescendants }
        : { limit: 200 };
      if (!contentNodeId && unassignedOnly) {
        listOpts.unassignedOnly = true;
      }
      if (sourceFilter !== "all") {
        listOpts.source = sourceFilter;
      }
      if (coverageFilter !== "all") {
        listOpts.coverageStatus = coverageFilter;
      }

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
        // 唯一真相在服务端：从后端轮次恢复未完成状态，不再读 24h localStorage 已答锁
        const nextActive = await refreshRounds(items);
        if (reqId !== requestIdRef.current) return;
        if (targetIdx >= 0) {
          setCurrentIdx(targetIdx);
        } else if (nextActive) {
          const firstUnanswered = nextActive.items.find((it) => !it.answered_at);
          const resumeIdx = firstUnanswered
            ? items.findIndex((item) => item.id === firstUnanswered.problem_id)
            : -1;
          setCurrentIdx(resumeIdx >= 0 ? resumeIdx : 0);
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
      } else if (hasActiveFilter) {
        setCurrentIdx(0);
      } else {
        setCurrentIdx((prev) => Math.min(prev, Math.max(0, items.length - 1)));
      }
    } catch (error) {
      if (reqId !== requestIdRef.current) return;
      setProblems([]);
      setCurrentIdx(0);
      setLoadError((error as Error).message || t("quiz.loadFailed"));
    } finally {
      if (reqId === requestIdRef.current) {
        setLoading(false);
      }
    }
  }, [
    courseId,
    contentNodeId,
    includeDescendants,
    initialProblemId,
    sourceFilter,
    coverageFilter,
    unassignedOnly,
    hasActiveFilter,
    refreshRounds,
    t,
  ]);

  useEffect(() => {
    void fetchData();
  }, [fetchData, refreshKey, focusNewestTrigger]);

  const currentProblemId = problems[currentIdx]?.id ?? null;

  useEffect(() => {
    setResult(null);
    setRevealedDetail(null);
    setAnswerInput("");
    setSelectedOptions([]);
    setSubmitError(null);
    questionStartTimeRef.current = Date.now();
    setSelectedOption(currentProblemId && answeredMap[currentProblemId] ? answeredMap[currentProblemId] : null);
  }, [currentIdx, currentProblemId]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleExtract = async () => {
    if (onExtractOverride) {
      setExtracting(true);
      setExtractStatus(null);
      setGenerateError(null);
      try {
        await onExtractOverride();
      } catch (error) {
        setGenerateError(error instanceof Error ? error.message : "");
      } finally {
        setExtracting(false);
      }
      return;
    }

    setExtracting(true);
    setExtractStatus(null);
    setGenerateError(null);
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
      const message = error instanceof Error ? error.message : "";
      setGenerateError(message);
    } finally {
      setExtracting(false);
    }
  };

  const handleOptionClick = async (option: string, executionEvidence?: ExecutionEvidencePayload) => {
    const activeProblem = problems[currentIdx];
    if (!activeProblem || result || submitting) return;

    const problemId = activeProblem.id;
    if (answeredMap[problemId]) return;

    setSubmitError(null);
    setSelectedOption(option);
    setSubmitting(true);
    try {
      const answerTimeMs = Date.now() - questionStartTimeRef.current;
      const inActiveRound = Boolean(
        activeRound && activeRound.items.some((item) => item.problem_id === problemId),
      );
      const res = executionEvidence
        ? await submitAnswer(
            problemId,
            option,
            answerTimeMs,
            inActiveRound && activeRound ? activeRound.id : undefined,
            { executionEvidence },
          )
        : inActiveRound && activeRound
          ? await submitAnswer(problemId, option, answerTimeMs, activeRound.id)
          : await submitAnswer(problemId, option, answerTimeMs);
      setResult(res);
      if (res.explanation) {
        setProblems((prev) =>
          prev.map((item) => (item.id === problemId ? { ...item, has_explanation: true } : item)),
        );
      }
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

      if (res.round_progress) {
        if (res.round_progress.status === "completed") {
          toast.success(t("quiz.round.completed"));
          setActiveRound(null);
          void refreshRounds();
        } else if (activeRound) {
          const rp = res.round_progress;
          setActiveRound({
            ...activeRound,
            answered_count: rp.answered_count,
            correct_count: rp.correct_count,
            total_count: rp.total_count,
            items: activeRound.items.map((it) =>
              it.problem_id === problemId
                ? { ...it, user_answer: option, is_correct: res.is_correct, answered_at: new Date().toISOString() }
                : it,
            ),
          });
        }
      }

      const ctx = getUnlockContext(courseId, 0);
      updateUnlockContext(courseId, {
        practiceAttempts: ctx.practiceAttempts + 1,
        hasWrongAnswer: ctx.hasWrongAnswer || !res.is_correct,
      });

      if (!res.is_correct) {
        consecutiveWrongRef.current += 1;
        if (consecutiveWrongRef.current >= 3) {
          const store = useWorkspaceStore.getState();
          const blocks = store.spaceLayout.blocks;
          const hasWrongAnswersBlock = blocks.some((b) => b.type === "wrong_answers");
          if (!hasWrongAnswersBlock) {
            store.addBlock("wrong_answers", {}, "agent");
          } else {
            const wrongFirst = [
              "wrong_answers",
              ...blocks.filter((b) => b.type !== "wrong_answers").map((b) => b.type),
            ];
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

  const handleGenerateExplanation = async (problemId: string) => {
    if (generatingExplanation) return;
    setGeneratingExplanation(true);
    try {
      const res = await generateProblemExplanation(problemId, false);
      setResult((prev) => (prev ? { ...prev, explanation: res.explanation, explanation_cached: res.cached } : prev));
      setRevealedDetail((prev) =>
        prev && prev.id === problemId ? { ...prev, explanation: res.explanation, has_explanation: true } : prev,
      );
      setProblems((prev) =>
        prev.map((item) => (item.id === problemId ? { ...item, has_explanation: true } : item)),
      );
      toast.success(t("quiz.explanationGenerated"));
    } catch (error) {
      toast.error((error as Error).message || t("quiz.explanationGenerateFailed"));
    } finally {
      setGeneratingExplanation(false);
    }
  };

  const handleRevealFreeResponse = async (problemId: string) => {
    if (revealingDetail) return;
    setRevealingDetail(true);
    try {
      const detail = await getProblemDetail(problemId);
      setRevealedDetail(detail);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.edit.loadFailed"));
    } finally {
      setRevealingDetail(false);
    }
  };

  const handleFetchProblemCode = async (problemId: string): Promise<string | null> => {
    if (loadingProblemCodeId) return null;
    const cached = problemCodes[problemId];
    if (cached) {
      const cmd = `otp do ${cached}`;
      try {
        await navigator.clipboard?.writeText(cmd);
      } catch {
        // Clipboard API may be unavailable in non-HTTPS / test environments
      }
      toast.success(t("quiz.localCoding.copied").replace("{cmd}", cmd));
      return cached;
    }
    setLoadingProblemCodeId(problemId);
    try {
      const res = await getProblemCode(problemId);
      setProblemCodes((prev) => ({ ...prev, [problemId]: res.code }));
      const cmd = `otp do ${res.code}`;
      try {
        await navigator.clipboard?.writeText(cmd);
      } catch {
        // Best-effort clipboard copy
      }
      toast.success(t("quiz.localCoding.copied").replace("{cmd}", cmd));
      return res.code;
    } catch (error) {
      toast.error((error as Error).message || t("quiz.localCoding.codeFailed"));
      return null;
    } finally {
      setLoadingProblemCodeId(null);
    }
  };

  const handleUpdateCoverage = async (problemId: string, status: UserDecidableCoverageStatus) => {
    if (updatingCoverageId) return;
    setUpdatingCoverageId(problemId);
    try {
      const res = await updateProblemCoverage(problemId, status);
      setProblems((prev) =>
        prev.map((item) =>
          item.id === problemId
            ? {
                ...item,
                note_coverage: res.note_coverage,
                problem_metadata: {
                  ...(item.problem_metadata ?? {}),
                  note_coverage: res.note_coverage,
                },
              }
            : item,
        ),
      );
      toast.success(t("quiz.coverage.updated"));
    } catch (error) {
      toast.error((error as Error).message || t("quiz.coverage.updateFailed"));
    } finally {
      setUpdatingCoverageId(null);
    }
  };

  const handleProblemSrsAction = async (
    problemId: string,
    action: Extract<ProblemSrsAction, "suspend" | "resume">,
  ) => {
    if (updatingSrsId) return;
    setUpdatingSrsId(problemId);
    try {
      const res = await applyProblemSrsAction(problemId, action);
      setProblems((prev) =>
        prev.map((item) => {
          if (item.id !== problemId) return item;
          const nextMeta = { ...(item.problem_metadata ?? {}) };
          if (res.review_suspended) {
            nextMeta.review_suspended = true;
          } else {
            delete nextMeta.review_suspended;
            delete nextMeta.suspended_at;
          }
          return {
            ...item,
            review_suspended: res.review_suspended,
            problem_metadata: nextMeta,
          };
        }),
      );
      toast.success(
        action === "resume" ? t("quiz.srs.resumeSuccess") : t("today.runner.suspendSuccess"),
      );
    } catch (error) {
      toast.error((error as Error).message || t("today.runner.srsActionFailed"));
    } finally {
      setUpdatingSrsId(null);
    }
  };

  const handleBatchRecheckCoverage = async () => {
    if (checkingCoverage) return;
    setCheckingCoverage(true);
    try {
      const report = await checkCourseNoteCoverage(courseId);
      toast.success(
        t("quiz.coverage.recheckDone")
          .replace("{checked}", String(report.checked))
          .replace("{covered}", String(report.covered))
          .replace("{uncovered}", String(report.uncovered)),
      );
      await fetchData();
    } catch (error) {
      toast.error((error as Error).message || t("quiz.coverage.recheckFailed"));
    } finally {
      setCheckingCoverage(false);
    }
  };

  const handleReconcileChapters = async () => {
    if (reconcilingChapters) return;
    setReconcilingChapters(true);
    try {
      const report = await reconcileCourseChapters(courseId, {
        mode: "unassigned_only",
        useLlm: true,
      });
      toast.success(
        t("quiz.chapter.reconcileDone")
          .replace("{problems}", String(report.problems_assigned))
          .replace("{cards}", String(report.flashcards_assigned)),
      );
      await fetchData();
    } catch (error) {
      toast.error((error as Error).message || t("quiz.chapter.reconcileFailed"));
    } finally {
      setReconcilingChapters(false);
    }
  };

  const handleBatchCompleteSolutions = async () => {
    if (completingSolutions) return;
    const requestedCourseId = courseId;
    setCompletingSolutions(true);
    try {
      const report = await batchCompleteCourseSolutions(requestedCourseId);
      // 切课后忽略过期异步回调，防止跨课程污染状态
      if (activeCourseIdRef.current !== requestedCourseId) return;
      if (report.missing_found === 0) {
        toast.success(t("quiz.solutions.batchAllComplete"));
        return;
      }
      let msg = t("quiz.solutions.batchDone")
        .replace("{updated}", String(report.updated_problems))
        .replace("{answers}", String(report.filled_answers))
        .replace("{explanations}", String(report.filled_explanations));
      if ((report.remaining_missing ?? 0) > 0) {
        msg += t("quiz.solutions.batchRemainingSuffix").replace(
          "{remaining}",
          String(report.remaining_missing),
        );
      }
      toast.success(msg);
      if (report.updated_problems > 0) {
        setRevealedDetail(null);
        await fetchData();
      }
    } catch (error) {
      if (activeCourseIdRef.current !== requestedCourseId) return;
      toast.error((error as Error).message || t("quiz.solutions.batchFailed"));
    } finally {
      if (activeCourseIdRef.current === requestedCourseId) {
        setCompletingSolutions(false);
      }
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
              has_explanation: updated.has_explanation ?? Boolean(updated.explanation?.trim()),
              review_suspended: updated.review_suspended ?? item.review_suspended,
              problem_metadata: updated.problem_metadata ?? item.problem_metadata,
              note_coverage: updated.note_coverage ?? item.note_coverage,
            }
          : item,
      ),
    );
    const lockedInActiveRound = Boolean(
      activeRound?.items.some((item) => item.problem_id === updated.id && item.answered_at),
    );
    if (!lockedInActiveRound) {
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
        setRevealedDetail(null);
        setSelectedOption(null);
        setSelectedOptions([]);
        setAnswerInput("");
        setSubmitError(null);
      }
    }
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
    void refreshRounds();
  };

  const handleStartRound = async () => {
    if (roundActionLoading) return;
    setRoundActionLoading(true);
    try {
      const visibleIds = problems.map((p) => p.id);
      const started = await startQuizRound({
        course_id: courseId,
        kind: "quiz",
        content_node_id: contentNodeId ?? null,
        problem_ids: visibleIds.length > 0 ? visibleIds : undefined,
      });
      setActiveRound(started);
      setAnsweredMap({});
      setAnsweredResults({});
      setScore({ correct: 0, total: 0 });
      setResult(null);
      setSelectedOption(null);
      setSelectedOptions([]);
      setAnswerInput("");
      const firstId = started.items[0]?.problem_id;
      const firstIdx = firstId ? problems.findIndex((p) => p.id === firstId) : 0;
      setCurrentIdx(firstIdx >= 0 ? firstIdx : 0);
      toast.success(t("quiz.round.started").replace("{count}", String(started.total_count)));
    } catch (error) {
      toast.error((error as Error).message || t("quiz.round.failed"));
    } finally {
      setRoundActionLoading(false);
    }
  };

  const handleAbandonRound = async () => {
    if (!activeRound || roundActionLoading) return;
    setRoundActionLoading(true);
    try {
      await abandonQuizRound(activeRound.id);
      setActiveRound(null);
      setAnsweredMap({});
      setAnsweredResults({});
      setScore({ correct: 0, total: 0 });
      setResult(null);
      setSelectedOption(null);
      toast.success(t("quiz.round.abandoned"));
      await refreshRounds();
    } catch (error) {
      toast.error((error as Error).message || t("quiz.round.failed"));
    } finally {
      setRoundActionLoading(false);
    }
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

  const handleResetFilters = () => {
    setSourceFilter("all");
    setCoverageFilter("all");
    setUnassignedOnly(false);
  };

  const handleImported = async () => {
    pendingFocusNewestRef.current = true;
    await fetchData();
  };

  return {
    problems,
    currentIdx,
    setCurrentIdx,
    loading,
    submitting,
    extracting,
    extractStatus,
    generateError,
    selectedOption,
    selectedOptions,
    setSelectedOptions,
    answerInput,
    setAnswerInput,
    submitError,
    loadError,
    result,
    score,
    answeredMap,
    answeredResults,
    activeRound,
    pastRounds,
    roundActionLoading,
    historyOpen,
    setHistoryOpen,
    handleStartRound,
    handleAbandonRound,
    sourceFilter,
    setSourceFilter,
    coverageFilter,
    setCoverageFilter,
    unassignedOnly,
    setUnassignedOnly,
    reconcilingChapters,
    handleReconcileChapters,
    hasActiveFilter,
    handleResetFilters,
    importOpen,
    setImportOpen,
    handleImported,
    generatingExplanation,
    handleGenerateExplanation,
    updatingCoverageId,
    handleUpdateCoverage,
    updatingSrsId,
    handleProblemSrsAction,
    checkingCoverage,
    handleBatchRecheckCoverage,
    completingSolutions,
    handleBatchCompleteSolutions,
    revealedDetail,
    revealingDetail,
    handleRevealFreeResponse,
    problemCodes,
    loadingProblemCodeId,
    handleFetchProblemCode,
    editOpen,
    setEditOpen,
    editLoading,
    editDetail,
    deleteConfirmId,
    setDeleteConfirmId,
    deleting,
    manageOpen,
    setManageOpen,
    fetchData,
    handleExtract,
    handleOptionClick,
    handleOpenEdit,
    handleProblemSaved,
    applyRemovedIds,
    handleConfirmDelete,
  };
}
