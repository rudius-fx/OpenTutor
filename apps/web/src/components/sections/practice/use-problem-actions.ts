"use client";

import { useCallback, useState } from "react";
import { toast } from "sonner";
import {
  applyProblemSrsAction as defaultApplySrsAction,
  generateProblemExplanation as defaultGenerateExplanation,
  type GenerateExplanationResult,
  type ProblemSrsAction,
  type ProblemSrsActionOptions,
  type ProblemSrsActionResult,
} from "@/lib/api/practice";
import { useT } from "@/lib/i18n-context";

export interface UseProblemActionsOptions {
  /** 允许调用方注入已从 barrel 导入的 API 函数，便于各视图单测保持原有 mock 边界。 */
  applySrsActionFn?: (
    problemId: string,
    action: ProblemSrsAction,
    options?: ProblemSrsActionOptions,
  ) => Promise<ProblemSrsActionResult>;
  generateExplanationFn?: (problemId: string, force?: boolean) => Promise<GenerateExplanationResult>;
}

/**
 * 共享题目级 SRS 动作（太简单 / 暂停 / 恢复）与 AI 解析生成 Hook，
 * 供 BankPracticeRunner 与 TodaySessionRunner 复用。
 */
export function useProblemActions(options: UseProblemActionsOptions = {}) {
  const t = useT();
  const applyFn = options.applySrsActionFn ?? defaultApplySrsAction;
  const explainFn = options.generateExplanationFn ?? defaultGenerateExplanation;

  const [srsActing, setSrsActing] = useState(false);
  const [generatingExplanation, setGeneratingExplanation] = useState(false);

  const runSrsAction = useCallback(
    async (
      problemId: string,
      action: ProblemSrsAction,
      actionOptions?: ProblemSrsActionOptions,
    ): Promise<ProblemSrsActionResult | null> => {
      if (srsActing) return null;
      setSrsActing(true);
      try {
        const res = actionOptions
          ? await applyFn(problemId, action, actionOptions)
          : await applyFn(problemId, action);
        if (action === "easy") {
          toast.success(
            res.skipped_same_day
              ? t("today.runner.easySkippedSameDay")
              : t("today.runner.easySuccess"),
          );
        } else if (action === "suspend") {
          toast.success(t("today.runner.suspendSuccess"));
        } else {
          toast.success(t("quiz.srs.resumeSuccess"));
        }
        return res;
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("today.runner.srsActionFailed"));
        return null;
      } finally {
        setSrsActing(false);
      }
    },
    [applyFn, srsActing, t],
  );

  const runGenerateExplanation = useCallback(
    async (
      problemId: string,
      force?: boolean,
    ): Promise<GenerateExplanationResult | null> => {
      if (generatingExplanation) return null;
      setGeneratingExplanation(true);
      try {
        return await explainFn(problemId, force);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("quiz.explanationGenerateFailed"));
        return null;
      } finally {
        setGeneratingExplanation(false);
      }
    },
    [explainFn, generatingExplanation, t],
  );

  return {
    srsActing,
    generatingExplanation,
    runSrsAction,
    runGenerateExplanation,
  };
}
