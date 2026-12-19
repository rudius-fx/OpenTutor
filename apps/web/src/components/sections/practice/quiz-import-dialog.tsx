"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { FileUp, Loader2, Sparkles, Upload, WifiOff, XCircle } from "lucide-react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  cancelQuizImportJob,
  getQuizImportJob,
  importQuizFile,
  importQuizProblems,
  listUploadedSources,
  startQuizFileImportJob,
  startQuizImportJob,
  startQuizSourceImportJob,
  uploadFileChunked,
  type ImportJobStatusResponse,
  type ImportProblemsResult,
  type UploadedSourceInfo,
} from "@/lib/api";
import { notifyTaskCenterUpdated } from "@/components/shell/task-center-drawer";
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

const POLL_INTERVAL_MS = 2000;
const MAX_POLL_RETRIES = 8;
const CHUNKED_THRESHOLD_BYTES = 4 * 1024 * 1024;

function needsChunkedUpload(file: File | null): boolean {
  if (!file) return false;
  return file.size > CHUNKED_THRESHOLD_BYTES || file.name.toLowerCase().endsWith(".pdf");
}

function jobStorageKey(courseId: string): string {
  return `opentutor:import-job:${courseId}`;
}

function readStoredJobId(courseId: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage.getItem(jobStorageKey(courseId));
  } catch {
    return null;
  }
}

function writeStoredJobId(courseId: string, jobId: string | null): void {
  if (typeof window === "undefined") return;
  try {
    const key = jobStorageKey(courseId);
    if (jobId) {
      window.sessionStorage.setItem(key, jobId);
    } else {
      window.sessionStorage.removeItem(key);
    }
  } catch {
    // 隐私模式或存储受限时静默忽略
  }
}

function getErrorStatus(err: unknown): number | null {
  if (err && typeof err === "object" && "status" in err) {
    const val = (err as { status?: unknown }).status;
    if (typeof val === "number") return val;
  }
  return null;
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
  const [parsing, setParsing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<ImportJobStatusResponse | null>(null);
  const [reconnectAttempt, setReconnectAttempt] = useState(0);
  const [preview, setPreview] = useState<ImportProblemsResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploadedSources, setUploadedSources] = useState<UploadedSourceInfo[]>([]);
  const [selectedSource, setSelectedSource] = useState<UploadedSourceInfo | null>(null);
  const [uploadingChunks, setUploadingChunks] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<{
    percent: number;
    uploadedChunks: number;
    totalChunks: number;
  } | null>(null);
  const [pageStart, setPageStart] = useState("1");
  const [pageEnd, setPageEnd] = useState("");
  const [maxPages, setMaxPages] = useState("30");
  const [useVisionOcr, setUseVisionOcr] = useState(false);

  const startingRef = useRef(false);
  const uploadAbortRef = useRef<AbortController | null>(null);
  const activeJobIdRef = useRef<string | null>(null);
  activeJobIdRef.current = activeJobId;

  const clearStoredAndLocalJob = useCallback(
    (targetCourseId: string = courseId) => {
      writeStoredJobId(targetCourseId, null);
      activeJobIdRef.current = null;
      setActiveJobId(null);
      setJobStatus(null);
      setParsing(false);
      setReconnectAttempt(0);
    },
    [courseId],
  );

  const resetPreviewAndError = useCallback(
    (clearJob = false) => {
      setPreview(null);
      setError(null);
      if (clearJob) {
        clearStoredAndLocalJob();
      }
    },
    [clearStoredAndLocalJob],
  );

  // 切换课程时重置局部状态，避免串课
  useEffect(() => {
    activeJobIdRef.current = null;
    setActiveJobId(null);
    setJobStatus(null);
    setParsing(false);
    setReconnectAttempt(0);
    setPreview(null);
    setError(null);
    setSelectedSource(null);
    setUploadedSources([]);
    setUploadingChunks(false);
    setUploadProgress(null);
  }, [courseId]);

  // 仅在切换到“文件上传”标签且弹窗打开时，惰性拉取已上传大文件列表供复用
  useEffect(() => {
    if (!open || mode !== "file") return;
    let cancelled = false;
    (async () => {
      try {
        const list = await listUploadedSources(courseId);
        if (!cancelled) {
          setUploadedSources(Array.isArray(list) ? list : []);
        }
      } catch {
        // 静默回退，不影响基础导入流程
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, mode, courseId]);

  // 弹窗打开时从 sessionStorage 自动恢复未消费的解析任务
  useEffect(() => {
    if (!open) return;
    if (activeJobId || preview) return;
    const saved = readStoredJobId(courseId);
    if (saved) {
      setActiveJobId(saved);
      setParsing(true);
      setError(null);
    }
  }, [open, courseId, activeJobId, preview]);

  // 轮询异步解析任务：关闭弹窗立即停止轮询但保留 sessionStorage；网络波动自动宽容重试
  useEffect(() => {
    if (!open || !activeJobId) return;

    let stopped = false;
    let timerId: ReturnType<typeof setTimeout> | null = null;
    let controller: AbortController | null = null;
    let consecutiveFailures = 0;

    const scheduleNext = (delayMs: number) => {
      if (stopped) return;
      timerId = setTimeout(() => {
        void pollOnce();
      }, delayMs);
    };

    const pollOnce = async () => {
      if (stopped || activeJobIdRef.current !== activeJobId) return;
      controller = new AbortController();
      try {
        const snap = await getQuizImportJob(activeJobId, controller.signal);
        if (stopped || activeJobIdRef.current !== activeJobId) return;

        consecutiveFailures = 0;
        setReconnectAttempt(0);
        setJobStatus(snap);

        if (snap.status === "completed") {
          writeStoredJobId(courseId, null);
          activeJobIdRef.current = null;
          setActiveJobId(null);
          setParsing(false);
          if (snap.result) {
            setPreview(snap.result);
          } else {
            setError(t("quiz.import.jobFailedFallback"));
          }
          return;
        }
        if (snap.status === "failed") {
          writeStoredJobId(courseId, null);
          activeJobIdRef.current = null;
          setActiveJobId(null);
          setParsing(false);
          setError(snap.error || t("quiz.import.jobFailedFallback"));
          return;
        }
        if (snap.status === "cancelled") {
          writeStoredJobId(courseId, null);
          activeJobIdRef.current = null;
          setActiveJobId(null);
          setParsing(false);
          setError(t("quiz.import.jobCancelled"));
          return;
        }
        scheduleNext(POLL_INTERVAL_MS);
      } catch (err) {
        if (stopped || activeJobIdRef.current !== activeJobId) return;
        if (err instanceof DOMException && err.name === "AbortError") return;

        const status = getErrorStatus(err);
        // 确定性 4xx（如 401/403/404/422）立即终止轮询并清理存储
        if (status !== null && status >= 400 && status < 500) {
          writeStoredJobId(courseId, null);
          activeJobIdRef.current = null;
          setActiveJobId(null);
          setParsing(false);
          setReconnectAttempt(0);
          setError((err as Error).message || t("quiz.import.jobFailedFallback"));
          return;
        }

        consecutiveFailures += 1;
        if (consecutiveFailures >= MAX_POLL_RETRIES) {
          setParsing(false);
          setReconnectAttempt(0);
          setError(t("quiz.import.jobNetworkLost"));
          return;
        }
        setReconnectAttempt(consecutiveFailures);
        const backoffMs = Math.min(8000, POLL_INTERVAL_MS * Math.pow(1.5, consecutiveFailures - 1));
        scheduleNext(backoffMs);
      }
    };

    void pollOnce();

    return () => {
      stopped = true;
      if (timerId !== null) clearTimeout(timerId);
      if (controller) controller.abort();
    };
  }, [open, activeJobId, courseId, t]);

  const handleClose = (nextOpen: boolean) => {
    if (!nextOpen) {
      if (committing) return;
      // 解析进行中关闭弹窗：仅关闭窗口停止轮询，不清空 sessionStorage 中的 job_id
      if (!parsing) {
        resetPreviewAndError(false);
      }
    }
    onOpenChange(nextOpen);
  };

  const applySelectedSource = useCallback((src: UploadedSourceInfo | null) => {
    setSelectedSource(src);
    if (src?.pdf_info) {
      const total = src.pdf_info.page_count || 0;
      const cap = 30;
      setPageStart("1");
      setMaxPages(String(cap));
      setPageEnd(total > 0 ? String(Math.min(total, cap)) : "");
      setUseVisionOcr(Boolean(src.pdf_info.is_scanned));
    } else {
      setPageStart("1");
      setPageEnd("");
      setMaxPages("30");
      setUseVisionOcr(false);
    }
  }, []);

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setSelectedFile(file);
    applySelectedSource(null);
    resetPreviewAndError(true);

    if (file && needsChunkedUpload(file)) {
      uploadAbortRef.current?.abort();
      const ctrl = new AbortController();
      uploadAbortRef.current = ctrl;
      setUploadingChunks(true);
      setUploadProgress({ percent: 0, uploadedChunks: 0, totalChunks: 1 });
      try {
        const uploaded = await uploadFileChunked(courseId, file, {
          signal: ctrl.signal,
          onProgress: (p) => setUploadProgress(p),
        });
        applySelectedSource(uploaded);
        setUploadedSources((prev) => [uploaded, ...prev.filter((s) => s.source_id !== uploaded.source_id)]);
      } catch (err) {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          setError((err as Error).message || t("quiz.import.chunkUploadFailed"));
        }
      } finally {
        setUploadingChunks(false);
        setUploadProgress(null);
        uploadAbortRef.current = null;
      }
    }
  };

  const parserBadgeLabel = (parserUsed?: string): string | null => {
    if (!parserUsed) return null;
    if (parserUsed === "llm") return t("quiz.import.parserLlm");
    if (parserUsed === "vlm" || parserUsed === "vision_pdf_ocr") return t("quiz.import.parserVlm");
    if (parserUsed === "xlsx") return t("quiz.import.parserXlsx");
    if (parserUsed === "apkg") return t("quiz.import.parserApkg");
    if (parserUsed === "rules_fallback") return t("quiz.import.parserFallback");
    if (parserUsed === "rules") return t("quiz.import.parserRules");
    return parserUsed.toUpperCase();
  };

  const startAsyncPreview = async () => {
    if (startingRef.current || parsing || committing || uploadingChunks) return;
    setError(null);
    if (mode === "text" && !rawText.trim()) {
      setError(t("quiz.import.emptyText"));
      return;
    }
    if (mode === "file" && !selectedFile && !selectedSource) {
      setError(t("quiz.import.emptyFile"));
      return;
    }

    const assignmentMode = contentNodeId && !autoAssignChapter ? "fixed" : "auto";
    const effectiveAutoComplete = aiActionsEnabled && autoCompleteSolutions;

    startingRef.current = true;
    setPreview(null);
    setParsing(true);
    setReconnectAttempt(0);
    try {
      let job: ImportJobStatusResponse;
      if (mode === "file" && selectedSource) {
        const parsedStart = pageStart.trim() ? Number.parseInt(pageStart.trim(), 10) : null;
        const parsedEnd = pageEnd.trim() ? Number.parseInt(pageEnd.trim(), 10) : null;
        const parsedMax = Math.max(1, Math.min(100, Number.parseInt(maxPages.trim() || "30", 10) || 30));
        job = await startQuizSourceImportJob({
          course_id: courseId,
          source_id: selectedSource.source_id,
          content_node_id: contentNodeId ?? null,
          assignment_mode: assignmentMode,
          skip_duplicates: skipDuplicates,
          check_coverage: checkCoverage,
          use_llm_parser: aiActionsEnabled && useLlmParser,
          auto_complete_solutions: effectiveAutoComplete,
          page_start: Number.isFinite(parsedStart as number) ? parsedStart : null,
          page_end: Number.isFinite(parsedEnd as number) ? parsedEnd : null,
          max_pages: parsedMax,
          use_vision_ocr: useVisionOcr,
        });
      } else if (mode === "file" && selectedFile) {
        job = await startQuizFileImportJob(courseId, selectedFile, {
          contentNodeId,
          assignmentMode,
          skipDuplicates,
          checkCoverage,
          useLlmParser: aiActionsEnabled && useLlmParser,
          autoCompleteSolutions: effectiveAutoComplete,
        });
      } else {
        job = await startQuizImportJob({
          course_id: courseId,
          content_node_id: contentNodeId ?? null,
          assignment_mode: assignmentMode,
          raw_text: rawText,
          format: "auto",
          skip_duplicates: skipDuplicates,
          dry_run: true,
          check_coverage: checkCoverage,
          use_llm_parser: aiActionsEnabled && useLlmParser,
          auto_complete_solutions: effectiveAutoComplete,
        });
      }

      notifyTaskCenterUpdated();
      setJobStatus(job);
      if (job.status === "completed" && job.result) {
        writeStoredJobId(courseId, null);
        setParsing(false);
        setPreview(job.result);
      } else if (job.status === "failed") {
        writeStoredJobId(courseId, null);
        setParsing(false);
        setError(job.error || t("quiz.import.jobFailedFallback"));
      } else {
        writeStoredJobId(courseId, job.job_id);
        activeJobIdRef.current = job.job_id;
        setActiveJobId(job.job_id);
      }
    } catch (err) {
      setParsing(false);
      setError((err as Error).message || t("quiz.import.failed"));
    } finally {
      startingRef.current = false;
    }
  };

  const handleCancelParsing = async () => {
    const jid = activeJobIdRef.current;
    if (!jid || cancelling) return;
    setCancelling(true);
    try {
      await cancelQuizImportJob(jid);
      clearStoredAndLocalJob();
      setError(t("quiz.import.jobCancelled"));
    } catch (err) {
      setError((err as Error).message || t("quiz.import.failed"));
    } finally {
      setCancelling(false);
    }
  };

  const runConfirmImport = async () => {
    if (committing || parsing) return;
    setError(null);

    // 若已完成预览且有可用结构化条目，确认导入时直接复用预览结果，不二次调用 LLM
    const canReusePreview = preview !== null && (preview.preview_items?.length ?? 0) > 0;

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

    setCommitting(true);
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
              dryRun: false,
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
              dry_run: false,
              check_coverage: checkCoverage,
              use_llm_parser: aiActionsEnabled && useLlmParser,
              auto_complete_solutions: effectiveAutoComplete,
            });

      if (res.created_count === 0 && (res.failed_items?.length ?? 0) > 0) {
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
        resetPreviewAndError(true);
        onOpenChange(false);
        await onImported();
      }
    } catch (err) {
      setError((err as Error).message || t("quiz.import.failed"));
    } finally {
      setCommitting(false);
    }
  };

  const busy = parsing || committing || uploadingChunks;
  const mustPreviewFirst =
    mode === "file" &&
    preview === null &&
    (Boolean(selectedSource) || needsChunkedUpload(selectedFile));
  const totalChunks = jobStatus?.total_chunks ?? 0;
  const completedChunks = jobStatus?.completed_chunks ?? 0;
  const failedChunks = jobStatus?.failed_chunks ?? 0;
  const parsedCount = jobStatus?.parsed_count ?? 0;
  const progressPercent =
    totalChunks > 0 ? Math.min(100, Math.round((completedChunks / totalChunks) * 100)) : 0;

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
              disabled={busy}
              onClick={() => {
                setMode("text");
                resetPreviewAndError(true);
              }}
            >
              {t("quiz.import.tabText")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant={mode === "file" ? "default" : "outline"}
              className="h-7 text-xs"
              disabled={busy}
              onClick={() => {
                setMode("file");
                resetPreviewAndError(true);
              }}
            >
              <FileUp className="size-3.5 mr-1" />
              {t("quiz.import.tabFile")}
            </Button>
          </div>

          {mode === "text" ? (
            <textarea
              value={rawText}
              disabled={busy}
              onChange={(e) => {
                setRawText(e.target.value);
                if (preview || activeJobId) resetPreviewAndError(true);
              }}
              placeholder={t("quiz.import.placeholder")}
              className="w-full min-h-[160px] rounded-lg border border-border bg-muted/30 p-3 text-xs font-mono focus:outline-none focus:ring-2 focus:ring-ring resize-y disabled:opacity-60"
              data-testid="quiz-import-textarea"
            />
          ) : (
            <div className="space-y-3">
              <div className="rounded-lg border border-dashed border-border p-5 text-center space-y-2 bg-muted/20">
                <input
                  type="file"
                  disabled={busy}
                  accept=".txt,.md,.markdown,.json,.csv,.docx,.pdf,.xlsx,.apkg,.png,.jpg,.jpeg,.webp"
                  onChange={(e) => void handleFileChange(e)}
                  className="text-xs file:mr-3 file:rounded-md file:border-0 file:bg-primary/10 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-primary hover:file:bg-primary/20"
                  data-testid="quiz-import-file-input"
                />
                <p className="text-[11px] text-muted-foreground">
                  {selectedSource
                    ? `${selectedSource.filename} (${(selectedSource.size_bytes / (1024 * 1024)).toFixed(1)} MB)`
                    : selectedFile
                      ? selectedFile.name
                      : t("quiz.import.fileHint")}
                </p>
              </div>

              {uploadedSources.length > 0 && (
                <div className="flex items-center gap-2 text-xs">
                  <label className="text-muted-foreground shrink-0">
                    {t("quiz.import.reuseUploadedSource")}
                  </label>
                  <select
                    disabled={busy}
                    value={selectedSource?.source_id ?? ""}
                    onChange={(e) => {
                      const picked =
                        uploadedSources.find((s) => s.source_id === e.target.value) ?? null;
                      setSelectedFile(null);
                      applySelectedSource(picked);
                      resetPreviewAndError(true);
                    }}
                    className="flex-1 rounded-md border border-border bg-background px-2 py-1 text-xs"
                  >
                    <option value="">{t("quiz.import.selectUploadedPlaceholder")}</option>
                    {uploadedSources.map((src) => (
                      <option key={src.source_id} value={src.source_id}>
                        {src.filename} ({(src.size_bytes / (1024 * 1024)).toFixed(1)} MB
                        {src.pdf_info ? ` · ${src.pdf_info.page_count}p` : ""})
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {uploadingChunks && uploadProgress && (
                <div className="rounded-xl border border-brand/30 bg-brand/5 p-3 space-y-1.5 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 font-medium">
                      <Loader2 className="size-3.5 animate-spin text-brand" />
                      {t("quiz.import.chunkUploading")
                        .replace("{uploaded}", String(uploadProgress.uploadedChunks))
                        .replace("{total}", String(uploadProgress.totalChunks))}
                    </span>
                    <span className="text-muted-foreground">{uploadProgress.percent}%</span>
                  </div>
                  <div className="h-1.5 w-full rounded-full bg-muted overflow-hidden">
                    <div
                      className="h-full bg-brand transition-all duration-200"
                      style={{ width: `${uploadProgress.percent}%` }}
                    />
                  </div>
                </div>
              )}

              {selectedSource?.ext === ".pdf" && selectedSource.pdf_info && (
                <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-foreground">
                      {selectedSource.pdf_info.is_scanned
                        ? t("quiz.import.scannedPdfDetected").replace(
                            "{pages}",
                            String(selectedSource.pdf_info.page_count),
                          )
                        : t("quiz.import.textPdfDetected").replace(
                            "{pages}",
                            String(selectedSource.pdf_info.page_count),
                          )}
                    </span>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer text-[11px] text-muted-foreground">
                      <input
                        type="checkbox"
                        checked={useVisionOcr}
                        disabled={busy}
                        onChange={(e) => setUseVisionOcr(e.target.checked)}
                      />
                      {t("quiz.import.useVisionOcr")}
                    </label>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    <label className="space-y-1">
                      <span className="text-[11px] text-muted-foreground">{t("quiz.import.pageStart")}</span>
                      <input
                        type="number"
                        min={1}
                        max={selectedSource.pdf_info.page_count || 9999}
                        value={pageStart}
                        disabled={busy}
                        onChange={(e) => setPageStart(e.target.value)}
                        className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-[11px] text-muted-foreground">{t("quiz.import.pageEnd")}</span>
                      <input
                        type="number"
                        min={1}
                        max={selectedSource.pdf_info.page_count || 9999}
                        value={pageEnd}
                        disabled={busy}
                        onChange={(e) => setPageEnd(e.target.value)}
                        className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-[11px] text-muted-foreground">{t("quiz.import.maxPagesCap")}</span>
                      <input
                        type="number"
                        min={1}
                        max={100}
                        value={maxPages}
                        disabled={busy}
                        onChange={(e) => setMaxPages(e.target.value)}
                        className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs"
                      />
                    </label>
                  </div>
                  <p className="text-[11px] text-muted-foreground">
                    {t("quiz.import.pdfBatchHint")}
                  </p>
                </div>
              )}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={skipDuplicates}
                disabled={busy}
                onChange={(e) => {
                  setSkipDuplicates(e.target.checked);
                  if (preview || activeJobId) resetPreviewAndError(true);
                }}
              />
              {t("quiz.import.skipDuplicates")}
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={checkCoverage}
                disabled={busy}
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
                    disabled={busy}
                    onChange={(e) => {
                      setUseLlmParser(e.target.checked);
                      if (preview || activeJobId) resetPreviewAndError(true);
                    }}
                  />
                  {t("quiz.import.useLlmFallback")}
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={autoCompleteSolutions}
                    disabled={busy}
                    onChange={(e) => {
                      setAutoCompleteSolutions(e.target.checked);
                      if (preview || activeJobId) resetPreviewAndError(true);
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
                  disabled={busy}
                  onChange={(e) => setAutoAssignChapter(e.target.checked)}
                  data-testid="quiz-import-auto-assign-checkbox"
                />
                {t("quiz.import.autoAssignChapter")}
              </label>
            ) : null}
          </div>

          {parsing ? (
            <div
              className="rounded-xl border border-brand/30 bg-brand/5 p-3 space-y-2 text-xs"
              data-testid="quiz-import-progress"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-medium text-foreground">
                  <Loader2 className="size-3.5 animate-spin text-brand" />
                  <span>
                    {totalChunks > 0
                      ? t("quiz.import.jobProgress")
                          .replace("{completed}", String(completedChunks))
                          .replace("{total}", String(totalChunks))
                          .replace("{parsed}", String(parsedCount))
                      : jobStatus?.status === "queued"
                        ? t("quiz.import.jobQueued")
                        : t("quiz.import.jobParsingGeneric")}
                  </span>
                </div>
                {activeJobId ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-6 px-2 text-[11px] text-muted-foreground hover:text-destructive"
                    disabled={cancelling}
                    data-testid="quiz-import-cancel-job-btn"
                    onClick={() => void handleCancelParsing()}
                  >
                    <XCircle className="size-3 mr-1" />
                    {t("quiz.import.jobCancelBtn")}
                  </Button>
                ) : null}
              </div>

              {totalChunks > 0 ? (
                <div className="h-1.5 w-full rounded-full bg-muted overflow-hidden">
                  <div
                    className="h-full bg-brand transition-all duration-300"
                    style={{ width: `${progressPercent}%` }}
                  />
                </div>
              ) : null}

              {failedChunks > 0 ? (
                <p className="text-[11px] text-amber-700 dark:text-amber-400">
                  {t("quiz.import.jobChunkFallbackHint").replace("{count}", String(failedChunks))}
                </p>
              ) : null}

              {reconnectAttempt > 0 ? (
                <p
                  className="flex items-center gap-1.5 text-[11px] text-amber-700 dark:text-amber-400"
                  data-testid="quiz-import-reconnecting"
                >
                  <WifiOff className="size-3" />
                  {t("quiz.import.jobReconnecting")
                    .replace("{attempt}", String(reconnectAttempt))
                    .replace("{max}", String(MAX_POLL_RETRIES))}
                </p>
              ) : (
                <p className="text-[11px] text-muted-foreground">
                  {t("quiz.import.jobBackgroundHint")}
                </p>
              )}
            </div>
          ) : null}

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
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => handleClose(false)}
            disabled={committing}
          >
            {t("general.cancel")}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy}
            data-testid="quiz-import-preview-btn"
            onClick={() => void startAsyncPreview()}
          >
            {parsing ? "..." : t("quiz.import.previewAction")}
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={
              busy ||
              mustPreviewFirst ||
              (preview !== null && (preview.preview_items?.length ?? 0) === 0)
            }
            title={mustPreviewFirst ? t("quiz.import.previewRequiredHint") : undefined}
            data-testid="quiz-import-confirm-btn"
            onClick={() => void runConfirmImport()}
          >
            {committing ? "..." : t("quiz.import.confirmAction")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
