"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileText,
  FileUp,
  Layers,
  Loader2,
  Play,
  Plus,
  RotateCcw,
  SlidersHorizontal,
  Trash2,
  XCircle,
} from "lucide-react";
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
  type PaperKind,
  type ProblemSetSummary,
  type SourcePriority,
  type UnifiedImportJobResponse,
  type UnifiedImportMode,
  type UnifiedImportPaperGroupSpec,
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
  paperGroupId: string;
}

interface InlineTextDraft {
  id: string;
  title: string;
  content: string;
  role: UnifiedImportSourceRole;
  paperGroupId: string;
}

interface PaperGroupDraft {
  groupId: string;
  title: string;
  paperKind: PaperKind;
  examShield: boolean;
  durationMinutes: string;
  year: string;
}

/** 按文件名中的 4 位年份或去“答案/解析/试题/试卷”后缀的前缀启发式推断分卷组键。 */
function inferPaperGroupFromName(filename: string): { groupId: string; title: string; year: string } {
  const stem = filename.replace(/\.[^.]+$/, "").trim();
  const yearMatch = stem.match(/(19\d{2}|20\d{2})/);
  if (yearMatch) {
    const yr = yearMatch[1];
    return { groupId: `paper-${yr}`, title: `${yr} 试卷`, year: yr };
  }
  const cleaned = stem
    .replace(/([_\-\s]*)(参考答案|答案与解析|答案|解析|试题|试卷|原题|题干|questions?|answers?)$/i, "")
    .trim();
  const base = cleaned || stem || "默认试卷";
  return { groupId: `paper-${base.slice(0, 24)}`, title: base.slice(0, 60), year: "" };
}

interface UnifiedImportDialogProps {
  open: boolean;
  courseId?: string | null;
  defaultTargetMode?: UnifiedImportTargetMode;
  defaultImportMode?: UnifiedImportMode;
  defaultContentNodeId?: string | null;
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
  defaultImportMode = "bank",
  defaultContentNodeId = null,
  targetProblemSetId = null,
  targetProblemSetTitle = null,
  initialJobId = null,
  aiActionsEnabled = true,
  onOpenChange,
  onApplied,
}: UnifiedImportDialogProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const { isAdmin = false } = useAuthRole();

  const initialTargetMode: UnifiedImportTargetMode =
    defaultTargetMode ??
    (targetProblemSetId ? "existing_set" : courseId ? "course_default" : "new_set");

  const [existingSources, setExistingSources] = useState<UploadedSourceInfo[]>([]);
  const [selectedItems, setSelectedItems] = useState<SelectedSourceItem[]>([]);
  const [inputModeTab, setInputModeTab] = useState<"files" | "text">("files");
  const [inlineTexts, setInlineTexts] = useState<InlineTextDraft[]>([]);
  const [draftTextTitle, setDraftTextTitle] = useState("");
  const [draftTextBody, setDraftTextBody] = useState("");
  const [draftTextRole, setDraftTextRole] = useState<UnifiedImportSourceRole>("mixed");
  const [importMode, setImportMode] = useState<UnifiedImportMode>(defaultImportMode);
  const [singlePaperTitle, setSinglePaperTitle] = useState("");
  const [singlePaperKind, setSinglePaperKind] = useState<PaperKind>("past_exam");
  const [singlePaperShield, setSinglePaperShield] = useState(true);
  const [singlePaperDuration, setSinglePaperDuration] = useState("90");
  const [singlePaperYear, setSinglePaperYear] = useState("");
  const [paperGroups, setPaperGroups] = useState<PaperGroupDraft[]>([]);
  const [showAdvanced, setShowAdvanced] = useState(false);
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
  const [sectionChapterStrategy, setSectionChapterStrategy] = useState<
    "from_files" | "ai_reorganize" | "none"
  >("ai_reorganize");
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
  const sectionStrategyTouchedRef = useRef(false);
  const newSetOrgModeTouchedRef = useRef(false);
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
      setImportMode(defaultImportMode);
      setInputModeTab("files");
      setInlineTexts([]);
      setDraftTextTitle("");
      setDraftTextBody("");
      setDraftTextRole("mixed");
      setSinglePaperTitle("");
      setSinglePaperKind("past_exam");
      setSinglePaperShield(true);
      setSinglePaperDuration("90");
      setSinglePaperYear("");
      setPaperGroups([]);
      setShowAdvanced(false);
      setSelectedTargetSetId(targetProblemSetId ?? "");
      setNewSetTitle("");
      setNewSetOrgMode("flat");
      setNewSetVisibility("private");
      setSectionChapterStrategy("ai_reorganize");
      sectionStrategyTouchedRef.current = false;
      newSetOrgModeTouchedRef.current = false;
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
        if (
          nextMode === "new_set" &&
          importMode === "bank" &&
          sectionChapterStrategy !== "none" &&
          !newSetOrgModeTouchedRef.current
        ) {
          setNewSetOrgMode("workbook");
        }
      }
    },
    [courseId, importMode, sectionChapterStrategy],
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

  const ensurePaperGroup = useCallback((name: string): string => {
    const inferred = inferPaperGroupFromName(name);
    setPaperGroups((prev) => {
      if (prev.some((g) => g.groupId === inferred.groupId)) return prev;
      return [
        ...prev,
        {
          groupId: inferred.groupId,
          title: inferred.title,
          paperKind: "past_exam",
          examShield: true,
          durationMinutes: "90",
          year: inferred.year,
        },
      ];
    });
    return inferred.groupId;
  }, []);

  const toSelectedItem = useCallback(
    (src: UploadedSourceInfo): SelectedSourceItem => {
      const total = src.pdf_info?.page_count ?? 0;
      const gid = ensurePaperGroup(src.filename);
      return {
        source: src,
        role: "auto",
        pageStart: "1",
        pageEnd: total > 0 ? String(total) : "",
        useVisionOcr: Boolean(src.pdf_info?.is_scanned),
        paperGroupId: gid,
      };
    },
    [ensurePaperGroup],
  );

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
        const snapImportMode = snap.options?.import_mode;
        if (
          snapImportMode === "bank" ||
          snapImportMode === "single_paper" ||
          snapImportMode === "multi_paper"
        ) {
          setImportMode(snapImportMode);
        }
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
          if (resolvedMode !== "course_default" && !sectionStrategyTouchedRef.current) {
            const fileChapterCount = snap.chapter_plan?.items?.length ?? 0;
            const totalCnt = snap.chapter_hint_stats?.total ?? snap.problem_count ?? 0;
            const withoutCnt = snap.chapter_hint_stats?.without_hint ?? 0;
            const nextStrategy: "from_files" | "ai_reorganize" =
              fileChapterCount === 0 || (totalCnt > 0 && withoutCnt / totalCnt > 0.3)
                ? "ai_reorganize"
                : "from_files";
            setSectionChapterStrategy(nextStrategy);
            if (
              resolvedMode === "new_set" &&
              (snapImportMode ?? importMode) === "bank" &&
              !newSetOrgModeTouchedRef.current
            ) {
              setNewSetOrgMode("workbook");
            }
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
          setError(snap.error || tRef.current("importCenter.analysisFailed"));
          return;
        }
        if (snap.status === "applied" || snap.status === "cancelled") {
          return;
        }
        pollTimerRef.current = setTimeout(() => void poll(), 2000);
      } catch (err) {
        if (stopped) return;
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError((err as Error).message || tRef.current("importCenter.analysisFailed"));
      }
    };

    void poll();
    return () => {
      stopped = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      ctrl?.abort();
    };
  }, [open, activeJobId, pollEpoch]);

  const handleFilesSelected = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length === 0) return;
    setError(null);

    for (const file of files) {
      if (selectedItems.length >= 20) break;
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
      if (prev.some((x) => x.source.source_id === sourceId) || prev.length >= 20) return prev;
      return [...prev, toSelectedItem(found)];
    });
  };

  const handleAddInlineText = () => {
    const body = draftTextBody.trim();
    if (!body) return;
    const title = draftTextTitle.trim() || `粘贴文本 ${inlineTexts.length + 1}`;
    const gid = ensurePaperGroup(title);
    setInlineTexts((prev) => [
      ...prev,
      {
        id: `txt-${Date.now()}-${prev.length}`,
        title,
        content: body,
        role: draftTextRole,
        paperGroupId: gid,
      },
    ]);
    setDraftTextTitle("");
    setDraftTextBody("");
  };

  const handleStartAnalysis = async () => {
    const totalInputs = selectedItems.length + inlineTexts.length;
    if (totalInputs === 0 || submitting || Boolean(uploadingName)) return;
    setError(null);
    setSubmitting(true);
    try {
      const buildPaperGroupsPayload = (): UnifiedImportPaperGroupSpec[] => {
        if (importMode === "single_paper") {
          const parsedDur = Number.parseInt(singlePaperDuration, 10);
          const parsedYr = Number.parseInt(singlePaperYear, 10);
          const fallbackName =
            selectedItems[0]?.source.filename.replace(/\.[^.]+$/, "") ||
            inlineTexts[0]?.title ||
            "导入试卷";
          return [
            {
              group_id: "single",
              title: singlePaperTitle.trim() || fallbackName,
              paper_kind: singlePaperKind,
              exam_shield: singlePaperShield,
              duration_minutes: Number.isFinite(parsedDur) && parsedDur >= 5 ? parsedDur : 90,
              year: Number.isFinite(parsedYr) && parsedYr >= 1900 && parsedYr <= 2100 ? parsedYr : null,
            },
          ];
        }
        if (importMode === "multi_paper") {
          return paperGroups.map((g) => {
            const parsedDur = Number.parseInt(g.durationMinutes, 10);
            const parsedYr = Number.parseInt(g.year, 10);
            return {
              group_id: g.groupId,
              title: g.title.trim() || g.groupId,
              paper_kind: g.paperKind,
              exam_shield: g.examShield,
              duration_minutes: Number.isFinite(parsedDur) && parsedDur >= 5 ? parsedDur : 90,
              year: Number.isFinite(parsedYr) && parsedYr >= 1900 && parsedYr <= 2100 ? parsedYr : null,
            };
          });
        }
        return [];
      };

      const created = await startUnifiedImportJob({
        course_id: courseId ?? null,
        target_problem_set_id:
          targetMode === "existing_set"
            ? selectedTargetSetId || targetProblemSetId || null
            : targetProblemSetId || null,
        import_mode: importMode,
        paper_groups: buildPaperGroupsPayload(),
        sources: selectedItems.map((it) => {
          const isPdf = it.source.ext === ".pdf";
          const ps = it.pageStart.trim() ? Number.parseInt(it.pageStart.trim(), 10) : null;
          const pe = it.pageEnd.trim() ? Number.parseInt(it.pageEnd.trim(), 10) : null;
          return {
            source_id: it.source.source_id,
            role: it.role,
            paper_group_id: importMode === "multi_paper" ? it.paperGroupId : "single",
            page_start: isPdf && Number.isFinite(ps as number) ? ps : null,
            page_end: isPdf && Number.isFinite(pe as number) ? pe : null,
            use_vision_ocr: isPdf ? it.useVisionOcr : false,
          };
        }),
        inline_texts: inlineTexts.map((txt) => ({
          title: txt.title,
          content: txt.content,
          role: txt.role,
          paper_group_id: importMode === "multi_paper" ? txt.paperGroupId : "single",
        })),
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
        target_content_node_id: defaultContentNodeId || null,
        new_set_title: targetMode === "new_set" ? newSetTitle.trim() || null : null,
        new_set_organization_mode:
          importMode !== "bank" ? "past_papers" : newSetOrgMode,
        new_set_visibility: newSetVisibility,
        create_sections_from_chapters:
          targetMode !== "course_default" && importMode === "bank"
            ? sectionChapterStrategy === "from_files"
            : false,
        section_chapter_strategy:
          targetMode !== "course_default" && importMode === "bank"
            ? sectionChapterStrategy
            : undefined,
        mount_to_course: Boolean(effectiveCourseId) && mountToCourse,
        import_mode: importMode,
        paper_groups:
          importMode === "multi_paper"
            ? paperGroups.map((g) => ({
                group_id: g.groupId,
                title: g.title.trim() || g.groupId,
                paper_kind: g.paperKind,
                exam_shield: g.examShield,
                duration_minutes: Math.max(5, Number.parseInt(g.durationMinutes, 10) || 90),
                year: (() => {
                  const y = Number.parseInt(g.year, 10);
                  return Number.isFinite(y) && y >= 1900 && y <= 2100 ? y : null;
                })(),
              }))
            : undefined,
        single_paper_config:
          importMode === "single_paper"
            ? {
                group_id: "single",
                title:
                  singlePaperTitle.trim() ||
                  selectedItems[0]?.source.filename.replace(/\.[^.]+$/, "") ||
                  inlineTexts[0]?.title ||
                  "导入试卷",
                paper_kind: singlePaperKind,
                exam_shield: singlePaperShield,
                duration_minutes: Math.max(5, Number.parseInt(singlePaperDuration, 10) || 90),
                year: (() => {
                  const y = Number.parseInt(singlePaperYear, 10);
                  return Number.isFinite(y) && y >= 1900 && y <= 2100 ? y : null;
                })(),
              }
            : undefined,
      });
      setJob(done);
      notifyTaskCenterUpdated();
      const res = done.apply_result;
      const reportedChapters =
        targetMode !== "course_default"
          ? (res?.sections_created ?? 0)
          : (res?.chapters_created ?? 0);
      const baseMsg = t("importCenter.applySuccess")
        .replace("{chapters}", String(reportedChapters))
        .replace("{problems}", String(res?.problems_created ?? 0))
        .replace("{flashcards}", String(res?.flashcards_created ?? 0));
      const skippedCount = res?.problems_skipped_duplicates ?? 0;
      const skippedSuffix =
        skippedCount > 0
          ? t("importCenter.applySuccessSkippedSuffix").replace("{skipped}", String(skippedCount))
          : "";
      toast.success(`${baseMsg}${skippedSuffix}`);
      if (res?.ai_chapter_reconcile?.status === "failed") {
        toast.warning(t("importCenter.aiChapterReconcileFallbackWarning"));
      }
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
    setSectionChapterStrategy("ai_reorganize");
    sectionStrategyTouchedRef.current = false;
    newSetOrgModeTouchedRef.current = false;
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
              {/* R7 前置入库形态选择：按章节/题池 vs 合并1套卷 vs 拆多套卷 */}
              <div className="space-y-1.5">
                <span className="text-xs font-medium text-foreground">
                  {t("importCenter.importModeLabel")}
                </span>
                <div className="grid grid-cols-3 gap-2">
                  {(
                    [
                      {
                        id: "bank" as const,
                        title: t("importCenter.modeBankTitle"),
                        desc: t("importCenter.modeBankDesc"),
                      },
                      {
                        id: "single_paper" as const,
                        title: t("importCenter.modeSinglePaperTitle"),
                        desc: t("importCenter.modeSinglePaperDesc"),
                      },
                      {
                        id: "multi_paper" as const,
                        title: t("importCenter.modeMultiPaperTitle"),
                        desc: t("importCenter.modeMultiPaperDesc"),
                      },
                    ] as const
                  ).map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      data-testid={`unified-import-mode-${opt.id}`}
                      onClick={() => setImportMode(opt.id)}
                      className={`rounded-xl border p-2.5 text-left transition-colors ${
                        importMode === opt.id
                          ? "border-brand bg-brand/10"
                          : "border-border bg-background hover:bg-muted/30"
                      }`}
                    >
                      <div className="text-xs font-semibold text-foreground">{opt.title}</div>
                      <div className="mt-0.5 text-[11px] text-muted-foreground leading-snug">
                        {opt.desc}
                      </div>
                    </button>
                  ))}
                </div>
              </div>

              {/* 单卷配置行 */}
              {importMode === "single_paper" && (
                <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2 text-xs">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <input
                      type="text"
                      value={singlePaperTitle}
                      onChange={(e) => setSinglePaperTitle(e.target.value)}
                      placeholder={t("importCenter.paperTitlePlaceholder")}
                      data-testid="unified-import-single-paper-title"
                      className="rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        value={singlePaperKind}
                        onChange={(e) => {
                          const next = e.target.value as PaperKind;
                          setSinglePaperKind(next);
                          setSinglePaperShield(next !== "practice");
                        }}
                        className="rounded-md border border-border bg-background px-2 py-1.5 text-xs flex-1 min-w-[96px]"
                      >
                        <option value="past_exam">{t("problemBank.shield.kindPastExam")}</option>
                        <option value="mock">{t("problemBank.shield.kindMock")}</option>
                        <option value="practice">{t("problemBank.shield.kindPractice")}</option>
                      </select>
                      <input
                        type="number"
                        min={5}
                        max={600}
                        value={singlePaperDuration}
                        onChange={(e) => setSinglePaperDuration(e.target.value)}
                        placeholder={t("exam.durationMin")}
                        className="w-20 rounded-md border border-border bg-background px-2 py-1.5 text-xs"
                      />
                      <input
                        type="number"
                        min={1900}
                        max={2100}
                        value={singlePaperYear}
                        onChange={(e) => setSinglePaperYear(e.target.value)}
                        placeholder={t("workshop.paperYearPlaceholder")}
                        className="w-20 rounded-md border border-border bg-background px-2 py-1.5 text-xs"
                      />
                    </div>
                  </div>
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground cursor-pointer">
                    <input
                      type="checkbox"
                      checked={singlePaperShield}
                      onChange={(e) => setSinglePaperShield(e.target.checked)}
                    />
                    {t("problemBank.shield.defaultShieldToggle")}
                  </label>
                </div>
              )}

              {/* 多卷分卷组管理（可增删、改名、设保护） */}
              {importMode === "multi_paper" && (
                <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-foreground">
                      {t("importCenter.paperGroupsTitle")}
                    </span>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-6 px-2 text-[11px] gap-1"
                      onClick={() => {
                        const nextIdx = paperGroups.length + 1;
                        setPaperGroups((prev) => [
                          ...prev,
                          {
                            groupId: `paper-custom-${Date.now()}`,
                            title: `${t("importCenter.defaultPaperPrefix")} ${nextIdx}`,
                            paperKind: "past_exam",
                            examShield: true,
                            durationMinutes: "90",
                            year: "",
                          },
                        ]);
                      }}
                    >
                      <Plus className="size-3" />
                      {t("importCenter.addPaperGroupBtn")}
                    </Button>
                  </div>
                  {paperGroups.length === 0 ? (
                    <p className="text-[11px] text-muted-foreground">
                      {t("importCenter.paperGroupsEmptyHint")}
                    </p>
                  ) : (
                    <div className="space-y-1.5">
                      {paperGroups.map((g, gIdx) => (
                        <div
                          key={g.groupId}
                          className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border/60 bg-background px-2.5 py-1.5"
                        >
                          <input
                            type="text"
                            value={g.title}
                            onChange={(e) => {
                              const val = e.target.value;
                              setPaperGroups((prev) =>
                                prev.map((row, i) => (i === gIdx ? { ...row, title: val } : row)),
                              );
                            }}
                            className="flex-1 min-w-[140px] rounded border border-border bg-background px-2 py-0.5 text-xs"
                          />
                          <select
                            value={g.paperKind}
                            onChange={(e) => {
                              const next = e.target.value as PaperKind;
                              setPaperGroups((prev) =>
                                prev.map((row, i) =>
                                  i === gIdx
                                    ? { ...row, paperKind: next, examShield: next !== "practice" }
                                    : row,
                                ),
                              );
                            }}
                            className="rounded border border-border bg-background px-1.5 py-0.5 text-[11px]"
                          >
                            <option value="past_exam">{t("problemBank.shield.kindPastExam")}</option>
                            <option value="mock">{t("problemBank.shield.kindMock")}</option>
                            <option value="practice">{t("problemBank.shield.kindPractice")}</option>
                          </select>
                          <label className="inline-flex items-center gap-1 text-[11px] text-muted-foreground cursor-pointer">
                            <input
                              type="checkbox"
                              checked={g.examShield}
                              onChange={(e) => {
                                const checked = e.target.checked;
                                setPaperGroups((prev) =>
                                  prev.map((row, i) =>
                                    i === gIdx ? { ...row, examShield: checked } : row,
                                  ),
                                );
                              }}
                            />
                            🔒
                          </label>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* 输入源切换：上传文件 / 粘贴文本 */}
              <div className="flex items-center gap-1.5 border-b border-border/60 pb-1.5">
                <button
                  type="button"
                  data-testid="unified-import-tab-files"
                  onClick={() => setInputModeTab("files")}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1 text-xs font-medium transition-colors ${
                    inputModeTab === "files"
                      ? "bg-brand/15 text-brand"
                      : "text-muted-foreground hover:bg-muted"
                  }`}
                >
                  <FileUp className="size-3.5" />
                  {t("importCenter.tabFiles")}
                  {selectedItems.length > 0 && ` (${selectedItems.length})`}
                </button>
                <button
                  type="button"
                  data-testid="unified-import-tab-text"
                  onClick={() => setInputModeTab("text")}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1 text-xs font-medium transition-colors ${
                    inputModeTab === "text"
                      ? "bg-brand/15 text-brand"
                      : "text-muted-foreground hover:bg-muted"
                  }`}
                >
                  <FileText className="size-3.5" />
                  {t("importCenter.tabPasteText")}
                  {inlineTexts.length > 0 && ` (${inlineTexts.length})`}
                </button>
              </div>

              {inputModeTab === "files" ? (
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
                </>
              ) : (
                /* 粘贴纯文本区 */
                <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={draftTextTitle}
                      onChange={(e) => setDraftTextTitle(e.target.value)}
                      placeholder={t("importCenter.pasteTitlePlaceholder")}
                      data-testid="unified-import-paste-title"
                      className="flex-1 min-w-[160px] rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                    />
                    <select
                      value={draftTextRole}
                      onChange={(e) => setDraftTextRole(e.target.value as UnifiedImportSourceRole)}
                      className="rounded-md border border-border bg-background px-2 py-1.5 text-xs"
                    >
                      <option value="mixed">{t("importCenter.roleMixed")}</option>
                      <option value="questions">{t("importCenter.roleQuestions")}</option>
                      <option value="answers">{t("importCenter.roleAnswers")}</option>
                      <option value="auto">{t("importCenter.roleAuto")}</option>
                    </select>
                  </div>
                  <textarea
                    rows={5}
                    value={draftTextBody}
                    onChange={(e) => setDraftTextBody(e.target.value)}
                    placeholder={t("importCenter.pasteContentPlaceholder")}
                    data-testid="unified-import-paste-content"
                    className="w-full rounded-md border border-border bg-background p-2.5 text-xs font-mono"
                  />
                  <div className="flex justify-end">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      data-testid="unified-import-add-text-btn"
                      disabled={!draftTextBody.trim()}
                      onClick={handleAddInlineText}
                      className="gap-1 text-xs"
                    >
                      <Plus className="size-3.5" />
                      {t("importCenter.addPastedTextBtn")}
                    </Button>
                  </div>
                </div>
              )}

              {/* 已添加的纯文本源列表 */}
              {inlineTexts.length > 0 && (
                <div className="space-y-1.5">
                  {inlineTexts.map((txt, idx) => (
                    <div
                      key={txt.id}
                      className="flex items-center justify-between gap-2 rounded-xl border border-border bg-background px-3 py-2 text-xs"
                    >
                      <span className="truncate font-medium flex items-center gap-1.5">
                        <FileText className="size-3.5 text-brand shrink-0" />
                        {txt.title}
                        <span className="text-[11px] text-muted-foreground font-normal">
                          ({txt.content.length} chars)
                        </span>
                      </span>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {importMode === "multi_paper" && paperGroups.length > 0 && (
                          <select
                            value={txt.paperGroupId}
                            onChange={(e) => {
                              const gid = e.target.value;
                              setInlineTexts((prev) =>
                                prev.map((row, i) => (i === idx ? { ...row, paperGroupId: gid } : row)),
                              );
                            }}
                            className="rounded-md border border-border bg-background px-2 py-0.5 text-[11px]"
                          >
                            {paperGroups.map((g) => (
                              <option key={g.groupId} value={g.groupId}>
                                {g.title}
                              </option>
                            ))}
                          </select>
                        )}
                        <button
                          type="button"
                          onClick={() =>
                            setInlineTexts((prev) => prev.filter((_, i) => i !== idx))
                          }
                          className="p-1 text-muted-foreground hover:text-destructive"
                          aria-label={t("general.delete")}
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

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
                          {importMode === "multi_paper" && paperGroups.length > 0 && (
                            <select
                              value={it.paperGroupId}
                              onChange={(e) => {
                                const gid = e.target.value;
                                setSelectedItems((prev) =>
                                  prev.map((row, i) =>
                                    i === idx ? { ...row, paperGroupId: gid } : row,
                                  ),
                                );
                              }}
                              className="rounded-md border border-border bg-background px-2 py-1 text-[11px] max-w-[130px]"
                            >
                              {paperGroups.map((g) => (
                                <option key={g.groupId} value={g.groupId}>
                                  {g.title}
                                </option>
                              ))}
                            </select>
                          )}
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

              {/* 拆解目标与高级解析设置（默认折叠减轻认知负担） */}
              <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2.5 text-xs">
                <button
                  type="button"
                  data-testid="unified-import-advanced-toggle"
                  onClick={() => setShowAdvanced((v) => !v)}
                  className="flex w-full items-center justify-between text-xs font-medium text-foreground"
                >
                  <span className="inline-flex items-center gap-1.5">
                    <SlidersHorizontal className="size-3.5 text-muted-foreground" />
                    {t("importCenter.advancedSettingsToggle")}
                  </span>
                  {showAdvanced ? (
                    <ChevronDown className="size-3.5 text-muted-foreground" />
                  ) : (
                    <ChevronRight className="size-3.5 text-muted-foreground" />
                  )}
                </button>
                {showAdvanced && (
                  <>
                <div className="flex flex-wrap items-center gap-4 text-muted-foreground pt-1 border-t border-border/50">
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
                  </>
                )}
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
            <div className="space-y-3">
              {importMode !== "bank" && (
                <div
                  data-testid="unified-import-review-papers-box"
                  className="rounded-xl border border-brand/30 bg-brand/5 p-3 space-y-2 text-xs"
                >
                  <div className="font-semibold text-foreground">
                    {importMode === "single_paper"
                      ? t("importCenter.modeSinglePaperTitle")
                      : t("importCenter.paperGroupsTitle")}
                  </div>
                  {importMode === "single_paper" ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        value={singlePaperTitle}
                        onChange={(e) => setSinglePaperTitle(e.target.value)}
                        placeholder={t("importCenter.paperTitlePlaceholder")}
                        className="flex-1 min-w-[160px] rounded-md border border-border bg-background px-2 py-1 text-xs"
                      />
                      <label className="inline-flex items-center gap-1 text-[11px] text-muted-foreground cursor-pointer">
                        <input
                          type="checkbox"
                          checked={singlePaperShield}
                          onChange={(e) => setSinglePaperShield(e.target.checked)}
                        />
                        🔒 {t("problemBank.shield.defaultShieldToggle")}
                      </label>
                    </div>
                  ) : (
                    <div className="space-y-1.5">
                      {paperGroups.map((g, gIdx) => (
                        <div
                          key={g.groupId}
                          className="flex flex-wrap items-center gap-2 rounded-lg border border-border/60 bg-background px-2.5 py-1.5"
                        >
                          <input
                            type="text"
                            value={g.title}
                            onChange={(e) => {
                              const val = e.target.value;
                              setPaperGroups((prev) =>
                                prev.map((row, i) => (i === gIdx ? { ...row, title: val } : row)),
                              );
                            }}
                            className="flex-1 min-w-[140px] rounded border border-border bg-background px-2 py-0.5 text-xs"
                          />
                          <label className="inline-flex items-center gap-1 text-[11px] text-muted-foreground cursor-pointer">
                            <input
                              type="checkbox"
                              checked={g.examShield}
                              onChange={(e) => {
                                const checked = e.target.checked;
                                setPaperGroups((prev) =>
                                  prev.map((row, i) =>
                                    i === gIdx ? { ...row, examShield: checked } : row,
                                  ),
                                );
                              }}
                            />
                            🔒
                          </label>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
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
              onNewSetOrgModeChange={(mode) => {
                newSetOrgModeTouchedRef.current = true;
                setNewSetOrgMode(mode);
              }}
              newSetVisibility={newSetVisibility}
              onNewSetVisibilityChange={setNewSetVisibility}
              importMode={importMode}
              sectionChapterStrategy={sectionChapterStrategy}
              onSectionChapterStrategyChange={(strategy) => {
                sectionStrategyTouchedRef.current = true;
                setSectionChapterStrategy(strategy);
                if (
                  targetMode === "new_set" &&
                  importMode === "bank" &&
                  strategy !== "none" &&
                  !newSetOrgModeTouchedRef.current
                ) {
                  setNewSetOrgMode("workbook");
                }
              }}
              mountToCourse={mountToCourse}
              onMountToCourseChange={setMountToCourse}
              isAdmin={isAdmin}
              disabled={applying}
            />
            </div>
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
            <span>
              {targetMode !== "course_default" &&
              importMode === "bank" &&
              sectionChapterStrategy === "ai_reorganize"
                ? t("importCenter.applyingBannerAiChapters")
                : t("importCenter.applyingBanner")}
            </span>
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
              disabled={
                (selectedItems.length === 0 && inlineTexts.length === 0) ||
                submitting ||
                Boolean(uploadingName)
              }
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
