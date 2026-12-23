"use client";

import type { ContentNode, QuestionBankItem, SourceLabelItem } from "@/lib/api";
import { ProblemDetailDrawer } from "@/components/problem-bank";

interface BankDetailDrawerProps {
  courseId: string;
  problemId: string | null;
  bankItem?: QuestionBankItem | null;
  chapters: ContentNode[];
  sourceLabels: SourceLabelItem[];
  readOnly?: boolean;
  isGuest?: boolean;
  onOpenMountedSets?: () => void;
  onSourceLabelsUpdated: (labels: SourceLabelItem[]) => void;
  onForked?: (newSetId: string, focusedNewProblemId?: string | null) => void;
  onClose: () => void;
  onUpdated: () => void;
}

/**
 * 课程题库详情抽屉薄适配层（v0.47.0 统一委托至共享 z-50 ProblemDetailDrawer）。
 */
export function BankDetailDrawer({
  courseId,
  problemId,
  bankItem = null,
  chapters,
  sourceLabels,
  readOnly = false,
  isGuest = false,
  onSourceLabelsUpdated,
  onForked,
  onClose,
  onUpdated,
}: BankDetailDrawerProps) {
  return (
    <ProblemDetailDrawer
      mode="course"
      open={Boolean(problemId)}
      problemId={problemId}
      bankItem={bankItem}
      courseId={courseId}
      courseChapters={chapters}
      sourceLabels={sourceLabels}
      readOnly={readOnly}
      isGuest={isGuest}
      onSourceLabelsUpdated={onSourceLabelsUpdated}
      onForked={onForked}
      onClose={onClose}
      onUpdated={onUpdated}
    />
  );
}
