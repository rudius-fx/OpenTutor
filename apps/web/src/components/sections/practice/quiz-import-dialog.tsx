"use client";

import { useState, type ChangeEvent } from "react";
import { FileUp, Upload } from "lucide-react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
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
  const [useLlmParser, setUseLlmParser] = useState(false);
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

  const runImport = async (dryRun: boolean) => {
    setError(null);
    if (mode === "text" && !rawText.trim()) {
      setError(t("quiz.import.emptyText"));
      return;
    }
    if (mode === "file" && !selectedFile) {
      setError(t("quiz.import.emptyFile"));
      return;
    }

    setSubmitting(true);
    try {
      const res =
        mode === "file" && selectedFile
          ? await importQuizFile(courseId, selectedFile, {
              contentNodeId,
              skipDuplicates,
              dryRun,
              checkCoverage,
              useLlmParser: aiActionsEnabled && useLlmParser,
            })
          : await importQuizProblems({
              course_id: courseId,
              content_node_id: contentNodeId ?? null,
              raw_text: rawText,
              format: "auto",
              skip_duplicates: skipDuplicates,
              dry_run: dryRun,
              check_coverage: checkCoverage,
              use_llm_parser: aiActionsEnabled && useLlmParser,
            });

      if (dryRun) {
        setPreview(res);
      } else {
        const covered = res.coverage_summary?.covered ?? 0;
        const uncovered = res.coverage_summary?.uncovered ?? 0;
        toast.success(
          t("quiz.import.success")
            .replace("{created}", String(res.created_count))
            .replace("{covered}", String(covered))
            .replace("{uncovered}", String(uncovered)),
        );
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
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={useLlmParser}
                  onChange={(e) => setUseLlmParser(e.target.checked)}
                />
                {t("quiz.import.useLlmFallback")}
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
                <div className="max-h-44 overflow-y-auto space-y-1.5 pr-1">
                  {preview.preview_items.slice(0, 20).map((item) => (
                    <div
                      key={item.index}
                      className="rounded-lg border border-border/60 bg-background px-2.5 py-1.5 text-xs space-y-0.5"
                    >
                      <div className="flex items-center gap-1.5">
                        <Badge variant="outline" className="text-[10px]">
                          {item.question_type}
                        </Badge>
                        {item.knowledge_points && item.knowledge_points.length > 0 ? (
                          <span className="text-[10px] text-muted-foreground truncate">
                            {item.knowledge_points.join(" · ")}
                          </span>
                        ) : null}
                      </div>
                      <p className="text-foreground line-clamp-2">{item.question}</p>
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
