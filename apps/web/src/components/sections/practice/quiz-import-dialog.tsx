"use client";

import { useState, type ChangeEvent } from "react";
import { FileUp, Sparkles, Upload } from "lucide-react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  importQuizFile,
  importQuizProblems,
  type ImportProblemsResult,
} from "@/lib/api";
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

interface QuizImportDialogProps {
  open: boolean;
  courseId: string;
  contentNodeId?: string;
  aiActionsEnabled?: boolean;
  onOpenChange: (open: boolean) => void;
  onImported: () => Promise<void> | void;
}

export function QuizImportDialog({
  open,
  courseId,
  contentNodeId,
  aiActionsEnabled = true,
  onOpenChange,
  onImported,
}: QuizImportDialogProps) {
  const t = useT();
  const [mode, setMode] = useState<"text" | "file">("text");
  const [rawText, setRawText] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [skipDuplicates, setSkipDuplicates] = useState(true);
  const [checkCoverage, setCheckCoverage] = useState(true);
  const [useLlmParser, setUseLlmParser] = useState(true);
  const [autoCompleteSolutions, setAutoCompleteSolutions] = useState(true);
  const [autoAssignChapter, setAutoAssignChapter] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [preview, setPreview] = useState<ImportProblemsResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const resetState = () => {
    setPreview(null);
    setError(null);
  };

  const handleClose = (nextOpen: boolean) => {
    if (!nextOpen) {
      resetState();
    }
    onOpenChange(nextOpen);
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setSelectedFile(file);
    resetState();
  };

  const parserBadgeLabel = (parserUsed?: string): string | null => {
    if (!parserUsed) return null;
    if (parserUsed === "llm") return t("quiz.import.parserLlm");
    if (parserUsed === "rules_fallback") return t("quiz.import.parserFallback");
    if (parserUsed === "rules") return t("quiz.import.parserRules");
    return parserUsed.toUpperCase();
  };

  const runImport = async (dryRun: boolean) => {
    setError(null);

    // 若已完成预览且有可用结构化条目，确认导入时直接复用预览结果，不二次调用 LLM
    const canReusePreview = !dryRun && preview !== null && (preview.preview_items?.length ?? 0) > 0;

    if (!canReusePreview) {
      if (mode === "text" && !rawText.trim()) {
        setError(t("quiz.import.emptyText"));
        return;
      }
      if (mode === "file" && !selectedFile) {
        setError(t("quiz.import.emptyFile"));
        return;
      }
    }

    const assignmentMode = contentNodeId && !autoAssignChapter ? "fixed" : "auto";
    const effectiveAutoComplete = aiActionsEnabled && autoCompleteSolutions;

    setSubmitting(true);
    try {
      const res = canReusePreview
        ? await importQuizProblems({
            course_id: courseId,
            content_node_id: contentNodeId ?? null,
            assignment_mode: assignmentMode,
            format: "auto",
            items: (preview.preview_items ?? []).map((item) => ({
              question: item.question,
              question_type: item.question_type,
              options: item.options ?? null,
              correct_answer: item.correct_answer ?? null,
              explanation: item.explanation ?? null,
              knowledge_points: item.knowledge_points ?? [],
              difficulty_layer: item.difficulty_layer ?? 2,
            })),
            skip_duplicates: skipDuplicates,
            dry_run: false,
            check_coverage: checkCoverage,
            use_llm_parser: false,
            auto_complete_solutions: effectiveAutoComplete,
          })
        : mode === "file" && selectedFile
          ? await importQuizFile(courseId, selectedFile, {
              contentNodeId,
              assignmentMode,
              skipDuplicates,
              dryRun,
              checkCoverage,
              useLlmParser: aiActionsEnabled && useLlmParser,
              autoCompleteSolutions: effectiveAutoComplete,
            })
          : await importQuizProblems({
              course_id: courseId,
              content_node_id: contentNodeId ?? null,
              assignment_mode: assignmentMode,
              raw_text: rawText,
              format: "auto",
              skip_duplicates: skipDuplicates,
              dry_run: dryRun,
              check_coverage: checkCoverage,
              use_llm_parser: aiActionsEnabled && useLlmParser,
              auto_complete_solutions: effectiveAutoComplete,
            });

      if (dryRun) {
        setPreview(res);
      } else if (res.created_count === 0 && (res.failed_items?.length ?? 0) > 0) {
        // 全部失败时绝不清空输入或关闭弹窗，展示具体失败原因供用户排查
        setPreview(res);
        setError(
          t("quiz.import.allFailed").replace("{count}", String(res.failed_items?.length ?? 0)),
        );
      } else {
        const covered = res.coverage_summary?.covered ?? 0;
        const uncovered = res.coverage_summary?.uncovered ?? 0;
        const filledAnswers = res.solutions_completed?.answers ?? 0;
        const filledExplanations = res.solutions_completed?.explanations ?? 0;
        const failedCount = res.failed_items?.length ?? 0;
        let msg = t("quiz.import.success")
          .replace("{created}", String(res.created_count))
          .replace("{covered}", String(covered))
          .replace("{uncovered}", String(uncovered));
        if (filledAnswers > 0 || filledExplanations > 0) {
          msg += t("quiz.import.solutionsCompletedSuffix")
            .replace("{answers}", String(filledAnswers))
            .replace("{explanations}", String(filledExplanations));
        }
        if (failedCount > 0) {
          msg += t("quiz.import.partialFailedSuffix").replace("{count}", String(failedCount));
        }
        toast.success(msg);
        setRawText("");
        setSelectedFile(null);
        resetState();
        onOpenChange(false);
        await onImported();
      }
    } catch (err) {
      setError((err as Error).message || t("quiz.import.failed"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="max-w-2xl max-h-[85vh] flex flex-col" data-testid="quiz-import-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Upload className="size-4" />
            {t("quiz.import.title")}
          </DialogTitle>
          <DialogDescription>{t("quiz.import.description")}</DialogDescription>
        </DialogHeader>

        <div className="flex-1 min-h-0 overflow-y-auto space-y-4 pr-1">
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              variant={mode === "text" ? "default" : "outline"}
              className="h-7 text-xs"
              onClick={() => {
                setMode("text");
                resetState();
              }}
            >
              {t("quiz.import.tabText")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant={mode === "file" ? "default" : "outline"}
              className="h-7 text-xs"
              onClick={() => {
                setMode("file");
                resetState();
              }}
            >
              <FileUp className="size-3.5 mr-1" />
              {t("quiz.import.tabFile")}
            </Button>
          </div>

          {mode === "text" ? (
            <textarea
              value={rawText}
              onChange={(e) => {
                setRawText(e.target.value);
                if (preview) setPreview(null);
              }}
              placeholder={t("quiz.import.placeholder")}
              className="w-full min-h-[160px] rounded-lg border border-border bg-muted/30 p-3 text-xs font-mono focus:outline-none focus:ring-2 focus:ring-ring resize-y"
              data-testid="quiz-import-textarea"
            />
          ) : (
            <div className="rounded-lg border border-dashed border-border p-5 text-center space-y-2 bg-muted/20">
              <input
                type="file"
                accept=".txt,.md,.markdown,.json,.csv,.docx,.pdf"
                onChange={handleFileChange}
                className="text-xs file:mr-3 file:rounded-md file:border-0 file:bg-primary/10 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-primary hover:file:bg-primary/20"
                data-testid="quiz-import-file-input"
              />
              <p className="text-[11px] text-muted-foreground">
                {selectedFile ? selectedFile.name : t("quiz.import.fileHint")}
              </p>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={skipDuplicates}
                onChange={(e) => setSkipDuplicates(e.target.checked)}
              />
              {t("quiz.import.skipDuplicates")}
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={checkCoverage}
                onChange={(e) => setCheckCoverage(e.target.checked)}
              />
              {t("quiz.import.checkCoverage")}
            </label>
            {aiActionsEnabled ? (
              <>
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={useLlmParser}
                    onChange={(e) => {
                      setUseLlmParser(e.target.checked);
                      if (preview) setPreview(null);
                    }}
                  />
                  {t("quiz.import.useLlmFallback")}
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={autoCompleteSolutions}
                    onChange={(e) => {
                      setAutoCompleteSolutions(e.target.checked);
                      if (preview) setPreview(null);
                    }}
                    data-testid="quiz-import-auto-complete-checkbox"
                  />
                  {t("quiz.import.autoCompleteSolutions")}
                </label>
              </>
            ) : null}
            {contentNodeId ? (
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoAssignChapter}
                  onChange={(e) => setAutoAssignChapter(e.target.checked)}
                  data-testid="quiz-import-auto-assign-checkbox"
                />
                {t("quiz.import.autoAssignChapter")}
              </label>
            ) : null}
          </div>

          {error ? (
            <p role="alert" className="text-xs text-destructive" data-testid="quiz-import-error">
              {error}
            </p>
          ) : null}

          {preview ? (
            <div
              className="rounded-xl border border-border bg-muted/20 p-3 space-y-2.5"
              data-testid="quiz-import-preview"
            >
              <div className="flex flex-wrap items-center gap-2 text-xs">
                {parserBadgeLabel(preview.parser_used) ? (
                  <Badge variant="outline" className="border-brand/40 text-brand">
                    <Sparkles className="size-3 mr-1" />
                    {parserBadgeLabel(preview.parser_used)}
                  </Badge>
                ) : null}
                <Badge variant="outline">
                  {t("quiz.import.previewReady").replace("{count}", String(preview.preview_items?.length ?? 0))}
                </Badge>
                {(preview.skipped_duplicates ?? 0) > 0 ? (
                  <Badge variant="outline" className="text-muted-foreground">
                    {t("quiz.import.previewSkipped").replace("{count}", String(preview.skipped_duplicates))}
                  </Badge>
                ) : null}
                {(preview.failed_items?.length ?? 0) > 0 ? (
                  <Badge variant="destructive">
                    {t("quiz.import.previewFailed").replace("{count}", String(preview.failed_items?.length ?? 0))}
                  </Badge>
                ) : null}
              </div>

              {preview.preview_items && preview.preview_items.length > 0 ? (
                <div className="max-h-56 overflow-y-auto space-y-1.5 pr-1">
                  {preview.preview_items.slice(0, 30).map((item) => (
                    <div
                      key={item.index}
                      className="rounded-lg border border-border/60 bg-background px-2.5 py-2 text-xs space-y-1"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="outline" className="text-[10px]">
                          {getQuestionTypeLabel(item.question_type, t)}
                        </Badge>
                        {item.has_explanation ? (
                          <Badge variant="outline" className="text-[10px] text-green-700 dark:text-green-400 border-green-500/30">
                            {t("quiz.import.hasExplanation")}
                          </Badge>
                        ) : aiActionsEnabled && autoCompleteSolutions ? (
                          <Badge variant="outline" className="text-[10px] text-muted-foreground">
                            {t("quiz.import.missingExplanation")}
                          </Badge>
                        ) : null}
                        {item.missing_answer && aiActionsEnabled && autoCompleteSolutions ? (
                          <Badge variant="outline" className="text-[10px] text-amber-700 dark:text-amber-400 border-amber-500/40">
                            {t("quiz.import.missingAnswer")}
                          </Badge>
                        ) : null}
                        {item.knowledge_points && item.knowledge_points.length > 0 ? (
                          <span className="text-[10px] text-muted-foreground truncate">
                            {item.knowledge_points.join(" · ")}
                          </span>
                        ) : null}
                      </div>
                      <p className="text-foreground line-clamp-2 whitespace-pre-wrap">{item.question}</p>
                      {item.correct_answer ? (
                        <p className="text-[11px] text-muted-foreground truncate">
                          {t("quiz.correctAnswerLabel")} {item.correct_answer}
                        </p>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">{t("quiz.import.previewEmpty")}</p>
              )}

              {preview.failed_items && preview.failed_items.length > 0 ? (
                <div className="text-[11px] text-destructive space-y-0.5">
                  {preview.failed_items.slice(0, 5).map((fail) => (
                    <p key={`${fail.index}-${fail.reason}`}>
                      #{fail.index}: {fail.reason}
                    </p>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>

        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => handleClose(false)} disabled={submitting}>
            {t("general.cancel")}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={submitting}
            data-testid="quiz-import-preview-btn"
            onClick={() => void runImport(true)}
          >
            {submitting ? "..." : t("quiz.import.previewAction")}
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={submitting || (preview !== null && (preview.preview_items?.length ?? 0) === 0)}
            data-testid="quiz-import-confirm-btn"
            onClick={() => void runImport(false)}
          >
            {submitting ? "..." : t("quiz.import.confirmAction")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
