"use client";

import { AlertTriangle, BookCheck, BookX, CheckCircle2, FileCheck2, PauseCircle, PlayCircle } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type { QuizProblem, UserDecidableCoverageStatus } from "@/lib/api";

interface QuizCoverageBannerProps {
  problem: QuizProblem;
  updating: boolean;
  onDecide: (status: UserDecidableCoverageStatus) => void;
  resumingReview?: boolean;
  onResumeReview?: () => void;
}

export function QuizCoverageBanner({
  problem,
  updating,
  onDecide,
  resumingReview = false,
  onResumeReview,
}: QuizCoverageBannerProps) {
  const t = useT();
  const isImported = problem.source_category === "imported" || problem.source === "imported";
  const coverage = problem.note_coverage ?? null;
  const isSuspended = problem.review_suspended === true;
  const displayReason =
    coverage?.note &&
    coverage.note !== "no_course_notes" &&
    coverage.note !== "no_extractable_concepts"
      ? coverage.note
      : null;

  if (!isImported && !coverage && !isSuspended) {
    return null;
  }

  return (
    <div className="space-y-2" data-testid="quiz-source-coverage">
      <div className="flex flex-wrap items-center gap-1.5">
        {isImported ? (
          <Badge
            variant="outline"
            className="text-[10px] border-brand/40 bg-brand/10 text-brand font-medium"
            data-testid="quiz-source-badge"
          >
            <FileCheck2 className="size-3 mr-1" />
            {t("quiz.source.imported")} · {problem.source_weight ?? 1.5}x
          </Badge>
        ) : null}

        {coverage?.status === "covered" ? (
          <Badge
            variant="outline"
            className="text-[10px] border-green-500/40 bg-green-500/10 text-green-700 dark:text-green-400"
            data-testid="quiz-coverage-badge"
            title={
              [coverage.matched_node_titles?.join(", "), displayReason]
                .filter(Boolean)
                .join(" — ") || undefined
            }
          >
            <CheckCircle2 className="size-3 mr-1" />
            {t("quiz.coverage.covered")}
            {coverage.matched_node_titles?.[0] ? ` · ${coverage.matched_node_titles[0]}` : ""}
          </Badge>
        ) : null}

        {coverage?.status === "out_of_scope" ? (
          <Badge
            variant="outline"
            className="text-[10px] border-border bg-muted text-muted-foreground"
            data-testid="quiz-coverage-badge"
          >
            <BookX className="size-3 mr-1" />
            {t("quiz.coverage.outOfScope")}
          </Badge>
        ) : null}

        {coverage?.status === "missing_note" ? (
          <Badge
            variant="outline"
            className="text-[10px] border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
            data-testid="quiz-coverage-badge"
          >
            <AlertTriangle className="size-3 mr-1" />
            {t("quiz.coverage.missingNote")}
          </Badge>
        ) : null}

        {isSuspended ? (
          <>
            <Badge
              variant="outline"
              className="text-[10px] border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
              data-testid="quiz-suspended-badge"
            >
              <PauseCircle className="size-3 mr-1" />
              {t("quiz.srs.suspendedBadge")}
            </Badge>
            {onResumeReview ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-5 px-2 text-[10px]"
                disabled={resumingReview}
                data-testid="quiz-resume-review-btn"
                onClick={onResumeReview}
              >
                <PlayCircle className="size-3 mr-1" />
                {t("quiz.srs.resumeAction")}
              </Button>
            ) : null}
          </>
        ) : null}
      </div>

      {coverage && coverage.status === "uncovered" ? (
        <div
          className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 space-y-2"
          data-testid="quiz-coverage-alert"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle className="size-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
            <div className="space-y-1 min-w-0 flex-1">
              <p className="text-xs font-medium text-foreground">
                {t("quiz.coverage.uncoveredTitle")}
              </p>
              {coverage.missing_concepts && coverage.missing_concepts.length > 0 ? (
                <p className="text-[11px] text-muted-foreground">
                  {t("quiz.coverage.missingConcepts")}: {coverage.missing_concepts.join("、")}
                </p>
              ) : null}
              {displayReason ? (
                <p className="text-[11px] text-muted-foreground/90" data-testid="quiz-coverage-reason">
                  {displayReason}
                </p>
              ) : null}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={updating}
              data-testid="quiz-mark-out-of-scope"
              onClick={() => onDecide("out_of_scope")}
            >
              <BookX className="size-3 mr-1" />
              {t("quiz.coverage.markOutOfScope")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              disabled={updating}
              data-testid="quiz-mark-missing-note"
              onClick={() => onDecide("missing_note")}
            >
              <AlertTriangle className="size-3 mr-1" />
              {t("quiz.coverage.markMissingNote")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 text-xs text-muted-foreground"
              disabled={updating}
              data-testid="quiz-mark-covered"
              onClick={() => onDecide("covered")}
            >
              <BookCheck className="size-3 mr-1" />
              {t("quiz.coverage.markCovered")}
            </Button>
          </div>
        </div>
      ) : null}

      {coverage && (coverage.status === "out_of_scope" || coverage.status === "missing_note") ? (
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          <span>
            {coverage.status === "missing_note"
              ? t("quiz.coverage.missingNoteHint")
              : t("quiz.coverage.outOfScopeHint")}
          </span>
          <button
            type="button"
            disabled={updating}
            className="text-brand hover:underline disabled:opacity-50"
            onClick={() => onDecide(coverage.status === "missing_note" ? "out_of_scope" : "missing_note")}
          >
            {coverage.status === "missing_note"
              ? t("quiz.coverage.switchToOutOfScope")
              : t("quiz.coverage.switchToMissingNote")}
          </button>
          <button
            type="button"
            disabled={updating}
            className="text-muted-foreground hover:text-foreground hover:underline disabled:opacity-50"
            onClick={() => onDecide("covered")}
          >
            {t("quiz.coverage.markCovered")}
          </button>
        </div>
      ) : null}
    </div>
  );
}
