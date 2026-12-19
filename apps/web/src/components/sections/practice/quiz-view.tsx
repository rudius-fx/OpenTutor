"use client";

import { useState } from "react";
import { Copy, Eye, FolderSync, ListChecks, Pencil, RefreshCw, Sparkles, Terminal, Trash2, Upload } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeConfig } from "@/lib/question-types";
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
import { AiFeatureBlocked } from "@/components/shared/ai-feature-blocked";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { BlockSkeleton } from "@/components/shared/block-skeleton";
import { parseChoiceAnswer } from "./quiz-options";
import { QuestionInputRenderer } from "./question-input-renderer";
import { QuizResult } from "./quiz-result";
import { QuizEditDialog } from "./quiz-edit-dialog";
import { QuizManageDialog } from "./quiz-manage-dialog";
import { QuizImportDialog } from "./quiz-import-dialog";
import { QuizCoverageBanner } from "./quiz-coverage-banner";
import { useQuizSession } from "./use-quiz-session";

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
  const session = useQuizSession({
    courseId,
    initialProblemId,
    contentNodeId,
    includeDescendants,
    onExtractOverride,
    focusNewestTrigger,
    modeHint,
    difficultyHint,
  });

  const [pasteDraft, setPasteDraft] = useState<{
    problemId: string | null;
    open: boolean;
    passed: string;
    total: string;
    stdout: string;
  }>({ problemId: null, open: false, passed: "", total: "", stdout: "" });

  if (session.loading) {
    return (
      <div data-testid="quiz-panel">
        <BlockSkeleton type="quiz" />
      </div>
    );
  }

  if (session.loadError) {
    return (
      <div
        className="flex-1 flex flex-col items-center justify-center p-8 text-center"
        data-testid="quiz-panel"
        role="alert"
      >
        <h3 className="text-sm font-medium mb-1">{t("quiz.title")}</h3>
        <p className="text-xs text-destructive" data-testid="quiz-load-error">{t("quiz.loadFailed")}</p>
        <p className="mt-1 text-xs text-muted-foreground max-w-xs">{session.loadError}</p>
        <Button className="mt-3" size="sm" variant="outline" onClick={() => void session.fetchData()}>
          {t("quiz.retry")}
        </Button>
      </div>
    );
  }

  const filterBar = (
    <div
      className="flex flex-wrap items-center gap-1 px-3 py-1.5 border-b border-border/50 bg-muted/15 shrink-0"
      data-testid="quiz-filter-bar"
    >
      <button
        type="button"
        onClick={session.handleResetFilters}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          !session.hasActiveFilter
            ? "bg-primary text-primary-foreground font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="quiz-filter-all"
      >
        {t("quiz.source.all")}
      </button>
      <button
        type="button"
        onClick={() => {
          session.setSourceFilter("imported");
          session.setCoverageFilter("all");
        }}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          session.sourceFilter === "imported" && session.coverageFilter === "all"
            ? "bg-primary text-primary-foreground font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="quiz-filter-imported"
      >
        {t("quiz.source.imported")}
      </button>
      <button
        type="button"
        onClick={() => {
          session.setSourceFilter("ai_generated");
          session.setCoverageFilter("all");
        }}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          session.sourceFilter === "ai_generated" && session.coverageFilter === "all"
            ? "bg-primary text-primary-foreground font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="quiz-filter-ai"
      >
        {t("quiz.source.ai")}
      </button>
      <button
        type="button"
        onClick={() => {
          session.setSourceFilter("imported");
          session.setCoverageFilter("uncovered");
        }}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          session.coverageFilter === "uncovered"
            ? "bg-amber-600 text-white font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="quiz-filter-uncovered"
      >
        {t("quiz.coverage.filterNeedsReview")}
      </button>
      {!contentNodeId ? (
        <button
          type="button"
          onClick={() => session.setUnassignedOnly((prev) => !prev)}
          className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
            session.unassignedOnly
              ? "bg-primary text-primary-foreground font-medium"
              : "text-muted-foreground hover:bg-muted"
          }`}
          data-testid="quiz-filter-unassigned"
        >
          {t("quiz.chapter.unassignedFilter")}
        </button>
      ) : null}

      <div className="ml-auto flex items-center gap-1">
        {!contentNodeId ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-[11px] text-muted-foreground hover:text-foreground"
            disabled={session.reconcilingChapters || session.submitting}
            title={t("quiz.chapter.reconcileAction")}
            data-testid="quiz-reconcile-chapters-btn"
            onClick={() => void session.handleReconcileChapters()}
          >
            <FolderSync className={`size-3 mr-1 ${session.reconcilingChapters ? "animate-spin" : ""}`} />
            {t("quiz.chapter.reconcileAction")}
          </Button>
        ) : null}
        {aiActionsEnabled ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-[11px] text-muted-foreground hover:text-foreground"
            disabled={
              session.completingSolutions ||
              session.submitting ||
              (!session.hasActiveFilter && session.problems.length === 0)
            }
            title={t("quiz.solutions.batchAction")}
            data-testid="quiz-batch-complete-solutions-btn"
            onClick={() => void session.handleBatchCompleteSolutions()}
          >
            <Sparkles className={`size-3 mr-1 ${session.completingSolutions ? "animate-pulse" : ""}`} />
            {t("quiz.solutions.batchAction")}
          </Button>
        ) : null}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-6 px-2 text-[11px] text-muted-foreground hover:text-foreground"
          disabled={session.checkingCoverage || session.submitting}
          title={t("quiz.coverage.recheckAction")}
          data-testid="quiz-recheck-coverage-btn"
          onClick={() => void session.handleBatchRecheckCoverage()}
        >
          <RefreshCw className={`size-3 mr-1 ${session.checkingCoverage ? "animate-spin" : ""}`} />
          {t("quiz.coverage.recheckAction")}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-6 px-2 text-[11px]"
          disabled={session.submitting}
          data-testid="quiz-import-btn"
          onClick={() => session.setImportOpen(true)}
        >
          <Upload className="size-3 mr-1" />
          {t("quiz.import.action")}
        </Button>
      </div>
    </div>
  );

  if (session.problems.length === 0) {
    return (
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="quiz-panel">
        {filterBar}
        <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
          {session.hasActiveFilter ? (
            <>
              <h3 className="text-sm font-medium mb-1">{t("quiz.filter.emptyTitle")}</h3>
              <p className="text-xs text-muted-foreground max-w-xs">{t("quiz.filter.emptyDesc")}</p>
              <Button
                className="mt-3"
                size="sm"
                variant="outline"
                data-testid="quiz-filter-reset-btn"
                onClick={session.handleResetFilters}
              >
                {t("quiz.filter.reset")}
              </Button>
            </>
          ) : (
            <>
              <h3 className="text-sm font-medium mb-1">{t("quiz.title")}</h3>
              <p className="text-xs text-muted-foreground max-w-xs">
                {contentNodeId ? t("quiz.emptyChapter") : t("quiz.empty")}
              </p>
              {!aiActionsEnabled ? <AiFeatureBlocked compact className="mt-3 w-full max-w-sm text-left" /> : null}
              <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                <Button size="sm" onClick={() => void session.handleExtract()} disabled={!aiActionsEnabled || session.extracting}>
                  {session.extracting ? `${t("quiz.generating")}...` : t("quiz.generate")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => session.setImportOpen(true)}>
                  <Upload className="size-3.5 mr-1" />
                  {t("quiz.import.action")}
                </Button>
              </div>
              {session.generateError !== null ? (
                <div role="alert" data-testid="quiz-generate-error" className="mt-3 max-w-xs">
                  <p className="text-xs text-destructive">{t("quiz.generateFailed")}</p>
                  {session.generateError ? <p className="mt-1 text-xs text-muted-foreground">{session.generateError}</p> : null}
                </div>
              ) : null}
              {session.extractStatus ? (
                <p role="status" aria-live="polite" className="mt-3 text-xs text-muted-foreground" data-testid="quiz-extract-status">
                  {session.extractStatus}
                </p>
              ) : null}
            </>
          )}
        </div>

        <QuizImportDialog
          open={session.importOpen}
          courseId={courseId}
          contentNodeId={contentNodeId}
          aiActionsEnabled={aiActionsEnabled}
          onOpenChange={session.setImportOpen}
          onImported={session.handleImported}
        />
      </div>
    );
  }

  const safeIdx = Math.min(session.currentIdx, session.problems.length - 1);
  const problem = session.problems[safeIdx];

  const accuracy = session.score.total > 0 ? Math.round((session.score.correct / session.score.total) * 100) : null;
  const difficultyLayer = problem.difficulty_layer ?? null;
  const metadata = (problem.problem_metadata ?? {}) as Record<string, unknown>;
  const coreConcept = typeof metadata.core_concept === "string" ? metadata.core_concept : null;
  const bloomLevel = typeof metadata.bloom_level === "string" ? metadata.bloom_level : null;
  const isCodingProblem = getQuestionTypeConfig(problem.question_type).canonical === "coding";
  const problemCode =
    session.problemCodes[problem.id] ??
    (typeof metadata.problem_code === "string" ? metadata.problem_code : null);
  const currentPaste =
    pasteDraft.problemId === problem.id
      ? pasteDraft
      : { problemId: problem.id, open: false, passed: "", total: "", stdout: "" };
  const pastePanelOpen = currentPaste.open;
  const pastePassed = currentPaste.passed;
  const pasteTotal = currentPaste.total;
  const pasteStdout = currentPaste.stdout;
  const parsedPassed = Number.parseInt(pastePassed, 10);
  const parsedTotal = Number.parseInt(pasteTotal, 10);
  const isPasteEvidenceValid =
    Number.isInteger(parsedPassed) &&
    Number.isInteger(parsedTotal) &&
    parsedTotal >= 1 &&
    parsedPassed >= 0 &&
    parsedPassed <= parsedTotal;
  const multiSelection = session.answeredMap[problem.id]
    ? parseChoiceAnswer(session.answeredMap[problem.id])
    : session.selectedOptions;

  return (
    <div role="form" aria-label={t("quiz.ariaLabel")} className="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="quiz-panel">
      <div className="flex items-center gap-1.5 px-3 py-2 border-b border-border/60 shrink-0">
        {accuracy !== null ? <Badge variant="outline">{accuracy}%</Badge> : null}
        {Object.keys(session.answeredMap).length > 0 ? (
          <Badge variant="outline" className="text-muted-foreground">
            {session.score.total}/{Object.keys(session.answeredMap).length}
          </Badge>
        ) : null}
        <span className="ml-auto text-xs text-muted-foreground">
          {t("quiz.question")} {safeIdx + 1} {t("quiz.of")} {session.problems.length}
        </span>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-xs h-6 px-1.5 text-muted-foreground hover:text-foreground"
          title={t("quiz.manage.action")}
          aria-label={t("quiz.manage.action")}
          data-testid="quiz-manage-btn"
          disabled={session.submitting}
          onClick={() => session.setManageOpen(true)}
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
            aria-label={t(session.extracting ? "quiz.generating" : "quiz.generate")}
            disabled={session.extracting || session.submitting}
            onClick={() => void session.handleExtract()}
          >
            {session.extracting ? "..." : `+ ${t("quiz.generateMore")}`}
          </Button>
        ) : null}
      </div>

      {filterBar}

      <div
        className="flex flex-wrap items-center gap-1.5 px-3 py-1.5 border-b border-border/40 bg-muted/20 text-xs shrink-0"
        data-testid="quiz-round-bar"
      >
        {session.activeRound ? (
          <>
            <Badge variant="secondary" className="text-[11px]">
              {t("quiz.round.progress")
                .replace("{answered}", String(session.activeRound.answered_count))
                .replace("{total}", String(session.activeRound.total_count))}
            </Badge>
            {contentNodeId &&
            session.activeRound.content_node_id &&
            session.activeRound.content_node_id !== contentNodeId ? (
              <span className="text-[11px] text-amber-600 dark:text-amber-400">
                {t("quiz.round.otherScope")}
              </span>
            ) : null}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-6 px-2 text-[11px] text-muted-foreground hover:text-destructive"
              disabled={session.roundActionLoading || session.submitting}
              onClick={() => void session.handleAbandonRound()}
            >
              {t("quiz.round.abandon")}
            </Button>
          </>
        ) : (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-6 px-2 text-[11px]"
            data-testid="quiz-start-round-btn"
            disabled={session.roundActionLoading || session.submitting || session.problems.length === 0}
            onClick={() => void session.handleStartRound()}
          >
            {t("quiz.round.start")}
          </Button>
        )}
        {session.pastRounds.length > 0 ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="ml-auto h-6 px-2 text-[11px] text-muted-foreground"
            data-testid="quiz-past-rounds-toggle"
            onClick={() => session.setHistoryOpen((prev) => !prev)}
          >
            {t("quiz.round.history").replace("{count}", String(session.pastRounds.length))}
          </Button>
        ) : null}
      </div>

      {session.historyOpen && session.pastRounds.length > 0 ? (
        <div
          className="px-3 py-2 border-b border-border/40 bg-muted/10 space-y-1 max-h-32 overflow-y-auto text-xs shrink-0"
          data-testid="quiz-past-rounds-list"
        >
          {session.pastRounds.map((item) => (
            <div key={item.id} className="flex items-center justify-between gap-2 text-[11px]">
              <span className="text-muted-foreground">
                {item.status === "completed"
                  ? t("quiz.round.statusCompleted")
                  : t("quiz.round.statusAbandoned")}
              </span>
              <span className="font-medium">
                {item.correct_count}/{item.total_count}
              </span>
            </div>
          ))}
        </div>
      ) : null}

      {session.problems.length > 1 ? (
        <div
          className="flex items-center gap-1 px-3 py-1.5 border-b border-border/40 overflow-x-auto scrollbar-thin shrink-0"
          data-testid="quiz-jump-bar"
          aria-label={t("quiz.jumpBarLabel")}
        >
          {session.problems.map((item, idx) => {
            const isCurrent = idx === safeIdx;
            const hasResult = item.id in session.answeredResults;
            const isCorrect = session.answeredResults[item.id];
            let pillClass = "border-border bg-background text-muted-foreground hover:border-primary/40";
            if (isCurrent) {
              pillClass = "border-primary bg-primary text-primary-foreground font-semibold";
            } else if (hasResult && isCorrect) {
              pillClass = "border-green-500/40 bg-green-500/15 text-green-700 dark:text-green-400";
            } else if (hasResult && !isCorrect) {
              pillClass = "border-destructive/40 bg-destructive/15 text-destructive";
            }
            return (
              <button
                key={item.id}
                type="button"
                disabled={session.submitting}
                onClick={() => session.setCurrentIdx(idx)}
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
        {session.generateError !== null ? (
          <div role="alert" data-testid="quiz-generate-error" className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2">
            <p className="text-xs text-destructive">{t("quiz.generateFailed")}</p>
            {session.generateError ? <p className="mt-1 text-xs text-muted-foreground">{session.generateError}</p> : null}
          </div>
        ) : null}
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
              onClick={() => void session.handleOpenEdit(problem.id)}
              disabled={session.submitting}
              title={t("quiz.edit.action")}
              aria-label={t("quiz.edit.action")}
              data-testid="quiz-edit-btn"
              className="rounded-md p-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors disabled:opacity-40"
            >
              <Pencil className="size-3.5" />
            </button>
            <button
              type="button"
              onClick={() => session.setDeleteConfirmId(problem.id)}
              disabled={session.submitting}
              title={t("quiz.delete.action")}
              aria-label={t("quiz.delete.action")}
              data-testid="quiz-delete-btn"
              className="rounded-md p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-colors disabled:opacity-40"
            >
              <Trash2 className="size-3.5" />
            </button>
          </div>
        </div>

        <QuizCoverageBanner
          problem={problem}
          updating={session.updatingCoverageId === problem.id}
          onDecide={(status) => void session.handleUpdateCoverage(problem.id, status)}
          resumingReview={session.updatingSrsId === problem.id}
          onResumeReview={() => void session.handleProblemSrsAction(problem.id, "resume")}
        />

        <div
          id="quiz-question-text"
          className="text-sm font-medium leading-relaxed"
          data-testid="quiz-question"
        >
          <MarkdownRenderer content={problem.question} compact />
        </div>

        {isCodingProblem ? (
          <div
            className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 space-y-2"
            data-testid="quiz-local-coding-bar"
          >
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="inline-flex items-center gap-1 font-medium text-foreground">
                <Terminal className="size-3.5 text-muted-foreground" />
                {t("quiz.localCoding.title")}
              </span>
              {problemCode ? (
                <code
                  className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-mono text-foreground"
                  data-testid="quiz-problem-code-badge"
                >
                  otp do {problemCode}
                </code>
              ) : null}
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-6 px-2 text-[11px]"
                disabled={session.loadingProblemCodeId === problem.id || session.submitting}
                data-testid="quiz-copy-problem-code-btn"
                onClick={() => void session.handleFetchProblemCode(problem.id)}
              >
                <Copy className="size-3 mr-1" />
                {session.loadingProblemCodeId === problem.id
                  ? t("quiz.localCoding.fetchingCode")
                  : problemCode
                    ? t("quiz.localCoding.copyCmd")
                    : t("quiz.localCoding.getCode")}
              </Button>
              {!session.answeredMap[problem.id] ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-6 px-2 text-[11px] ml-auto"
                  data-testid="quiz-toggle-paste-evidence-btn"
                  onClick={() =>
                    setPasteDraft({ ...currentPaste, problemId: problem.id, open: !pastePanelOpen })
                  }
                >
                  {pastePanelOpen
                    ? t("quiz.localCoding.hidePaste")
                    : t("quiz.localCoding.pasteResults")}
                </Button>
              ) : null}
            </div>

            {pastePanelOpen && !session.answeredMap[problem.id] ? (
              <div
                className="pt-2 border-t border-border/50 space-y-2"
                data-testid="quiz-paste-evidence-panel"
              >
                <p className="text-[11px] text-muted-foreground">{t("quiz.localCoding.pasteHint")}</p>
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex items-center gap-1.5 text-xs">
                    <span className="text-muted-foreground">{t("quiz.localCoding.passedLabel")}</span>
                    <input
                      type="number"
                      min={0}
                      value={pastePassed}
                      onChange={(e) =>
                        setPasteDraft({ ...currentPaste, problemId: problem.id, passed: e.target.value })
                      }
                      placeholder="3"
                      data-testid="quiz-evidence-passed-input"
                      className="w-16 rounded-md border border-border bg-background px-2 py-1 text-xs"
                    />
                  </label>
                  <label className="flex items-center gap-1.5 text-xs">
                    <span className="text-muted-foreground">{t("quiz.localCoding.totalLabel")}</span>
                    <input
                      type="number"
                      min={1}
                      value={pasteTotal}
                      onChange={(e) =>
                        setPasteDraft({ ...currentPaste, problemId: problem.id, total: e.target.value })
                      }
                      placeholder="3"
                      data-testid="quiz-evidence-total-input"
                      className="w-16 rounded-md border border-border bg-background px-2 py-1 text-xs"
                    />
                  </label>
                </div>
                <textarea
                  rows={2}
                  value={pasteStdout}
                  onChange={(e) =>
                    setPasteDraft({ ...currentPaste, problemId: problem.id, stdout: e.target.value })
                  }
                  placeholder={t("quiz.localCoding.stdoutPlaceholder")}
                  data-testid="quiz-evidence-stdout-input"
                  className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs font-mono"
                />
                <div className="flex items-center justify-end">
                  <Button
                    type="button"
                    size="sm"
                    className="h-7 text-xs"
                    disabled={
                      session.submitting ||
                      !session.answerInput.trim() ||
                      !isPasteEvidenceValid
                    }
                    data-testid="quiz-submit-with-evidence-btn"
                    onClick={() => {
                      if (!isPasteEvidenceValid || !session.answerInput.trim()) return;
                      void session.handleOptionClick(session.answerInput.trim(), {
                        source: "web_paste",
                        runner: "manual",
                        passed: parsedPassed,
                        total: parsedTotal,
                        exit_code: parsedPassed === parsedTotal ? 0 : 1,
                        stdout: pasteStdout.trim() || undefined,
                      });
                    }}
                  >
                    {t("quiz.localCoding.submitWithEvidence")}
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}

        <QuestionInputRenderer
          questionType={problem.question_type}
          options={problem.options}
          singleValue={session.answeredMap[problem.id] ?? session.selectedOption}
          multiValue={multiSelection}
          textValue={session.answeredMap[problem.id] ?? session.answerInput}
          result={session.result}
          submitting={session.submitting}
          locked={Boolean(session.answeredMap[problem.id])}
          showMultiSelectHint
          fallbackMode="unsupported_hint"
          onSingleSubmit={(ans) => void session.handleOptionClick(ans)}
          onMultiToggle={(key) => {
            session.setSelectedOptions((keys) =>
              keys.includes(key) ? keys.filter((item) => item !== key) : [...keys, key],
            );
          }}
          onMultiSubmit={(ans) => void session.handleOptionClick(ans)}
          onTextChange={session.setAnswerInput}
          onTextSubmit={(ans) => void session.handleOptionClick(ans)}
          renderFreeResponse={() => (
            <div className="rounded-xl border border-border/70 bg-muted/25 p-3.5 space-y-2.5" data-testid="quiz-free-response-box">
              <p className="text-xs text-muted-foreground">{t("quiz.freeResponse.hint")}</p>
              {!session.revealedDetail || session.revealedDetail.id !== problem.id ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={session.revealingDetail}
                  data-testid="quiz-reveal-reference-btn"
                  onClick={() => void session.handleRevealFreeResponse(problem.id)}
                >
                  <Eye className="size-3.5 mr-1.5" />
                  {session.revealingDetail ? t("quiz.freeResponse.revealing") : t("quiz.freeResponse.revealAction")}
                </Button>
              ) : (
                <div className="space-y-2 pt-1 border-t border-border/50" data-testid="quiz-revealed-detail">
                  <div className="text-xs space-y-1">
                    <p className="font-medium text-foreground">{t("quiz.correctAnswerLabel")}</p>
                    {session.revealedDetail.correct_answer ? (
                      <MarkdownRenderer
                        content={session.revealedDetail.correct_answer}
                        compact
                        className="text-muted-foreground leading-relaxed"
                      />
                    ) : (
                      <p className="text-muted-foreground whitespace-pre-wrap">
                        {t("quiz.freeResponse.noReference")}
                      </p>
                    )}
                  </div>
                  {session.revealedDetail.explanation ? (
                    <div className="text-xs space-y-1">
                      <p className="font-medium text-foreground">{t("quiz.explanation")}</p>
                      <MarkdownRenderer
                        content={session.revealedDetail.explanation}
                        compact
                        className="text-muted-foreground leading-relaxed"
                      />
                    </div>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-7 text-xs"
                      disabled={!aiActionsEnabled || session.generatingExplanation}
                      data-testid="quiz-generate-explanation-btn"
                      onClick={() => void session.handleGenerateExplanation(problem.id)}
                    >
                      <Sparkles className="size-3 mr-1" />
                      {session.generatingExplanation ? t("quiz.generatingExplanation") : t("quiz.generateExplanation")}
                    </Button>
                  )}
                </div>
              )}
            </div>
          )}
        />

        {session.submitError && (
          <p role="alert" className="text-xs text-destructive mt-2">{session.submitError}</p>
        )}

        {session.result ? (
          <QuizResult
            result={session.result}
            aiActionsEnabled={aiActionsEnabled}
            generatingExplanation={session.generatingExplanation}
            onGenerateExplanation={() => void session.handleGenerateExplanation(problem.id)}
          />
        ) : null}
      </div>

      <div className="flex items-center justify-between px-3 py-2 border-t border-border/60 shrink-0">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={session.submitting || safeIdx === 0}
          onClick={() => session.setCurrentIdx((i) => Math.max(0, i - 1))}
        >
          {t("quiz.prev")}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={session.submitting || safeIdx >= session.problems.length - 1}
          onClick={() => session.setCurrentIdx((i) => Math.min(session.problems.length - 1, i + 1))}
        >
          {t("quiz.next")}
        </Button>
      </div>

      <QuizEditDialog
        open={session.editOpen}
        detail={session.editDetail}
        loading={session.editLoading}
        onOpenChange={session.setEditOpen}
        onSaved={session.handleProblemSaved}
      />

      <QuizManageDialog
        open={session.manageOpen}
        problems={session.problems}
        onOpenChange={session.setManageOpen}
        onBatchArchived={session.applyRemovedIds}
      />

      <QuizImportDialog
        open={session.importOpen}
        courseId={courseId}
        contentNodeId={contentNodeId}
        aiActionsEnabled={aiActionsEnabled}
        onOpenChange={session.setImportOpen}
        onImported={session.handleImported}
      />

      <Dialog open={session.deleteConfirmId !== null} onOpenChange={(open) => !open && session.setDeleteConfirmId(null)}>
        <DialogContent data-testid="quiz-delete-dialog">
          <DialogHeader>
            <DialogTitle>{t("quiz.delete.confirmTitle")}</DialogTitle>
            <DialogDescription>{t("quiz.delete.confirmDesc")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => session.setDeleteConfirmId(null)} disabled={session.deleting}>
              {t("general.cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              data-testid="quiz-delete-confirm-btn"
              onClick={() => void session.handleConfirmDelete()}
              disabled={session.deleting}
            >
              {session.deleting ? t("quiz.delete.deleting") : t("quiz.delete.confirmAction")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
