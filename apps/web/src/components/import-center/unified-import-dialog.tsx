"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { AlertTriangle, FileUp, Layers, Loader2, Play, RotateCcw, Trash2, XCircle } from "lucide-react";
import { toast } from "sonner";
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
import {
  applyUnifiedImportJob,
  cancelUnifiedImportJob,
  getImportCenterConfig,
  getUnifiedImportJob,
  isSuspiciousChapterExplosion,
  listProblemSets,
  listUploadedSources,
  resumeUnifiedImportJob,
  startUnifiedImportJob,
  uploadFileChunked,
  type ProblemSetSummary,
  type SourcePriority,
  type UnifiedImportJobResponse,
  type UnifiedImportSourceRole,
  type UnifiedImportTargetMode,
  type UploadedSourceInfo,
} from "@/lib/api";
import { useAuthRole } from "@/hooks/use-auth-role";
import { notifyTaskCenterUpdated } from "@/components/shell/task-center-drawer";
import { useT } from "@/lib/i18n-context";
import { UnifiedImportReviewPanel } from "./unified-import-review-panel";

const LLM_CONCURRENCY_STORAGE_KEY = "opentutor.import.llm_concurrency";
const CONCURRENCY_PRESETS = [4, 8, 16, 32, 64] as const;

function clampConcurrency(value: number, maxCap: number): number {
  const safeMax = Math.max(1, Math.floor(maxCap || 128));
  if (!Number.isFinite(value)) return Math.min(8, safeMax);
  return Math.max(1, Math.min(safeMax, Math.floor(value)));
}

function readStoredConcurrency(): number | null {
  try {
    if (typeof window === "undefined") return null;
    const raw = window.localStorage.getItem(LLM_CONCURRENCY_STORAGE_KEY);
    if (!raw) return null;
    const parsed = Number.parseInt(raw, 10);
    return Number.isFinite(parsed) && parsed >= 1 ? parsed : null;
  } catch {
    return null;
  }
}

function saveStoredConcurrency(val: number): void {
  try {
    if (typeof window !== "undefined") {
      window.localStorage.setItem(LLM_CONCURRENCY_STORAGE_KEY, String(val));
    }
  } catch {
    // 隐私模式或存储受限时静默忽略
  }
}

interface SelectedSourceItem {
  source: UploadedSourceInfo;
  role: UnifiedImportSourceRole;
  pageStart: string;
  pageEnd: string;
  useVisionOcr: boolean;
}

interface UnifiedImportDialogProps {
  open: boolean;
  courseId?: string | null;
  defaultTargetMode?: UnifiedImportTargetMode;
  targetProblemSetId?: string | null;
  targetProblemSetTitle?: string | null;
  initialJobId?: string | null;
  aiActionsEnabled?: boolean;
  onOpenChange: (open: boolean) => void;
  onApplied: () => Promise<void> | void;
}

export function UnifiedImportDialog({
  open,
  courseId = null,
  defaultTargetMode,
  targetProblemSetId = null,
  targetProblemSetTitle = null,
  initialJobId = null,
  aiActionsEnabled = true,
  onOpenChange,
  onApplied,
}: UnifiedImportDialogProps) {
  const t = useT();
  const { isAdmin = false } = useAuthRole();

  const initialTargetMode: UnifiedImportTargetMode =
    defaultTargetMode ??
    (targetProblemSetId ? "existing_set" : courseId ? "course_default" : "new_set");

  const [existingSources, setExistingSources] = useState<UploadedSourceInfo[]>([]);
  const [selectedItems, setSelectedItems] = useState<SelectedSourceItem[]>([]);
  const [uploadingName, setUploadingName] = useState<string | null>(null);
  const [uploadPercent, setUploadPercent] = useState(0);

  // 分析配置
  const [extractOutline, setExtractOutline] = useState(true);
  const [extractProblems, setExtractProblems] = useState(true);
  const [extractAnswers, setExtractAnswers] = useState(true);
  const [extractFlashcards, setExtractFlashcards] = useState(false);
  const [reorderByFile, setReorderByFile] = useState(false);
  const [useLlmParser, setUseLlmParser] = useState(true);
  const [maxLlmConcurrency, setMaxLlmConcurrency] = useState(128);
  const [llmConcurrency, setLlmConcurrency] = useState(8);
  const [pausedConcurrency, setPausedConcurrency] = useState(8);
  const [pausedConcurrencyDirty, setPausedConcurrencyDirty] = useState(false);
  const [sourcePriority, setSourcePriority] = useState<SourcePriority>("exercise");
  const [sourceLabel, setSourceLabel] = useState("");

  // 入库目标配置（v0.45.0 P5）
  const [targetMode, setTargetMode] = useState<UnifiedImportTargetMode>(initialTargetMode);
  const [selectedTargetSetId, setSelectedTargetSetId] = useState<string>(targetProblemSetId ?? "");
  const [editableSets, setEditableSets] = useState<ProblemSetSummary[]>([]);
  const [newSetTitle, setNewSetTitle] = useState("");
  const [newSetOrgMode, setNewSetOrgMode] = useState<"flat" | "workbook" | "past_papers">("flat");
  const [newSetVisibility, setNewSetVisibility] = useState<"private" | "internal_public" | "guest_public">("private");
  const [createSectionsFromChapters, setCreateSectionsFromChapters] = useState(false);
  const [mountToCourse, setMountToCourse] = useState(true);

  // 审核应用配置
  const [applyChapters, setApplyChapters] = useState(
    Boolean(courseId) && initialTargetMode === "course_default",
  );
  const [createNewChapters, setCreateNewChapters] = useState(true);
  const [applyProblems, setApplyProblems] = useState(true);
  const [applyFlashcards, setApplyFlashcards] = useState(Boolean(courseId));

  // 任务状态
  const [activeJobId, setActiveJobId] = useState<string | null>(initialJobId);
  const [job, setJob] = useState<UnifiedImportJobResponse | null>(null);
  const [pollEpoch, setPollEpoch] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [applying, setApplying] = useState(false);
  const [resumingMode, setResumingMode] = useState<"retry_llm" | "fallback_rules" | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const userEditedConcurrencyRef = useRef(false);
  const maxLlmConcurrencyRef = useRef(maxLlmConcurrency);
  const llmConcurrencyRef = useRef(llmConcurrency);
  const targetModeRef = useRef(targetMode);
  maxLlmConcurrencyRef.current = maxLlmConcurrency;
  llmConcurrencyRef.current = llmConcurrency;
  targetModeRef.current = targetMode;

  useEffect(() => {
    if (!open) {
      setActiveJobId(null);
      setJob(null);
      setError(null);
      setTargetMode(initialTargetMode);
      setSelectedTargetSetId(targetProblemSetId ?? "");
      setNewSetTitle("");
      setNewSetOrgMode("flat");
      setNewSetVisibility("private");
      setCreateSectionsFromChapters(false);
      setMountToCourse(true);
      setApplyChapters(Boolean(courseId) && initialTargetMode === "course_default");
      setCreateNewChapters(true);
      setApplyFlashcards(Boolean(courseId));
      setPausedConcurrencyDirty(false);
      userEditedConcurrencyRef.current = false;
      return;
    }
    if (initialJobId) {
      setActiveJobId(initialJobId);
    }
  }, [open, initialJobId, courseId, initialTargetMode, targetProblemSetId]);

  const handleTargetModeChange = useCallback(
    (nextMode: UnifiedImportTargetMode) => {
      setTargetMode(nextMode);
      if (nextMode === "course_default") {
        setApplyChapters(Boolean(courseId));
      } else {
        setApplyChapters(false);
        if (nextMode === "new_set" && (job?.chapter_plan?.items?.length ?? 0) > 0) {
          setCreateSectionsFromChapters(true);
        }
      }
    },
    [courseId, job?.chapter_plan?.items?.length],
  );

  // 打开弹窗时拉取当前用户可编辑的题目集列表（供「追加到已有题集」下拉框使用）
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    listProblemSets({ scope: "mine", limit: 100 })
      .then((res) => {
        if (!cancelled) {
          setEditableSets((res.items ?? []).filter((s) => s.can_edit));
        }
      })
      .catch(() => {
        // ignore
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  // 弹窗打开时拉取服务端并发配置（非破坏性合并，不覆盖用户修改或本地记忆值）
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const stored = readStoredConcurrency();
    if (stored !== null) {
      setLlmConcurrency((prev) => (userEditedConcurrencyRef.current ? prev : stored));
    }
    (async () => {
      try {
        const cfg = await getImportCenterConfig();
        if (cancelled || !cfg) return;
        const nextMax = Math.max(1, Math.min(4096, Math.floor(Number(cfg.max_llm_concurrency) || 128)));
        const nextDefault = clampConcurrency(Number(cfg.default_llm_concurrency) || 8, nextMax);
        setMaxLlmConcurrency(nextMax);
        setLlmConcurrency((prev) =>
          stored === null && !userEditedConcurrencyRef.current
            ? nextDefault
            : clampConcurrency(prev, nextMax),
        );
        setPausedConcurrency((prev) => clampConcurrency(prev, nextMax));
      } catch {
        // 降级保留默认 8 / 128
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open]);

  const handleChangeLlmConcurrency = useCallback(
    (nextVal: number) => {
      const clamped = clampConcurrency(nextVal, maxLlmConcurrency);
      userEditedConcurrencyRef.current = true;
      setLlmConcurrency(clamped);
      saveStoredConcurrency(clamped);
    },
    [maxLlmConcurrency],
  );

  const handleChangePausedConcurrency = useCallback(
    (nextVal: number) => {
      const clamped = clampConcurrency(nextVal, maxLlmConcurrency);
      setPausedConcurrency(clamped);
      setPausedConcurrencyDirty(true);
    },
    [maxLlmConcurrency],
  );

  // 弹窗打开时拉取已上传源文件列表
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    (async () => {
      try {
        const list = await listUploadedSources(courseId);
        if (!cancelled) {
          setExistingSources(Array.isArray(list) ? list : []);
        }
      } catch {
        // ignore
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, courseId]);

  const toSelectedItem = useCallback((src: UploadedSourceInfo): SelectedSourceItem => {
    const total = src.pdf_info?.page_count ?? 0;
    return {
      source: src,
      role: "auto",
      pageStart: "1",
      pageEnd: total > 0 ? String(total) : "",
      useVisionOcr: Boolean(src.pdf_info?.is_scanned),
    };
  }, []);

  // 轮询统一导入任务状态
  useEffect(() => {
    if (!open || !activeJobId) return;
    let stopped = false;
    let ctrl: AbortController | null = null;

    const poll = async () => {
      if (stopped) return;
      ctrl = new AbortController();
      try {
        const snap = await getUnifiedImportJob(activeJobId, ctrl.signal);
        if (stopped) return;
        setJob(snap);
        if (snap.status === "ready_for_review") {
          const effectiveCid = snap.course_id ?? courseId;
          const resolvedMode: UnifiedImportTargetMode =
            !effectiveCid && targetModeRef.current === "course_default"
              ? snap.target_problem_set_id
                ? "existing_set"
                : "new_set"
              : targetModeRef.current;
          if (resolvedMode !== targetModeRef.current) {
            setTargetMode(resolvedMode);
          }
          if (snap.target_problem_set_id && !selectedTargetSetId) {
            setSelectedTargetSetId(snap.target_problem_set_id);
          }
          setReorderByFile(Boolean(effectiveCid && snap.chapter_plan?.reorder_by_file));
          setApplyChapters(Boolean(effectiveCid) && resolvedMode === "course_default");
          setCreateNewChapters(!isSuspiciousChapterExplosion(snap.chapter_plan));
          if (resolvedMode !== "course_default" && (snap.chapter_plan?.items?.length ?? 0) > 0) {
            setCreateSectionsFromChapters(true);
          }
          return;
        }
        if (snap.status === "paused") {
          const cap = maxLlmConcurrencyRef.current;
          const jobConcurrency = Number(snap.options?.llm_concurrency);
          const initPaused =
            Number.isFinite(jobConcurrency) && jobConcurrency >= 1
              ? clampConcurrency(jobConcurrency, cap)
              : clampConcurrency(llmConcurrencyRef.current, cap);
          setPausedConcurrency(initPaused);
          setPausedConcurrencyDirty(false);
          notifyTaskCenterUpdated();
          return;
        }
        if (snap.status === "failed") {
          setError(snap.error || t("importCenter.analysisFailed"));
          return;
        }
        if (snap.status === "applied" || snap.status === "cancelled") {
          return;
        }
        pollTimerRef.current = setTimeout(() => void poll(), 2000);
      } catch (err) {
        if (stopped) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError((err as Error).message || t("importCenter.analysisFailed"));
      }
    };

    void poll();
    return () => {
      stopped = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      ctrl?.abort();
    };
  }, [open, activeJobId, pollEpoch, t]);

  const handleFilesSelected = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length === 0) return;
    setError(null);

    for (const file of files) {
      if (selectedItems.length >= 10) break;
      setUploadingName(file.name);
      setUploadPercent(0);
      try {
        const uploaded = await uploadFileChunked(courseId ?? null, file, {
          onProgress: (p) => setUploadPercent(p.percent),
        });
        setExistingSources((prev) => [
          uploaded,
          ...prev.filter((s) => s.source_id !== uploaded.source_id),
        ]);
        setSelectedItems((prev) => {
          if (prev.some((x) => x.source.source_id === uploaded.source_id)) return prev;
          return [...prev, toSelectedItem(uploaded)];
        });
      } catch (err) {
        setError((err as Error).message || t("quiz.import.chunkUploadFailed"));
      }
    }
    setUploadingName(null);
    setUploadPercent(0);
  };

  const handleAddExisting = (sourceId: string) => {
    if (!sourceId) return;
    const found = existingSources.find((s) => s.source_id === sourceId);
    if (!found) return;
    setSelectedItems((prev) => {
      if (prev.some((x) => x.source.source_id === sourceId) || prev.length >= 10) return prev;
      return [...prev, toSelectedItem(found)];
    });
  };

  const handleStartAnalysis = async () => {
    if (selectedItems.length === 0 || submitting || Boolean(uploadingName)) return;
    setError(null);
    setSubmitting(true);
    try {
      const created = await startUnifiedImportJob({
        course_id: courseId ?? null,
        target_problem_set_id:
          targetMode === "existing_set"
            ? selectedTargetSetId || targetProblemSetId || null
            : targetProblemSetId || null,
        sources: selectedItems.map((it) => {
          const isPdf = it.source.ext === ".pdf";
          const ps = it.pageStart.trim() ? Number.parseInt(it.pageStart.trim(), 10) : null;
          const pe = it.pageEnd.trim() ? Number.parseInt(it.pageEnd.trim(), 10) : null;
          return {
            source_id: it.source.source_id,
            role: it.role,
            page_start: isPdf && Number.isFinite(ps as number) ? ps : null,
            page_end: isPdf && Number.isFinite(pe as number) ? pe : null,
            use_vision_ocr: isPdf ? it.useVisionOcr : false,
          };
        }),
        extract_outline: extractOutline,
        extract_problems: extractProblems,
        extract_answers: extractAnswers,
        extract_flashcards: Boolean(courseId) && extractFlashcards,
        reorder_by_file: Boolean(courseId) && reorderByFile,
        use_llm_parser: aiActionsEnabled && useLlmParser,
        llm_concurrency:
          aiActionsEnabled && useLlmParser
            ? clampConcurrency(llmConcurrency, maxLlmConcurrency)
            : undefined,
        source_priority: sourcePriority,
        source_label: sourceLabel.trim() || null,
      });
      setJob(created);
      setActiveJobId(created.job_id);
      notifyTaskCenterUpdated();
    } catch (err) {
      setError((err as Error).message || t("importCenter.analysisFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelJob = async () => {
    if (!activeJobId || cancelling) return;
    setCancelling(true);
    try {
      await cancelUnifiedImportJob(activeJobId);
      setActiveJobId(null);
      setJob(null);
      notifyTaskCenterUpdated();
      toast.info(t("taskCenter.cancelRequested"));
    } catch (err) {
      setError((err as Error).message || t("taskCenter.cancelFailed"));
    } finally {
      setCancelling(false);
    }
  };

  const handleApply = async () => {
    if (!job || job.status !== "ready_for_review" || applying) return;
    if (targetMode === "existing_set" && !(selectedTargetSetId || targetProblemSetId)) {
      setError(t("importCenter.targetSelectRequired"));
      return;
    }
    setError(null);
    setApplying(true);
    try {
      const effectiveCourseId = job.course_id ?? courseId;
      const done = await applyUnifiedImportJob(job.job_id, {
        apply_chapters: Boolean(effectiveCourseId) && applyChapters,
        create_new_chapters: createNewChapters,
        reorder_by_file: Boolean(effectiveCourseId) && reorderByFile,
        apply_problems: applyProblems,
        apply_flashcards: Boolean(effectiveCourseId) && applyFlashcards,
        source_priority: sourcePriority,
        source_label: sourceLabel.trim() || null,
        target_mode: targetMode,
        target_problem_set_id:
          targetMode === "existing_set"
            ? selectedTargetSetId || targetProblemSetId || null
            : null,
        new_set_title: targetMode === "new_set" ? newSetTitle.trim() || null : null,
        new_set_organization_mode: newSetOrgMode,
        new_set_visibility: newSetVisibility,
        create_sections_from_chapters:
          targetMode !== "course_default" ? createSectionsFromChapters : false,
        mount_to_course: Boolean(effectiveCourseId) && mountToCourse,
      });
      setJob(done);
      notifyTaskCenterUpdated();
      const res = done.apply_result;
      const baseMsg = t("importCenter.applySuccess")
        .replace("{chapters}", String(res?.chapters_created ?? 0))
        .replace("{problems}", String(res?.problems_created ?? 0))
        .replace("{flashcards}", String(res?.flashcards_created ?? 0));
      const skippedCount = res?.problems_skipped_duplicates ?? 0;
      const skippedSuffix =
        skippedCount > 0
          ? t("importCenter.applySuccessSkippedSuffix").replace("{skipped}", String(skippedCount))
          : "";
      toast.success(`${baseMsg}${skippedSuffix}`);
      setActiveJobId(null);
      setJob(null);
      setSelectedItems([]);
      onOpenChange(false);
      await onApplied();
    } catch (err) {
      setError((err as Error).message || t("importCenter.applyFailed"));
    } finally {
      setApplying(false);
    }
  };

  const handleResumeJob = async (mode: "retry_llm" | "fallback_rules") => {
    if (!job || resumingMode) return;
    setResumingMode(mode);
    setError(null);
    try {
      const shouldSendConcurrency = mode === "retry_llm" && pausedConcurrencyDirty;
      const nextConcurrency = clampConcurrency(pausedConcurrency, maxLlmConcurrency);
      const resumed = shouldSendConcurrency
        ? await resumeUnifiedImportJob(job.job_id, mode, nextConcurrency)
        : await resumeUnifiedImportJob(job.job_id, mode);
      if (shouldSendConcurrency) {
        saveStoredConcurrency(nextConcurrency);
      }
      setPausedConcurrencyDirty(false);
      setJob(resumed);
      setPollEpoch((v) => v + 1);
      notifyTaskCenterUpdated();
    } catch (err) {
      setError((err as Error).message || t("importCenter.resumeFailed"));
    } finally {
      setResumingMode(null);
    }
  };

  const resetToSelectStep = () => {
    setActiveJobId(null);
    setJob(null);
    setError(null);
    setTargetMode(initialTargetMode);
    setApplyChapters(Boolean(courseId) && initialTargetMode === "course_default");
    setCreateNewChapters(true);
  };

  const isRunning = Boolean(job && (job.status === "running" || job.status === "applying"));
  const isPaused = Boolean(job && job.status === "paused");
  const isReview = Boolean(job && job.status === "ready_for_review");

  const getPauseCategoryLabel = (category?: string | null) => {
    switch (category) {
      case "quota_exhausted":
        return t("importCenter.pauseCategory.quota_exhausted");
      case "auth":
        return t("importCenter.pauseCategory.auth");
      case "rate_limit":
        return t("importCenter.pauseCategory.rate_limit");
      case "model_not_found":
        return t("importCenter.pauseCategory.model_not_found");
      case "timeout":
        return t("importCenter.pauseCategory.timeout");
      default:
        return t("importCenter.pauseCategory.unknown");
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && applying) return;
        onOpenChange(next);
      }}
    >
      <DialogContent
        className="max-w-3xl max-h-[88vh] flex flex-col"
        data-testid="unified-import-dialog"
      >
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Layers className="size-4 text-brand" />
            {t("importCenter.title")}
          </DialogTitle>
          <DialogDescription>{t("importCenter.description")}</DialogDescription>
        </DialogHeader>

        <div className="flex-1 min-h-0 overflow-y-auto space-y-4 pr-1">
          {!job ? (
            <>
              {/* 多文件上传区 */}
              <div className="rounded-xl border border-dashed border-border bg-muted/20 p-4 text-center space-y-2">
                <input
                  type="file"
                  multiple
                  disabled={Boolean(uploadingName) || submitting}
                  accept=".pdf,.docx,.txt,.md,.markdown,.json,.csv,.xlsx,.apkg,.png,.jpg,.jpeg,.webp"
                  onChange={(e) => void handleFilesSelected(e)}
                  className="text-xs file:mr-3 file:rounded-md file:border-0 file:bg-primary/10 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-primary hover:file:bg-primary/20"
                  data-testid="unified-import-file-input"
                />
                <p className="text-[11px] text-muted-foreground">{t("importCenter.dropHint")}</p>
              </div>

              {existingSources.length > 0 ? (
                <div className="flex items-center gap-2 text-xs">
                  <span className="text-muted-foreground shrink-0">
                    {t("quiz.import.reuseUploadedSource")}
                  </span>
                  <select
                    value=""
                    disabled={Boolean(uploadingName) || submitting}
                    onChange={(e) => handleAddExisting(e.target.value)}
                    className="flex-1 rounded-md border border-border bg-background px-2 py-1 text-xs"
                    data-testid="unified-import-reuse-select"
                  >
                    <option value="">{t("importCenter.addExistingPlaceholder")}</option>
                    {existingSources.map((src) => (
                      <option key={src.source_id} value={src.source_id}>
                        {src.filename} ({(src.size_bytes / (1024 * 1024)).toFixed(1)} MB
                        {src.pdf_info ? ` · ${src.pdf_info.page_count}p` : ""})
                      </option>
                    ))}
                  </select>
                </div>
              ) : null}

              {uploadingName ? (
                <div className="rounded-lg border border-brand/30 bg-brand/5 p-2.5 text-xs flex items-center justify-between">
                  <span className="flex items-center gap-1.5 truncate">
                    <Loader2 className="size-3.5 animate-spin text-brand shrink-0" />
                    {uploadingName}
                  </span>
                  <span className="text-muted-foreground">{uploadPercent}%</span>
                </div>
              ) : null}

              {/* 已选文件列表 + 角色与页码配置 */}
              {selectedItems.length > 0 ? (
                <div className="space-y-2">
                  {selectedItems.map((it, idx) => (
                    <div
                      key={it.source.source_id}
                      className="rounded-xl border border-border bg-background p-3 space-y-2 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium truncate flex items-center gap-1.5">
                          <FileUp className="size-3.5 text-brand shrink-0" />
                          {it.source.filename}
                        </span>
                        <div className="flex items-center gap-2 shrink-0">
                          <select
                            value={it.role}
                            onChange={(e) => {
                              const role = e.target.value as UnifiedImportSourceRole;
                              setSelectedItems((prev) =>
                                prev.map((row, i) => (i === idx ? { ...row, role } : row)),
                              );
                            }}
                            className="rounded-md border border-border bg-background px-2 py-1 text-[11px]"
                          >
                            <option value="auto">{t("importCenter.roleAuto")}</option>
                            <option value="questions">{t("importCenter.roleQuestions")}</option>
                            <option value="answers">{t("importCenter.roleAnswers")}</option>
                            <option value="mixed">{t("importCenter.roleMixed")}</option>
                            <option value="outline">{t("importCenter.roleOutline")}</option>
                          </select>
                          <button
                            type="button"
                            onClick={() =>
                              setSelectedItems((prev) => prev.filter((_, i) => i !== idx))
                            }
                            aria-label={t("importCenter.removeFile")}
                            className="p-1 text-muted-foreground hover:text-destructive"
                          >
                            <Trash2 className="size-3.5" />
                          </button>
                        </div>
                      </div>

                      {it.source.ext === ".pdf" && it.source.pdf_info ? (
                        <div className="space-y-1.5 pt-1 text-[11px]">
                          <div className="grid grid-cols-3 gap-2">
                            <label className="space-y-0.5">
                              <span className="text-muted-foreground">{t("quiz.import.pageStart")}</span>
                              <input
                                type="number"
                                min={1}
                                value={it.pageStart}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  setSelectedItems((prev) =>
                                    prev.map((row, i) => (i === idx ? { ...row, pageStart: val } : row)),
                                  );
                                }}
                                className="w-full rounded border border-border bg-background px-1.5 py-0.5"
                              />
                            </label>
                            <label className="space-y-0.5">
                              <span className="text-muted-foreground">{t("quiz.import.pageEnd")}</span>
                              <input
                                type="number"
                                min={1}
                                value={it.pageEnd}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  setSelectedItems((prev) =>
                                    prev.map((row, i) => (i === idx ? { ...row, pageEnd: val } : row)),
                                  );
                                }}
                                className="w-full rounded border border-border bg-background px-1.5 py-0.5"
                              />
                            </label>
                            <label className="flex items-end gap-1.5 pb-1 cursor-pointer text-muted-foreground">
                              <input
                                type="checkbox"
                                checked={it.useVisionOcr}
                                onChange={(e) => {
                                  const checked = e.target.checked;
                                  setSelectedItems((prev) =>
                                    prev.map((row, i) =>
                                      i === idx ? { ...row, useVisionOcr: checked } : row,
                                    ),
                                  );
                                }}
                              />
                              <span>VLM</span>
                            </label>
                          </div>
                          {it.useVisionOcr &&
                          Math.max(
                            0,
                            (Number.parseInt(it.pageEnd || String(it.source.pdf_info.page_count || 0), 10) || 0) -
                              (Number.parseInt(it.pageStart || "1", 10) || 1) +
                              1,
                          ) > 50 ? (
                            <p className="text-[11px] text-amber-700 dark:text-amber-300">
                              {t("quiz.import.vlmLargeRangeHint")}
                            </p>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : null}

              {/* 拆解目标与来源标签 */}
              <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2.5 text-xs">
                <div className="flex flex-wrap items-center gap-4 text-muted-foreground">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={extractOutline}
                      onChange={(e) => setExtractOutline(e.target.checked)}
                    />
                    {t("importCenter.optOutline")}
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={extractProblems}
                      onChange={(e) => setExtractProblems(e.target.checked)}
                    />
                    {t("importCenter.optProblems")}
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={extractAnswers}
                      onChange={(e) => setExtractAnswers(e.target.checked)}
                    />
                    {t("importCenter.optAnswers")}
                  </label>
                  {courseId ? (
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={extractFlashcards}
                        onChange={(e) => setExtractFlashcards(e.target.checked)}
                      />
                      {t("importCenter.optFlashcards")}
                    </label>
                  ) : null}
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

                {aiActionsEnabled && useLlmParser ? (
                  <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-border/60">
                    <span className="text-[11px] font-medium text-muted-foreground">
                      {t("importCenter.concurrencyLabel")}
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      {CONCURRENCY_PRESETS.filter((preset) => preset <= maxLlmConcurrency).map(
                        (preset) => (
                          <button
                            key={preset}
                            type="button"
                            data-testid={`unified-import-concurrency-preset-${preset}`}
                            onClick={() => handleChangeLlmConcurrency(preset)}
                            className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                              llmConcurrency === preset
                                ? "border-brand bg-brand/15 text-brand font-medium"
                                : "border-border bg-background text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            {preset}
                          </button>
                        ),
                      )}
                    </div>
                    <input
                      type="number"
                      min={1}
                      max={maxLlmConcurrency}
                      value={llmConcurrency}
                      data-testid="unified-import-concurrency-input"
                      onChange={(e) => {
                        const raw = Number.parseInt(e.target.value, 10);
                        if (Number.isFinite(raw)) {
                          handleChangeLlmConcurrency(raw);
                        }
                      }}
                      className="w-16 rounded-md border border-border bg-background px-2 py-0.5 text-xs font-mono"
                    />
                    <span className="text-[11px] text-muted-foreground">
                      {t("importCenter.concurrencyHint").replace("{max}", String(maxLlmConcurrency))}
                    </span>
                  </div>
                ) : null}

                <div className="grid grid-cols-2 gap-2 pt-1">
                  <label className="space-y-1">
                    <span className="text-[11px] text-muted-foreground">
                      {t("importCenter.sourcePriorityLabel")}
                    </span>
                    <select
                      value={sourcePriority}
                      onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                      className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs"
                    >
                      <option value="exercise">{t("bank.priority.exercise")}</option>
                      <option value="past_exam">{t("bank.priority.past_exam")}</option>
                      <option value="mock">{t("bank.priority.mock")}</option>
                      <option value="predicted">{t("bank.priority.predicted")}</option>
                    </select>
                  </label>
                  <label className="space-y-1">
                    <span className="text-[11px] text-muted-foreground">
                      {t("importCenter.sourceLabelInput")}
                    </span>
                    <input
                      type="text"
                      value={sourceLabel}
                      onChange={(e) => setSourceLabel(e.target.value)}
                      placeholder={t("importCenter.sourceLabelPlaceholder")}
                      className="w-full rounded-md border border-border bg-background px-2 py-1 text-xs"
                    />
                  </label>
                </div>
              </div>
            </>
          ) : isRunning ? (
            <div className="rounded-xl border border-brand/30 bg-brand/5 p-4 space-y-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-medium text-foreground">
                  <Loader2 className="size-4 animate-spin text-brand" />
                  {job.phase || t("importCenter.analyzing")}
                </span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={cancelling}
                  onClick={() => void handleCancelJob()}
                  className="h-6 px-2 text-[11px] text-muted-foreground hover:text-destructive"
                >
                  <XCircle className="size-3 mr-1" />
                  {t("taskCenter.cancel")}
                </Button>
              </div>
              <div className="h-1.5 w-full rounded-full bg-muted overflow-hidden">
                <div
                  className="h-full bg-brand transition-all duration-300"
                  style={{
                    width: `${
                      job.total_steps > 0
                        ? Math.max(8, Math.round((job.completed_steps / job.total_steps) * 100))
                        : 15
                    }%`,
                  }}
                />
              </div>
              <p className="text-[11px] text-muted-foreground">{t("importCenter.backgroundHint")}</p>
            </div>
          ) : isPaused && job ? (
            <div
              data-testid="unified-import-paused-banner"
              className="rounded-xl border border-amber-500/50 bg-amber-500/10 p-4 space-y-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-200">
                  <AlertTriangle className="size-4 shrink-0 text-amber-600 dark:text-amber-400" />
                  <span>{t("importCenter.pausedTitle")}</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Badge variant="outline" className="border-amber-500/40 text-amber-800 dark:text-amber-200 text-[11px]">
                    {getPauseCategoryLabel(job.pause_info?.category)}
                  </Badge>
                  {job.pause_info?.status_code ? (
                    <Badge variant="secondary" className="text-[11px] font-mono">
                      HTTP {job.pause_info.status_code}
                    </Badge>
                  ) : null}
                </div>
              </div>
              <p className="text-foreground leading-relaxed">
                {job.pause_info?.detail || job.pause_info?.message || t("importCenter.pausedDefaultHint")}
              </p>
              <p className="text-[11px] text-muted-foreground">
                {t("importCenter.pausedCheckpointHint")
                  .replace("{problems}", String(job.pause_info?.saved_problems_count ?? job.problem_count ?? 0))
                  .replace("{answers}", String(job.pause_info?.saved_answers_count ?? 0))}
              </p>
              <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-500/30 bg-background/70 px-2.5 py-2">
                <span className="text-[11px] font-medium text-foreground">
                  {t("importCenter.concurrencyLabel")}
                </span>
                <div className="flex flex-wrap items-center gap-1">
                  {CONCURRENCY_PRESETS.filter((preset) => preset <= maxLlmConcurrency).map(
                    (preset) => (
                      <button
                        key={preset}
                        type="button"
                        data-testid={`unified-import-paused-preset-${preset}`}
                        disabled={Boolean(resumingMode) || cancelling}
                        onClick={() => handleChangePausedConcurrency(preset)}
                        className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                          pausedConcurrency === preset
                            ? "border-brand bg-brand/15 text-brand font-medium"
                            : "border-border bg-background text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {preset}
                      </button>
                    ),
                  )}
                </div>
                <input
                  type="number"
                  min={1}
                  max={maxLlmConcurrency}
                  value={pausedConcurrency}
                  disabled={Boolean(resumingMode) || cancelling}
                  data-testid="unified-import-paused-concurrency-input"
                  onChange={(e) => {
                    const raw = Number.parseInt(e.target.value, 10);
                    if (Number.isFinite(raw)) {
                      handleChangePausedConcurrency(raw);
                    }
                  }}
                  className="w-16 rounded-md border border-border bg-background px-2 py-0.5 text-xs font-mono"
                />
                <span className="text-[11px] text-muted-foreground">
                  {t("importCenter.pausedConcurrencyHint")}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Button
                  type="button"
                  size="sm"
                  data-testid="unified-import-resume-llm-btn"
                  disabled={Boolean(resumingMode) || cancelling}
                  onClick={() => void handleResumeJob("retry_llm")}
                  className="gap-1.5"
                >
                  {resumingMode === "retry_llm" ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Play className="size-3.5" />
                  )}
                  {t("importCenter.resumeLlmBtn")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  data-testid="unified-import-resume-rules-btn"
                  disabled={Boolean(resumingMode) || cancelling}
                  onClick={() => void handleResumeJob("fallback_rules")}
                  className="gap-1.5"
                >
                  {resumingMode === "fallback_rules" ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="size-3.5" />
                  )}
                  {t("importCenter.resumeRulesBtn")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={Boolean(resumingMode) || cancelling}
                  onClick={() => void handleCancelJob()}
                  className="text-muted-foreground hover:text-destructive gap-1"
                >
                  <XCircle className="size-3.5" />
                  {t("taskCenter.cancel")}
                </Button>
              </div>
            </div>
          ) : isReview ? (
            <UnifiedImportReviewPanel
              job={job}
              hasCourseContext={Boolean(job.course_id ?? courseId)}
              applyChapters={applyChapters}
              onApplyChaptersChange={setApplyChapters}
              createNewChapters={createNewChapters}
              onCreateNewChaptersChange={setCreateNewChapters}
              reorderByFile={reorderByFile}
              onReorderByFileChange={setReorderByFile}
              applyProblems={applyProblems}
              onApplyProblemsChange={setApplyProblems}
              applyFlashcards={applyFlashcards}
              onApplyFlashcardsChange={setApplyFlashcards}
              targetMode={targetMode}
              onTargetModeChange={handleTargetModeChange}
              selectedTargetSetId={selectedTargetSetId}
              onSelectedTargetSetIdChange={setSelectedTargetSetId}
              targetProblemSetTitle={targetProblemSetTitle}
              editableSets={editableSets}
              newSetTitle={newSetTitle}
              onNewSetTitleChange={setNewSetTitle}
              newSetOrgMode={newSetOrgMode}
              onNewSetOrgModeChange={setNewSetOrgMode}
              newSetVisibility={newSetVisibility}
              onNewSetVisibilityChange={setNewSetVisibility}
              createSectionsFromChapters={createSectionsFromChapters}
              onCreateSectionsFromChaptersChange={setCreateSectionsFromChapters}
              mountToCourse={mountToCourse}
              onMountToCourseChange={setMountToCourse}
              isAdmin={isAdmin}
              disabled={applying}
            />
          ) : (
            <div className="rounded-xl border border-border bg-muted/20 p-4 text-xs text-muted-foreground space-y-2">
              <p>{job.phase || job.status}</p>
              <Button type="button" size="sm" variant="outline" onClick={resetToSelectStep}>
                {t("importCenter.startNewBtn")}
              </Button>
            </div>
          )}

          {error ? (
            <p role="alert" className="text-xs text-destructive">
              {error}
            </p>
          ) : null}
        </div>

        {applying ? (
          <div
            role="status"
            data-testid="unified-import-applying-banner"
            className="shrink-0 flex items-center gap-2 rounded-lg border border-brand/40 bg-brand/10 px-3 py-2 text-xs text-foreground"
          >
            <Loader2 className="size-4 animate-spin text-brand shrink-0" />
            <span>{t("importCenter.applyingBanner")}</span>
          </div>
        ) : null}

        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={applying}
            onClick={() => onOpenChange(false)}
          >
            {t("general.cancel")}
          </Button>
          {!job ? (
            <Button
              type="button"
              size="sm"
              disabled={selectedItems.length === 0 || submitting || Boolean(uploadingName)}
              data-testid="unified-import-start-btn"
              onClick={() => void handleStartAnalysis()}
            >
              {submitting ? (
                <>
                  <Loader2 className="size-3.5 animate-spin mr-1" />
                  {t("importCenter.startingAnalysisBtn")}
                </>
              ) : (
                t("importCenter.startAnalysisBtn")
              )}
            </Button>
          ) : isReview ? (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={applying || cancelling}
                onClick={() => void handleCancelJob()}
              >
                {t("importCenter.discardBtn")}
              </Button>
              <Button
                type="button"
                size="sm"
                disabled={applying}
                data-testid="unified-import-apply-btn"
                onClick={() => void handleApply()}
              >
                {applying ? (
                  <>
                    <Loader2 className="size-3.5 animate-spin mr-1" />
                    {t("importCenter.applyingBtn")}
                  </>
                ) : (
                  t("importCenter.confirmApplyBtn")
                )}
              </Button>
            </>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
