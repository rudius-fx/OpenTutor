"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  BookOpen,
  CalendarCheck2,
  Check,
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Clock,
  Download,
  FileText,
  FolderInput,
  GitFork,
  GitMerge,
  GitPullRequest,
  Globe,
  History,
  Layers,
  Library,
  ListTree,
  Loader2,
  Lock,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Settings2,
  Sparkles,
  Trash2,
  Unlock,
  Upload,
  Users,
  X,
} from "lucide-react";
import { toast } from "sonner";
import {
  abandonProblemSetExam,
  batchCompleteProblemSetSolutions,
  auditProblemSetSolutions,
  applyProblemSetSolutionFixes,
  batchDeleteProblemSetProblems,
  batchManageProblemSetSections,
  batchUpdateProblemSetProblems,
  buildProblemSetPracticeSet,
  createProblemSetSection,
  deleteProblemSet,
  exportProblemSetPaperMarkdown,
  forkProblemSet,
  getActiveProblemSetExam,
  getHealthStatus,
  getProblemSetDetail,
  getProblemSetExamReport,
  getProblemSetPaperDetail,
  gradeGuestProblemSetPaperExam,
  listProblemSetExamHistory,
  listProblemSetProblems,
  listProblemSetWrongAnswers,
  markWrongAnswerMastered,
  mountProblemSetToCourse,
  overrideProblemSetExamScores,
  reconcileProblemSetChapters,
  reorderProblemSetSections,
  setProblemSetPaperShieldPreference,
  startProblemSetPaperExam,
  submitProblemSetExam,
  updateProblemSet,
  updateProblemSetPreference,
  updateProblemSetSection,
  type ExamHistoryItem,
  type ExamReport,
  type ExamRoundActive,
  type HealthStatus,
  type ProblemSetDetail,
  type ProblemSetPaperDetail,
  type ProblemSetSection,
  type ProblemSetUpdatePayload,
  type ProblemSetWrongAnswerItem,
  type QuestionBankItem,
} from "@/lib/api";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useCourseStore } from "@/store/course";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  getGuestPracticeStatsMap,
  getGuestShieldQueryParams,
  listGuestExamHistory,
  getGuestExamReport,
  saveGuestActiveExam,
  setGuestPaperShieldOverride,
} from "@/lib/guest-local-store";
import { DashboardSidebar } from "@/app/_components/dashboard-sidebar";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { TodayQueueSection } from "@/components/sections/today-queue-section";
import {
  OPEN_IMPORT_JOB_EVENT,
  type OpenImportJobEventDetail,
} from "@/components/shell/task-center-drawer";
import { downloadMarkdownFile } from "@/components/exam-workbench/types";
import { ProblemBankCore } from "@/components/problem-bank/problem-bank-core";
import type {
  ProblemBankAdapter,
  ProblemBankFilterState,
} from "@/components/problem-bank/types";

const UnifiedImportDialog = dynamic(
  () =>
    import("@/components/import-center/unified-import-dialog").then(
      (m) => m.UnifiedImportDialog,
    ),
  { ssr: false },
);
const PaperComposerWorkbench = dynamic(
  () =>
    import("@/components/exam-workbench/paper-composer-workbench").then(
      (m) => m.PaperComposerWorkbench,
    ),
  { ssr: false },
);
const BankPracticeRunner = dynamic(
  () =>
    import("@/app/course/[id]/bank/_components/bank-practice-runner").then(
      (m) => m.BankPracticeRunner,
    ),
  { ssr: false },
);
const ExamSession = dynamic(
  () =>
    import("@/app/course/[id]/exam/_components/exam-session").then(
      (m) => m.ExamSession,
    ),
  { ssr: false },
);
const ExamReportView = dynamic(
  () =>
    import("@/app/course/[id]/exam/_components/exam-report").then(
      (m) => m.ExamReportView,
    ),
  { ssr: false },
);
const SetFormModal = dynamic(
  () => import("../_components/set-form-modal").then((m) => m.SetFormModal),
  { ssr: false },
);
const SectionDeleteDialog = dynamic(
  () =>
    import("@/components/problem-bank/section-delete-dialog").then(
      (m) => m.SectionDeleteDialog,
    ),
  { ssr: false },
);
const UpstreamSyncDialog = dynamic(
  () =>
    import("@/components/problem-bank/upstream-sync-dialog").then(
      (m) => m.UpstreamSyncDialog,
    ),
  { ssr: false },
);

type DetailTab = "problems" | "papers" | "wrong" | "history";

const VALID_DETAIL_TABS: readonly DetailTab[] = [
  "problems",
  "papers",
  "wrong",
  "history",
];

function SetDetailSearchParamsSync({
  onSync,
}: {
  onSync: (params: {
    tab: DetailTab | null;
    paperId: string | null;
    importJobId: string | null;
    focusProblemId: string | null;
    fromCourseId: string | null;
  }) => void;
}) {
  const searchParams = useSearchParams();
  const tabParam = searchParams.get("tab");
  const paperParam = searchParams.get("paper");
  const jobParam = searchParams.get("importJob");
  const focusParam = searchParams.get("focus");
  const fromCourseParam = searchParams.get("fromCourse");

  useEffect(() => {
    const mapped =
      tabParam === "practice" || tabParam === "chapters" ? "problems" : tabParam;
    const validTab =
      mapped && (VALID_DETAIL_TABS as readonly string[]).includes(mapped)
        ? (mapped as DetailTab)
        : null;
    if (validTab || paperParam || jobParam || focusParam || fromCourseParam) {
      onSync({
        tab: validTab,
        paperId: paperParam || null,
        importJobId: jobParam || null,
        focusProblemId: focusParam || null,
        fromCourseId: fromCourseParam || null,
      });
    }
  }, [tabParam, paperParam, jobParam, focusParam, fromCourseParam, onSync]);

  return null;
}

export default function ProblemSetDetailPage() {
  const params = useParams<{ id: string }>();
  const setId = typeof params?.id === "string" ? params.id : "";
  const router = useRouter();
  const pathname = usePathname();
  const t = useT();
  const tf = useTF();
  const { isAdmin, isGuest, roleReady, exitGuestMode } = useAuthRole();
  const courses = useCourseStore((s) => s.courses);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [detail, setDetail] = useState<ProblemSetDetail | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState<DetailTab>("problems");
  const tabInitializedRef = useRef(false);
  const [highlightedPaperId, setHighlightedPaperId] = useState<string | null>(null);
  const [showTodayAnchor, setShowTodayAnchor] = useState(false);
  const [coreReloadSignal, setCoreReloadSignal] = useState(0);
  const [openCreateSignal, setOpenCreateSignal] = useState(0);
  const [focusedProblemId, setFocusedProblemId] = useState<string | null>(null);
  const [fromCourseId, setFromCourseId] = useState<string | null>(null);
  const [upstreamSyncOpen, setUpstreamSyncOpen] = useState(false);
  const [collapsedChapters, setCollapsedChapters] = useState<Set<string>>(new Set());
  const [renamingSectionId, setRenamingSectionId] = useState<string | null>(null);
  const [renamingTitle, setRenamingTitle] = useState("");
  const [mobileChapterDrawerOpen, setMobileChapterDrawerOpen] = useState(false);
  const [selectedChapterRail, setSelectedChapterRail] = useState<string>("all");
  const [deletingSection, setDeletingSection] = useState<ProblemSetSection | null>(null);
  const [reconcileOpen, setReconcileOpen] = useState(false);
  const [reconcilingChapters, setReconcilingChapters] = useState(false);
  const [reconcileAllowCreate, setReconcileAllowCreate] = useState(true);
  const [reconcileMode, setReconcileMode] = useState<"unassigned_only" | "all">("unassigned_only");
  const [chapterBatchMode, setChapterBatchMode] = useState(false);
  const [selectedChapterIds, setSelectedChapterIds] = useState<Set<string>>(new Set());
  const [chapterBatchDialog, setChapterBatchDialog] = useState<"reparent" | "merge" | "delete" | null>(null);
  const [batchTargetParentId, setBatchTargetParentId] = useState<string>("");
  const [batchMergeTargetId, setBatchMergeTargetId] = useState<string>("");
  const [batchChapterActing, setBatchChapterActing] = useState(false);

  // 批量导入、Fork 与挂载到课程
  const [importOpen, setImportOpen] = useState(false);
  const [importJobId, setImportJobId] = useState<string | null>(null);
  const [forking, setForking] = useState(false);
  const [mountModalOpen, setMountModalOpen] = useState(false);
  const [mountCourseId, setMountCourseId] = useState("");
  const [mountingToCourse, setMountingToCourse] = useState(false);

  // 刷题筛选与进行中练习
  const [practiceStatus, setPracticeStatus] = useState<"all" | "unanswered" | "wrong" | "answered">("all");
  const [practiceQType, setPracticeQType] = useState<string>("all");
  const [practiceLimit, setPracticeLimit] = useState<number>(20);
  const [practiceShuffle, setPracticeShuffle] = useState<boolean>(true);
  const [practiceItems, setPracticeItems] = useState<QuestionBankItem[] | null>(null);
  const [startingPractice, setStartingPractice] = useState(false);

  // 全部题目列表
  const [problems, setProblems] = useState<(QuestionBankItem & { section_id?: string | null; section_title?: string | null })[]>([]);
  const [problemsTotal, setProblemsTotal] = useState(0);
  const [problemSearch, setProblemSearch] = useState("");
  const [problemSectionFilter, setProblemSectionFilter] = useState<string>("");

  // 错题列表
  const [wrongAnswers, setWrongAnswers] = useState<ProblemSetWrongAnswerItem[]>([]);
  const [guestWrongVersion, setGuestWrongVersion] = useState(0);

  // 模考状态
  const [activeExam, setActiveExam] = useState<ExamRoundActive | null>(null);
  const [activeExamSectionId, setActiveExamSectionId] = useState<string | null>(null);
  const [examReport, setExamReport] = useState<ExamReport | null>(null);
  const [examHistory, setExamHistory] = useState<ExamHistoryItem[]>([]);
  const [startingExamSecId, setStartingExamSecId] = useState<string | null>(null);

  // 弹窗与管理状态
  const [editSetOpen, setEditSetOpen] = useState(false);
  const [newSectionTitle, setNewSectionTitle] = useState("");
  const [newPaperDuration, setNewPaperDuration] = useState("90");
  const [newPaperYear, setNewPaperYear] = useState("");
  const [togglingToday, setTogglingToday] = useState(false);
  const [deletingSet, setDeletingSet] = useState(false);
  const [creatingSection, setCreatingSection] = useState(false);
  const [moderatingSet, setModeratingSet] = useState(false);
  const [markingWrongId, setMarkingWrongId] = useState<string | null>(null);
  const [retryingWrong, setRetryingWrong] = useState(false);

  // v0.46.0 真题集双栏可视化组卷、整卷导入与套卷导出
  const [composerOpen, setComposerOpen] = useState(false);
  const [editingSetPaper, setEditingSetPaper] = useState<ProblemSetPaperDetail | null>(null);
  const [paperImportOpen, setPaperImportOpen] = useState(false);
  const [busyPaperSecId, setBusyPaperSecId] = useState<string | null>(null);

  const guestScopeKey = `set:${setId}`;

  const handleSearchParamsSync = useCallback(
    ({
      tab,
      paperId,
      importJobId: detectedJobId,
      focusProblemId,
      fromCourseId: detectedFromCourse,
    }: {
      tab: DetailTab | null;
      paperId: string | null;
      importJobId: string | null;
      focusProblemId: string | null;
      fromCourseId: string | null;
    }) => {
      if (detectedFromCourse) {
        setFromCourseId(detectedFromCourse);
      }
      if (tab) {
        setActiveTab(tab);
        tabInitializedRef.current = true;
      }
      if (paperId) {
        setHighlightedPaperId(paperId);
        if (!tab) {
          setActiveTab("papers");
          tabInitializedRef.current = true;
        }
      }
      if (focusProblemId) {
        setFocusedProblemId(focusProblemId);
        if (!tab) {
          setActiveTab("problems");
          tabInitializedRef.current = true;
        }
      }
      if (detectedJobId && !isGuest) {
        setImportJobId(detectedJobId);
        setImportOpen(true);
      }
    },
    [isGuest],
  );

  const clearImportJobQueryParam = useCallback(() => {
    if (typeof window === "undefined") return;
    const sp = new URLSearchParams(window.location.search);
    if (!sp.has("importJob")) return;
    sp.delete("importJob");
    const qs = sp.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [pathname, router]);

  useEffect(() => {
    if (isGuest || !setId) return;
    const onOpenImportJob = (e: Event) => {
      const evDetail = (e as CustomEvent<OpenImportJobEventDetail>).detail;
      if (evDetail?.jobId && evDetail.problemSetId === setId) {
        setImportJobId(evDetail.jobId);
        setImportOpen(true);
      }
    };
    window.addEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
    return () => window.removeEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
  }, [isGuest, setId]);

  useEffect(() => {
    if (!highlightedPaperId || activeTab !== "papers") return;
    const el = document.getElementById(`paper-card-${highlightedPaperId}`);
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [highlightedPaperId, activeTab, detail]);

  useEffect(() => {
    void getHealthStatus().then(setHealth).catch(() => {});
    if (typeof window !== "undefined" && window.location.hash === "#today") {
      setShowTodayAnchor(true);
    }
  }, []);

  useEffect(() => {
    if (roleReady && !isGuest && courses.length === 0) {
      void fetchCourses().catch(() => {});
    }
  }, [courses.length, fetchCourses, isGuest, roleReady]);

  const loadDetail = useCallback(async () => {
    if (!setId || !roleReady) return;
    setLoading(true);
    setNotFound(false);
    try {
      const data = await getProblemSetDetail(setId);
      setDetail(data);
      if (!tabInitializedRef.current) {
        if (data.organization_mode === "past_papers" && data.problem_count > 0) {
          setActiveTab("papers");
        } else {
          setActiveTab("problems");
        }
        tabInitializedRef.current = true;
      }
    } catch {
      setNotFound(true);
      setDetail(null);
    } finally {
      setLoading(false);
    }
  }, [roleReady, setId]);

  const loadProblems = useCallback(async () => {
    if (!setId || !roleReady || notFound) return;
    try {
      const res = await listProblemSetProblems(setId, {
        section_id: problemSectionFilter || undefined,
        q: problemSearch.trim() || undefined,
        limit: 200,
      });
      setProblems(res.items);
      setProblemsTotal(res.total);
    } catch {
      // ignore
    }
  }, [notFound, problemSearch, problemSectionFilter, roleReady, setId]);

  const loadWrongAnswers = useCallback(async () => {
    if (!setId || !roleReady || isGuest || notFound) return;
    try {
      const list = await listProblemSetWrongAnswers(setId, { mastered: false, limit: 100 });
      setWrongAnswers(list);
    } catch {
      // ignore
    }
  }, [isGuest, notFound, roleReady, setId]);

  const loadActiveExam = useCallback(async () => {
    if (!setId || !roleReady || isGuest || notFound) return;
    try {
      const active = await getActiveProblemSetExam(setId);
      setActiveExam(active);
      setActiveExamSectionId(active?.section_id ?? active?.paper_id ?? null);
    } catch {
      // ignore
    }
  }, [isGuest, notFound, roleReady, setId]);

  const loadExamHistory = useCallback(async () => {
    if (!setId || !roleReady || notFound) return;
    if (isGuest) {
      setExamHistory(listGuestExamHistory(guestScopeKey));
      return;
    }
    try {
      const hist = await listProblemSetExamHistory(setId, 20);
      setExamHistory(hist);
    } catch {
      // ignore
    }
  }, [guestScopeKey, isGuest, notFound, roleReady, setId]);

  const loadExamMeta = useCallback(async () => {
    await Promise.all([loadActiveExam(), loadExamHistory()]);
  }, [loadActiveExam, loadExamHistory]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  const chapters = useMemo(
    () => (detail?.sections ?? []).filter((s) => s.section_type !== "paper"),
    [detail?.sections],
  );
  const papers = useMemo(
    () => (detail?.sections ?? []).filter((s) => s.section_type === "paper"),
    [detail?.sections],
  );

  // 登录态仅在存在套卷时探测进行中的模考；错题本/历史记录/访客错题全量列表均按 Tab 懒加载，消除首屏冗余 loadProblems(200)。
  useEffect(() => {
    if (!detail) return;
    if (!isGuest && papers.length > 0) {
      void loadActiveExam();
    }
  }, [detail, isGuest, papers.length, loadActiveExam]);

  useEffect(() => {
    if (!detail) return;
    if (activeTab === "wrong") {
      if (isGuest) {
        void loadProblems();
      } else {
        void loadWrongAnswers();
      }
    } else if (activeTab === "history") {
      void loadExamHistory();
    }
  }, [detail, activeTab, isGuest, loadProblems, loadWrongAnswers, loadExamHistory]);

  // 切换 Tab 时自动退出章节批量管理态并清空已选
  useEffect(() => {
    if (activeTab !== "problems" && chapterBatchMode) {
      setChapterBatchMode(false);
      setSelectedChapterIds(new Set());
    }
  }, [activeTab, chapterBatchMode]);

  // 批量调层级时禁止选择已选章节及其后代，防止自环
  const forbiddenBatchParentIds = useMemo(() => {
    const out = new Set<string>(selectedChapterIds);
    const kidsByParent = new Map<string, string[]>();
    for (const ch of chapters) {
      if (ch.parent_id) {
        const arr = kidsByParent.get(ch.parent_id) ?? [];
        arr.push(ch.id);
        kidsByParent.set(ch.parent_id, arr);
      }
    }
    const queue = Array.from(selectedChapterIds);
    while (queue.length > 0) {
      const cur = queue.shift()!;
      for (const kid of kidsByParent.get(cur) ?? []) {
        if (!out.has(kid)) {
          out.add(kid);
          queue.push(kid);
        }
      }
    }
    return out;
  }, [chapters, selectedChapterIds]);

  const toggleChapterBatchSelect = (secId: string) => {
    setSelectedChapterIds((prev) => {
      const next = new Set(prev);
      if (next.has(secId)) next.delete(secId);
      else next.add(secId);
      return next;
    });
  };

  const openChapterBatchDialog = (kind: "reparent" | "merge" | "delete") => {
    if (selectedChapterIds.size === 0) return;
    if (kind === "merge" && selectedChapterIds.size < 2) return;
    // 移动端抽屉与 Radix Dialog 同为 z-50，先关闭抽屉再打开弹窗避免焦点冲突
    setMobileChapterDrawerOpen(false);
    if (kind === "reparent") {
      setBatchTargetParentId("");
    } else if (kind === "merge") {
      const firstSelected = chapters.find((c) => selectedChapterIds.has(c.id))?.id ?? "";
      setBatchMergeTargetId(firstSelected);
    }
    setChapterBatchDialog(kind);
  };

  const handleConfirmChapterBatch = async () => {
    if (!detail || !chapterBatchDialog || selectedChapterIds.size === 0 || batchChapterActing) {
      return;
    }
    const ids = Array.from(selectedChapterIds);
    setBatchChapterActing(true);
    try {
      const res = await batchManageProblemSetSections(detail.id, {
        action: chapterBatchDialog,
        section_ids: ids,
        ...(chapterBatchDialog === "reparent"
          ? { target_parent_id: batchTargetParentId || null }
          : {}),
        ...(chapterBatchDialog === "merge"
          ? { target_section_id: batchMergeTargetId }
          : {}),
      });
      if (chapterBatchDialog === "reparent") {
        toast.success(tf("workshop.chapterBatch.reparentSuccess", { count: res.affected_sections }));
        if (batchTargetParentId) {
          setCollapsedChapters((prev) => {
            const next = new Set(prev);
            next.delete(batchTargetParentId);
            return next;
          });
        }
      } else if (chapterBatchDialog === "merge") {
        toast.success(
          tf("workshop.chapterBatch.mergeSuccess", {
            count: res.affected_sections + 1,
            problems: res.reassigned_problems,
          }),
        );
        if (selectedChapterIds.has(selectedChapterRail) && batchMergeTargetId) {
          setSelectedChapterRail(batchMergeTargetId);
        }
      } else {
        toast.success(
          tf("workshop.chapterBatch.deleteSuccess", {
            count: res.affected_sections,
            problems: res.reassigned_problems,
          }),
        );
        if (selectedChapterIds.has(selectedChapterRail)) {
          setSelectedChapterRail("all");
        }
      }
      setChapterBatchDialog(null);
      setChapterBatchMode(false);
      setSelectedChapterIds(new Set());
      await loadDetail();
      setCoreReloadSignal((n) => n + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setBatchChapterActing(false);
    }
  };

  // 访客本地错题复盘：基于真实 GuestProblemStats 字段派生曾错题集合并与题集题目列表关联
  const guestWrongProblems = useMemo(() => {
    if (!isGuest) return [];
    void guestWrongVersion;
    const statsMap = getGuestPracticeStatsMap(guestScopeKey);
    const wrongIds = new Set<string>();
    for (const [pid, st] of Object.entries(statsMap)) {
      const graded = st.total_attempts - (st.manual_attempts ?? 0);
      if (graded - st.correct_attempts > 0) {
        wrongIds.add(pid);
      }
    }
    return problems.filter((p) => wrongIds.has(p.id));
  }, [guestScopeKey, guestWrongVersion, isGuest, problems]);

  const handleToggleToday = async () => {
    if (!detail || isGuest || togglingToday) return;
    setTogglingToday(true);
    try {
      const next = !detail.include_in_today_queue;
      await updateProblemSetPreference(detail.id, next);
      setDetail((prev) => (prev ? { ...prev, include_in_today_queue: next } : prev));
      toast.success(next ? t("workshop.todayEnabledToast") : t("workshop.todayDisabledToast"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.todayToggleFailed"));
    } finally {
      setTogglingToday(false);
    }
  };

  const handleForkSet = async () => {
    if (!detail || isGuest || forking) return;
    setForking(true);
    try {
      const res = await forkProblemSet(detail.id);
      toast.success(t("workshop.forkedToast"));
      router.push(`/sets/${res.problem_set_id}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setForking(false);
    }
  };

  const handleOpenMountModal = () => {
    if (!mountCourseId && courses.length > 0) {
      setMountCourseId(courses[0].id);
    }
    setMountModalOpen(true);
  };

  const handleMountToCourse = async () => {
    if (!detail || !mountCourseId || mountingToCourse) return;
    setMountingToCourse(true);
    try {
      await mountProblemSetToCourse(mountCourseId, detail.id);
      toast.success(t("workshop.mountedToCourseToast"));
      setMountModalOpen(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setMountingToCourse(false);
    }
  };

  const handleStartPractice = async (opts?: { sectionId?: string | null }) => {
    if (!detail || startingPractice) return;
    setStartingPractice(true);
    try {
      const res = await buildProblemSetPracticeSet(detail.id, {
        section_id: opts?.sectionId ?? undefined,
        question_types: practiceQType === "all" ? undefined : [practiceQType],
        status: isGuest ? "all" : practiceStatus,
        limit: practiceLimit,
        shuffle: practiceShuffle,
      });
      if (res.items.length === 0) {
        toast.info(t("workshop.practiceEmpty"));
        return;
      }
      setPracticeItems(res.items);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.practiceStartFailed"));
    } finally {
      setStartingPractice(false);
    }
  };

  const handleStartPaperExam = async (sec: ProblemSetSection) => {
    if (!detail || startingExamSecId) return;
    setStartingExamSecId(sec.id);
    try {
      const started = await startProblemSetPaperExam(detail.id, sec.id, { force_restart: false });
      setActiveExam(started);
      setActiveExamSectionId(sec.id);
      if (isGuest) {
        saveGuestActiveExam(guestScopeKey, started);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("exam.startFailed"));
    } finally {
      setStartingExamSecId(null);
    }
  };

  const handleUpdateSet = async (payload: ProblemSetUpdatePayload) => {
    if (!detail || moderatingSet) return;
    setModeratingSet(true);
    try {
      const updated = await updateProblemSet(detail.id, payload);
      setDetail(updated);
      toast.success(t("workshop.savedToast"));
    } finally {
      setModeratingSet(false);
    }
  };

  const handleDeleteSet = async () => {
    if (!detail || deletingSet) return;
    if (typeof window !== "undefined" && !window.confirm(t("workshop.confirmDeleteSet"))) {
      return;
    }
    setDeletingSet(true);
    try {
      await deleteProblemSet(detail.id);
      toast.success(t("workshop.deletedToast"));
      router.push("/sets");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setDeletingSet(false);
    }
  };

  const handleCreateSection = async (sectionType: "chapter" | "paper") => {
    if (!detail || !newSectionTitle.trim() || creatingSection) return;
    setCreatingSection(true);
    try {
      await createProblemSetSection(detail.id, {
        title: newSectionTitle.trim(),
        section_type: sectionType,
        ...(sectionType === "paper"
          ? {
              paper_config: {
                duration_minutes: Number(newPaperDuration) || 90,
                year: newPaperYear.trim() ? Number(newPaperYear) : null,
                sections: [],
              },
            }
          : {}),
      });
      setNewSectionTitle("");
      setNewPaperYear("");
      toast.success(t("workshop.savedToast"));
      await loadDetail();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setCreatingSection(false);
    }
  };

  const handleReconcileChapters = async () => {
    if (!detail || reconcilingChapters) return;
    setReconcilingChapters(true);
    try {
      const res = await reconcileProblemSetChapters(detail.id, {
        allow_create_sections: reconcileAllowCreate,
        mode: reconcileMode,
        use_llm: true,
      });
      if (res.sections_created > 0 || res.problems_assigned > 0) {
        toast.success(
          tf("workshop.reconcileSuccessToast", {
            created: res.sections_created,
            assigned: res.problems_assigned,
          }),
        );
      } else {
        toast.info(
          tf("workshop.reconcileNoChangeToast", {
            unassigned: res.problems_still_unassigned,
          }),
        );
      }
      setReconcileOpen(false);
      await loadDetail();
      setCoreReloadSignal((n) => n + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.reconcileFailed"));
    } finally {
      setReconcilingChapters(false);
    }
  };

  const handleMarkWrongMastered = async (waId: string) => {
    if (markingWrongId) return;
    setMarkingWrongId(waId);
    try {
      await markWrongAnswerMastered(waId, true);
      toast.success(t("workshop.wrongMasteredToast"));
      await loadWrongAnswers();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setMarkingWrongId(null);
    }
  };

  const handleRetryAllWrong = async () => {
    if (!detail || retryingWrong) return;
    if (isGuest) {
      if (guestWrongProblems.length > 0) {
        setPracticeItems(guestWrongProblems);
      }
      return;
    }
    const wrongPids = Array.from(new Set(wrongAnswers.map((w) => w.problem_id)));
    if (wrongPids.length === 0) {
      toast.info(t("workshop.practiceEmpty"));
      return;
    }
    setRetryingWrong(true);
    try {
      const res = await buildProblemSetPracticeSet(detail.id, {
        problem_ids: wrongPids,
        limit: Math.min(1000, wrongPids.length),
        include_exam_protected: true,
        shuffle: false,
      });
      if (res.items.length > 0) {
        setPracticeItems(res.items);
      } else {
        toast.info(t("workshop.practiceEmpty"));
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setRetryingWrong(false);
    }
  };

  const handleOpenHistoryReport = async (item: ExamHistoryItem) => {
    try {
      if (isGuest) {
        const localRep = getGuestExamReport(guestScopeKey, item.id);
        if (localRep) setExamReport(localRep);
        return;
      }
      const rep = await getProblemSetExamReport(item.id);
      setExamReport(rep);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const paperIdsInSet = useMemo(() => papers.map((p) => p.id), [papers]);

  const setBankAdapter = useMemo<ProblemBankAdapter>(
    () => ({
      mode: "problem_set",
      scopeKey: guestScopeKey,
      problemSetId: detail?.id ?? setId,
      problemSetVisibility: detail?.visibility,
      isGuest,
      canEdit: Boolean(detail?.can_edit),
      aiActionsEnabled: !isGuest && (health ? health.llm_available : true),
      setChapters: chapters,
      knowledgePoints: detail?.knowledge_points ?? [],
      statusSummary: detail
        ? {
            totalInBank: detail.problem_count,
          }
        : null,
      loadProblems: async (filters, pagination) => {
        const guestShield = isGuest
          ? getGuestShieldQueryParams(guestScopeKey, paperIdsInSet)
          : { unlockedPaperIds: [], lockedPaperIds: [] };
        const res = await listProblemSetProblems(setId, {
          section_id: filters.sectionId || undefined,
          unassigned_section_only: filters.unassignedSectionOnly || undefined,
          question_type: filters.questionType === "all" ? undefined : filters.questionType,
          difficulty_layer: filters.difficulty === "all" ? undefined : Number(filters.difficulty),
          source_priority: filters.sourcePriority === "all" ? undefined : filters.sourcePriority,
          source_label: filters.sourceLabel.trim() || undefined,
          attempt_status: isGuest
            ? undefined
            : filters.attemptStatus === "all"
              ? undefined
              : filters.attemptStatus,
          missing_solution_only: filters.missingSolutionOnly || undefined,
          include_exam_protected: filters.includeExamProtected || undefined,
          unlocked_paper_ids: guestShield.unlockedPaperIds,
          locked_paper_ids: guestShield.lockedPaperIds,
          sort_by: filters.sortBy,
          q: filters.q.trim() || undefined,
          limit: pagination.limit,
          offset: pagination.offset,
          signal: pagination.signal,
        });
        return {
          total: res.total,
          items: res.items,
          examProtectedHiddenCount: res.exam_protected_hidden_count ?? 0,
          shieldedPapers: res.shielded_papers ?? [],
        };
      },
      buildPracticeSet: async (opts) => {
        const guestShield = isGuest
          ? getGuestShieldQueryParams(guestScopeKey, paperIdsInSet)
          : { unlockedPaperIds: [], lockedPaperIds: [] };
        return buildProblemSetPracticeSet(setId, {
          section_id: opts.filters.sectionId || undefined,
          question_types:
            opts.filters.questionType === "all" ? undefined : [opts.filters.questionType],
          difficulty_layers:
            opts.filters.difficulty === "all" ? undefined : [Number(opts.filters.difficulty)],
          source_priorities:
            opts.filters.sourcePriority === "all" ? undefined : [opts.filters.sourcePriority],
          source_labels: opts.filters.sourceLabel.trim()
            ? [opts.filters.sourceLabel.trim()]
            : undefined,
          attempt_status: isGuest
            ? "all"
            : (opts.attemptStatusOverride ?? opts.filters.attemptStatus),
          problem_ids: opts.problemIds,
          q: opts.filters.q.trim() || undefined,
          order: opts.order,
          limit: opts.limit,
          include_exam_protected: opts.includeExamProtected,
          unlocked_paper_ids: guestShield.unlockedPaperIds,
          locked_paper_ids: guestShield.lockedPaperIds,
        });
      },
      batchUpdate: async (pids, patch) => {
        const res = await batchUpdateProblemSetProblems(setId, {
          problem_ids: pids,
          section_id: patch.sectionId ?? undefined,
          clear_section: patch.clearSection,
          difficulty_layer: patch.difficultyLayer,
          source_priority: patch.sourcePriority,
          source_label: patch.sourceLabel,
          clear_source_label: patch.clearSourceLabel,
        });
        return { updated: res.updated, skipped: res.skipped };
      },
      batchDelete: async (pids) => {
        const res = await batchDeleteProblemSetProblems(setId, pids);
        return { deleted: res.updated };
      },
      batchCompleteSolutions: async (pids) => {
        const res = await batchCompleteProblemSetSolutions(setId, { problem_ids: pids });
        return { updated: res.updated_problems };
      },
      auditSolutions: (pids) => auditProblemSetSolutions(setId, pids),
      applySolutionFixes: (fixes) => applyProblemSetSolutionFixes(setId, fixes),
      batchReconcileChapters: detail?.can_edit
        ? async (pids) => {
            const res = await reconcileProblemSetChapters(setId, {
              problem_ids: pids,
              allow_create_sections: true,
              use_llm: true,
            });
            if (res.sections_created > 0 || res.problems_assigned > 0) {
              toast.success(
                tf("workshop.reconcileSuccessToast", {
                  created: res.sections_created,
                  assigned: res.problems_assigned,
                }),
              );
            } else {
              toast.info(
                tf("workshop.reconcileNoChangeToast", {
                  unassigned: res.problems_still_unassigned,
                }),
              );
            }
            await loadDetail();
          }
        : undefined,
      onTogglePaperShield: async (paper, override) => {
        if (isGuest) {
          setGuestPaperShieldOverride(paper.paper_id, override);
        } else {
          await setProblemSetPaperShieldPreference(setId, paper.paper_id, override);
        }
        await loadDetail();
      },
      onMutated: () => {
        void loadDetail();
        void loadWrongAnswers();
      },
      onStartPracticeSession: (res) => {
        setPracticeItems(res.items);
      },
      onOpenImport: detail?.can_edit
        ? () => {
            setImportJobId(null);
            setImportOpen(true);
          }
        : undefined,
      onOpenCreateSection: detail?.can_edit
        ? (secType) => {
            if (secType === "paper") setActiveTab("papers");
            else setSelectedChapterRail("all");
          }
        : undefined,
    }),
    [
      chapters,
      detail?.can_edit,
      detail?.id,
      detail?.knowledge_points,
      detail?.problem_count,
      detail?.visibility,
      guestScopeKey,
      health,
      isGuest,
      loadDetail,
      loadWrongAnswers,
      paperIdsInSet,
      setId,
      tf,
    ],
  );

  const railFilterPatch = useMemo<Partial<ProblemBankFilterState>>(() => {
    if (selectedChapterRail === "unassigned") {
      return { sectionId: "", unassignedSectionOnly: true };
    }
    if (selectedChapterRail !== "all") {
      return { sectionId: selectedChapterRail, unassignedSectionOnly: false };
    }
    return { sectionId: "", unassignedSectionOnly: false };
  }, [selectedChapterRail]);

  const showChapterRail = activeTab === "problems" && (chapters.length > 0 || Boolean(detail?.can_edit));

  const tabs: { id: DetailTab; label: string; show: boolean }[] = [
    {
      id: "problems",
      label: `${t("problemBank.tabProblemsAndChapters")} (${detail?.problem_count ?? problemsTotal})`,
      show: true,
    },
    {
      id: "papers",
      label: `${t("workshop.tabPapers")}${papers.length > 0 ? ` (${papers.length})` : ""}`,
      show: true,
    },
    { id: "wrong", label: t("workshop.tabWrong"), show: true },
    {
      id: "history",
      label: t("workshop.tabExamHistory"),
      show: papers.length > 0 || examHistory.length > 0,
    },
  ];

  if (detail && composerOpen && detail.can_edit) {
    return (
      <div className="min-h-screen bg-background">
        <PaperComposerWorkbench
          mode="problem_set"
          problemSet={detail}
          initialSetPaper={editingSetPaper}
          onClose={() => {
            setComposerOpen(false);
            setEditingSetPaper(null);
          }}
          onSaved={() => {
            setComposerOpen(false);
            setEditingSetPaper(null);
            void loadDetail();
            setCoreReloadSignal((n) => n + 1);
          }}
        />
      </div>
    );
  }

  // 独立全屏刷题/模考/成绩单视图
  if (detail && practiceItems) {
    return (
      <div className="min-h-screen bg-background px-4 py-6 sm:px-8">
        <div className="mx-auto max-w-4xl">
          <BankPracticeRunner
            problemSetId={detail.id}
            guestScopeKey={guestScopeKey}
            items={practiceItems}
            isGuest={isGuest}
            aiActionsEnabled={!isGuest}
            onExit={() => {
              setPracticeItems(null);
              setGuestWrongVersion((v) => v + 1);
              setCoreReloadSignal((n) => n + 1);
              if (activeTab === "wrong") {
                if (isGuest) {
                  void loadProblems();
                } else {
                  void loadWrongAnswers();
                }
              }
            }}
            onReconfigure={() => {
              setPracticeItems(null);
              setActiveTab("problems");
            }}
          />
        </div>
      </div>
    );
  }

  if (detail && examReport) {
    return (
      <div className="min-h-screen bg-background px-4 py-6 sm:px-8">
        <div className="mx-auto max-w-4xl">
          <ExamReportView
            report={examReport}
            isGuest={isGuest}
            guestScopeKey={guestScopeKey}
            overrideScoresFn={overrideProblemSetExamScores}
            onBack={() => {
              setExamReport(null);
              void loadExamMeta();
            }}
            onReportUpdated={(next) => setExamReport(next)}
          />
        </div>
      </div>
    );
  }

  if (detail && activeExam) {
    return (
      <div className="min-h-screen bg-background px-4 py-6 sm:px-8">
        <div className="mx-auto max-w-5xl">
          <ExamSession
            exam={activeExam}
            isGuest={isGuest}
            guestScopeKey={guestScopeKey}
            submitExamFn={submitProblemSetExam}
            abandonExamFn={abandonProblemSetExam}
            gradeGuestFn={(secId, payload) =>
              gradeGuestProblemSetPaperExam(detail.id, secId || activeExamSectionId || "", payload)
            }
            onSubmitted={(rep) => {
              setActiveExam(null);
              setExamReport(rep);
              void loadExamMeta();
              void loadWrongAnswers();
            }}
            onAbandoned={() => {
              setActiveExam(null);
              void loadExamMeta();
            }}
          />
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen max-w-full overflow-x-hidden bg-background">
      <div className="flex min-h-screen flex-col md:flex-row">
        <DashboardSidebar
          health={health}
          courses={courses}
          isGuest={isGuest}
          activeNav="sets"
          onExitGuest={exitGuestMode}
          t={t}
          onNavigate={(path) => router.push(path)}
        />

        <main className="flex-1 min-w-0 overflow-y-auto scrollbar-thin">
          <div
            className={`mx-auto flex flex-col gap-6 px-4 pt-6 pb-20 sm:px-6 md:px-10 md:py-8 ${
              showChapterRail ? "max-w-7xl" : "max-w-5xl"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                {fromCourseId && (
                  <button
                    type="button"
                    data-testid="set-back-to-course-btn"
                    onClick={() => router.push(`/course/${fromCourseId}/bank`)}
                    className="inline-flex items-center gap-1.5 rounded-full border border-brand/30 bg-brand/5 px-3 py-1 text-xs font-medium text-brand hover:bg-brand/10"
                  >
                    <ArrowLeft className="size-3.5" />
                    {t("workshop.backToCourse")}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => router.push("/sets")}
                  className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
                >
                  <ArrowLeft className="size-3.5" />
                  {t("workshop.backToPlaza")}
                </button>
              </div>
            </div>

            {loading ? (
              <div className="h-40 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
            ) : notFound || !detail ? (
              <div className="rounded-2xl border border-border/60 bg-card p-10 text-center space-y-3">
                <h1 className="text-lg font-semibold text-foreground">
                  {t("workshop.notFoundTitle")}
                </h1>
                <p className="text-sm text-muted-foreground">{t("workshop.notFoundDesc")}</p>
                <Button type="button" size="sm" onClick={() => router.push("/sets")}>
                  {t("workshop.backToPlaza")}
                </Button>
              </div>
            ) : (
              <>
                {/* 顶栏信息卡片（标题与操作栏分上下行，彻底避免多按钮挤压标题竖排） */}
                <section className="rounded-2xl border border-border/60 bg-card p-5 space-y-3.5 card-shadow">
                  <div className="flex flex-col gap-3">
                    <div className="space-y-2 min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-flex items-center gap-1 rounded-full bg-brand/10 px-2.5 py-0.5 text-[11px] font-medium text-brand">
                          {detail.organization_mode === "workbook" ? (
                            <BookOpen className="size-3" />
                          ) : detail.organization_mode === "past_papers" ? (
                            <FileText className="size-3" />
                          ) : (
                            <Layers className="size-3" />
                          )}
                          {t(`workshop.mode.${detail.organization_mode}`)}
                        </span>
                        <span className="inline-flex items-center gap-1 rounded-full bg-muted px-2.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                          {detail.visibility === "guest_public" ? (
                            <Globe className="size-3 text-emerald-600" />
                          ) : detail.visibility === "internal_public" ? (
                            <Users className="size-3 text-sky-600" />
                          ) : (
                            <Lock className="size-3" />
                          )}
                          {detail.visibility === "guest_public"
                            ? t("visibility.guestPublicShort")
                            : detail.visibility === "internal_public"
                              ? t("visibility.internalPublicShort")
                              : t("visibility.private")}
                        </span>
                        {detail.is_featured && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
                            <Sparkles className="size-3" />
                            {t("workshop.featuredBadge")}
                          </span>
                        )}
                      </div>
                      <h1 className="text-xl font-bold text-foreground">{detail.title}</h1>
                      {detail.description && (
                        <p className="text-sm text-muted-foreground leading-relaxed">
                          {detail.description}
                        </p>
                      )}
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                        <span>{tf("workshop.cardProblems", { count: detail.problem_count })}</span>
                        {detail.owner_name && <span>by {detail.owner_name}</span>}
                        {detail.forked_from_id && (
                          <button
                            type="button"
                            onClick={() => router.push(`/sets/${detail.forked_from_id}`)}
                            className="inline-flex items-center gap-1 text-brand hover:underline"
                          >
                            <GitFork className="size-3" />
                            {tf("workshop.upstream.forkedFromBadge", {
                              title: detail.forked_from_title || detail.forked_from_id.slice(0, 8),
                            })}
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-border/50">
                      {!isGuest && detail.can_edit && detail.forked_from_id && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          data-testid="set-detail-upstream-sync-btn"
                          onClick={() => setUpstreamSyncOpen(true)}
                          className="rounded-full gap-1 border-brand/40 text-brand hover:bg-brand/10"
                        >
                          <GitPullRequest className="size-3.5" />
                          {t("workshop.upstream.checkBtn")}
                        </Button>
                      )}
                      {!isGuest && (
                        <>
                          <button
                            type="button"
                            disabled={togglingToday}
                            onClick={() => void handleToggleToday()}
                            title={t("workshop.todayToggleHint")}
                            data-testid="toggle-today-queue-btn"
                            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition-colors ${
                              detail.include_in_today_queue
                                ? "border-brand bg-brand/10 text-brand"
                                : "border-border bg-background text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <CalendarCheck2 className="size-3.5" />
                            {t("workshop.todayToggleLabel")}
                          </button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={forking}
                            data-testid="set-detail-fork-btn"
                            onClick={() => void handleForkSet()}
                            className="rounded-full gap-1"
                          >
                            <GitFork className="size-3.5" />
                            {t("workshop.forkBtn")}
                          </Button>
                          {courses.length > 0 && (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              data-testid="set-detail-mount-btn"
                              onClick={handleOpenMountModal}
                              className="rounded-full gap-1"
                            >
                              <Library className="size-3.5" />
                              {t("workshop.mountToCourseBtn")}
                            </Button>
                          )}
                        </>
                      )}

                      {detail.can_edit && (
                        <>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            data-testid="set-detail-import-btn"
                            onClick={() => {
                              setImportJobId(null);
                              setImportOpen(true);
                            }}
                            className="rounded-full gap-1 border-brand/40 text-brand hover:bg-brand/10"
                          >
                            <Upload className="size-3.5" />
                            {t("workshop.batchImportBtn")}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            onClick={() => setEditSetOpen(true)}
                            className="rounded-full gap-1"
                          >
                            <Settings2 className="size-3.5" />
                            {t("common.edit")}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={deletingSet}
                            onClick={() => void handleDeleteSet()}
                            aria-label={t("common.delete")}
                            title={t("common.delete")}
                            className="rounded-full text-destructive hover:text-destructive"
                          >
                            <Trash2 className="size-3.5" />
                          </Button>
                        </>
                      )}

                      {isAdmin && detail.can_moderate && !detail.can_edit && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {detail.visibility !== "guest_public" && (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={moderatingSet}
                              onClick={() => void handleUpdateSet({ visibility: "guest_public" })}
                            >
                              {t("workshop.moderateGuestPublic")}
                            </Button>
                          )}
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={moderatingSet}
                            onClick={() => void handleUpdateSet({ is_featured: !detail.is_featured })}
                          >
                            {detail.is_featured
                              ? t("workshop.moderateUnfeature")
                              : t("workshop.moderateFeature")}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="destructive"
                            disabled={moderatingSet}
                            onClick={() => void handleUpdateSet({ visibility: "private" })}
                          >
                            {t("workshop.moderateUnpublish")}
                          </Button>
                        </div>
                      )}
                    </div>
                  </div>
                </section>

                {/* 今日队列闭环区：已登录且开启加入今日复习（或从首页今日队列 #today 跳转） */}
                {!isGuest && (detail.include_in_today_queue || showTodayAnchor) && (
                  <section id="today">
                    <TodayQueueSection problemSetId={detail.id} />
                  </section>
                )}

                {/* Tab 切换栏 */}
                <div className="flex flex-wrap items-center gap-1.5 border-b border-border/60 pb-2">
                  {tabs
                    .filter((tb) => tb.show)
                    .map((tb) => (
                      <button
                        key={tb.id}
                        type="button"
                        onClick={() => setActiveTab(tb.id)}
                        className={`rounded-xl px-3.5 py-2 text-xs font-medium transition-colors ${
                          activeTab === tb.id
                            ? "bg-brand text-brand-foreground"
                            : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                        }`}
                      >
                        {tb.label}
                      </button>
                    ))}
                </div>

                {/* Tab 1: 题目与章节（左多级章节树 + 唯一内核 ProblemBankCore） */}
                {activeTab === "problems" && (
                  <div className={showChapterRail ? "flex flex-col lg:flex-row gap-5 items-start" : ""}>
                    {showChapterRail && (() => {
                      const childrenByParent = new Map<string | null, ProblemSetSection[]>();
                      for (const sec of chapters) {
                        const key = sec.parent_id ?? null;
                        const list = childrenByParent.get(key) ?? [];
                        list.push(sec);
                        childrenByParent.set(key, list);
                      }
                      const moveSibling = async (sec: ProblemSetSection, delta: -1 | 1) => {
                        const siblings = [...(childrenByParent.get(sec.parent_id ?? null) ?? [])];
                        const curIdx = siblings.findIndex((s) => s.id === sec.id);
                        const nextIdx = curIdx + delta;
                        if (curIdx < 0 || nextIdx < 0 || nextIdx >= siblings.length) return;
                        [siblings[curIdx], siblings[nextIdx]] = [siblings[nextIdx], siblings[curIdx]];
                        try {
                          await reorderProblemSetSections(
                            detail.id,
                            siblings.map((s, idx) => ({
                              id: s.id,
                              parent_id: s.parent_id ?? null,
                              order_index: idx,
                            })),
                          );
                          await loadDetail();
                        } catch (err) {
                          toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
                        }
                      };
                      const commitRename = async (sec: ProblemSetSection) => {
                        const nextTitle = renamingTitle.trim();
                        setRenamingSectionId(null);
                        if (!nextTitle || nextTitle === sec.title) return;
                        try {
                          await updateProblemSetSection(detail.id, sec.id, { title: nextTitle });
                          await loadDetail();
                        } catch (err) {
                          toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
                        }
                      };
                      const renderTreeNodes = (parentId: string | null, depth: number) => {
                        const nodes = childrenByParent.get(parentId) ?? [];
                        return nodes.map((sec, idx) => {
                          const kids = childrenByParent.get(sec.id) ?? [];
                          const hasKids = kids.length > 0;
                          const isCollapsed = collapsedChapters.has(sec.id);
                          const isRenaming = !chapterBatchMode && renamingSectionId === sec.id;
                          const isChecked = selectedChapterIds.has(sec.id);
                          return (
                            <div key={sec.id}>
                              <div
                                style={{ paddingLeft: `${depth * 12 + 8}px` }}
                                onClick={
                                  chapterBatchMode
                                    ? () => toggleChapterBatchSelect(sec.id)
                                    : undefined
                                }
                                className={`group flex items-center justify-between gap-1 rounded-lg pr-2 py-1.5 transition-colors ${
                                  chapterBatchMode ? "cursor-pointer" : ""
                                } ${
                                  chapterBatchMode
                                    ? isChecked
                                      ? "bg-brand/10 text-brand font-medium"
                                      : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                                    : selectedChapterRail === sec.id
                                      ? "bg-brand/10 text-brand font-medium"
                                      : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                                }`}
                              >
                                {hasKids ? (
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setCollapsedChapters((prev) => {
                                        const next = new Set(prev);
                                        if (next.has(sec.id)) next.delete(sec.id);
                                        else next.add(sec.id);
                                        return next;
                                      });
                                    }}
                                    className="p-0.5 text-muted-foreground hover:text-foreground shrink-0"
                                  >
                                    {isCollapsed ? (
                                      <ChevronRight className="size-3" />
                                    ) : (
                                      <ChevronDown className="size-3" />
                                    )}
                                  </button>
                                ) : (
                                  <span className="w-3 shrink-0" />
                                )}
                                {chapterBatchMode && (
                                  <input
                                    type="checkbox"
                                    checked={isChecked}
                                    onChange={() => toggleChapterBatchSelect(sec.id)}
                                    onClick={(e) => e.stopPropagation()}
                                    aria-label={sec.title}
                                    className="size-3.5 shrink-0 accent-brand cursor-pointer"
                                  />
                                )}
                                {isRenaming ? (
                                  <div className="flex flex-1 items-center gap-1 min-w-0">
                                    <input
                                      type="text"
                                      value={renamingTitle}
                                      onChange={(e) => setRenamingTitle(e.target.value)}
                                      onKeyDown={(e) => {
                                        if (e.key === "Enter") void commitRename(sec);
                                        if (e.key === "Escape") setRenamingSectionId(null);
                                      }}
                                      autoFocus
                                      className="flex-1 min-w-0 rounded border border-brand bg-background px-1.5 py-0.5 text-xs text-foreground"
                                    />
                                    <button
                                      type="button"
                                      onClick={() => void commitRename(sec)}
                                      className="p-0.5 text-brand"
                                    >
                                      <Check className="size-3" />
                                    </button>
                                  </div>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      if (chapterBatchMode) {
                                        e.stopPropagation();
                                        toggleChapterBatchSelect(sec.id);
                                        return;
                                      }
                                      setSelectedChapterRail(sec.id);
                                      setMobileChapterDrawerOpen(false);
                                    }}
                                    className="flex-1 truncate text-left"
                                  >
                                    {sec.title}
                                  </button>
                                )}
                                <span className="tabular-nums text-[11px] shrink-0">
                                  {sec.problem_count}
                                </span>
                                {detail.can_edit && !isRenaming && !chapterBatchMode && (
                                  <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
                                    {idx > 0 && (
                                      <button
                                        type="button"
                                        onClick={() => void moveSibling(sec, -1)}
                                        className="p-0.5 text-muted-foreground hover:text-foreground"
                                        title={t("workshop.moveUp")}
                                      >
                                        <ArrowUp className="size-3" />
                                      </button>
                                    )}
                                    {idx < nodes.length - 1 && (
                                      <button
                                        type="button"
                                        onClick={() => void moveSibling(sec, 1)}
                                        className="p-0.5 text-muted-foreground hover:text-foreground"
                                        title={t("workshop.moveDown")}
                                      >
                                        <ArrowDown className="size-3" />
                                      </button>
                                    )}
                                    <button
                                      type="button"
                                      onClick={() => {
                                        setRenamingSectionId(sec.id);
                                        setRenamingTitle(sec.title);
                                      }}
                                      className="p-0.5 text-muted-foreground hover:text-foreground"
                                      title={t("common.edit")}
                                    >
                                      <Pencil className="size-3" />
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => setDeletingSection(sec)}
                                      className="p-0.5 text-muted-foreground hover:text-destructive"
                                      aria-label={t("common.delete")}
                                    >
                                      <Trash2 className="size-3" />
                                    </button>
                                  </div>
                                )}
                              </div>
                              {hasKids && !isCollapsed && renderTreeNodes(sec.id, depth + 1)}
                            </div>
                          );
                        });
                      };

                      const railContent = (
                        <div className="space-y-2.5">
                          <div className="space-y-1.5 px-1">
                            <div className="text-xs font-semibold text-foreground">
                              {t("workshop.tabChapters")}
                            </div>
                            {detail.can_edit && (detail.problem_count > 0 || chapters.length > 0) && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                {detail.problem_count > 0 && !chapterBatchMode && (
                                  <button
                                    type="button"
                                    data-testid="set-reconcile-chapters-btn"
                                    onClick={() => {
                                      setMobileChapterDrawerOpen(false);
                                      setReconcileOpen(true);
                                    }}
                                    className="inline-flex items-center gap-1 rounded-full border border-brand/30 bg-brand/5 px-2 py-0.5 text-[11px] font-medium text-brand hover:bg-brand/10 transition-colors"
                                  >
                                    <Sparkles className="size-3" />
                                    {t("workshop.reconcileChaptersBtn")}
                                  </button>
                                )}
                                {chapters.length > 0 && (
                                  <button
                                    type="button"
                                    data-testid="set-chapter-batch-toggle-btn"
                                    onClick={() => {
                                      if (chapterBatchMode) {
                                        setChapterBatchMode(false);
                                        setSelectedChapterIds(new Set());
                                      } else {
                                        setRenamingSectionId(null);
                                        setChapterBatchMode(true);
                                        setSelectedChapterIds(new Set());
                                      }
                                    }}
                                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                                      chapterBatchMode
                                        ? "border-brand bg-brand text-brand-foreground"
                                        : "border-border bg-background text-muted-foreground hover:text-foreground"
                                    }`}
                                  >
                                    <CheckSquare className="size-3" />
                                    {chapterBatchMode
                                      ? t("workshop.chapterBatch.doneBtn")
                                      : t("workshop.chapterBatch.manageBtn")}
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                          {chapterBatchMode && (
                            <div className="flex items-center justify-between gap-1.5 rounded-lg bg-muted/40 px-2 py-1 text-[11px]">
                              <span className="font-medium text-foreground">
                                {tf("workshop.chapterBatch.selectedCount", {
                                  count: selectedChapterIds.size,
                                })}
                              </span>
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() =>
                                    setSelectedChapterIds(new Set(chapters.map((c) => c.id)))
                                  }
                                  className="text-brand hover:underline"
                                >
                                  {t("workshop.chapterBatch.selectAll")}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setSelectedChapterIds(new Set())}
                                  className="text-muted-foreground hover:text-foreground"
                                >
                                  {t("workshop.chapterBatch.clearSelection")}
                                </button>
                              </div>
                            </div>
                          )}
                          <div className="space-y-1 text-xs">
                            {!chapterBatchMode && (
                              <>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setSelectedChapterRail("all");
                                    setMobileChapterDrawerOpen(false);
                                  }}
                                  className={`w-full flex items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                                    selectedChapterRail === "all"
                                      ? "bg-brand/10 text-brand font-medium"
                                      : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                                  }`}
                                >
                                  <span>{t("problemBank.rail.allProblems")}</span>
                                  <span className="tabular-nums text-[11px]">{detail.problem_count}</span>
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setSelectedChapterRail("unassigned");
                                    setMobileChapterDrawerOpen(false);
                                  }}
                                  className={`w-full flex items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                                    selectedChapterRail === "unassigned"
                                      ? "bg-brand/10 text-brand font-medium"
                                      : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                                  }`}
                                >
                                  <span>{t("problemBank.unassignedSection")}</span>
                                </button>
                              </>
                            )}
                            {renderTreeNodes(null, 0)}
                          </div>
                          {chapterBatchMode ? (
                            <div className="grid grid-cols-3 gap-1 pt-2 border-t border-border/50">
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                data-testid="chapter-batch-reparent-btn"
                                disabled={selectedChapterIds.size === 0 || batchChapterActing}
                                onClick={() => openChapterBatchDialog("reparent")}
                                className="h-7 px-1.5 text-[11px] gap-0.5"
                              >
                                <FolderInput className="size-3 shrink-0" />
                                <span className="truncate">{t("workshop.chapterBatch.reparentBtn")}</span>
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                data-testid="chapter-batch-merge-btn"
                                disabled={selectedChapterIds.size < 2 || batchChapterActing}
                                onClick={() => openChapterBatchDialog("merge")}
                                className="h-7 px-1.5 text-[11px] gap-0.5"
                              >
                                <GitMerge className="size-3 shrink-0" />
                                <span className="truncate">{t("workshop.chapterBatch.mergeBtn")}</span>
                              </Button>
                              <Button
                                type="button"
                                size="sm"
                                variant="destructive"
                                data-testid="chapter-batch-delete-btn"
                                disabled={selectedChapterIds.size === 0 || batchChapterActing}
                                onClick={() => openChapterBatchDialog("delete")}
                                className="h-7 px-1.5 text-[11px] gap-0.5"
                              >
                                <Trash2 className="size-3 shrink-0" />
                                <span className="truncate">{t("workshop.chapterBatch.deleteBtn")}</span>
                              </Button>
                            </div>
                          ) : (
                            detail.can_edit && (
                              <div className="flex items-center gap-1.5 pt-2 border-t border-border/50">
                                <input
                                  type="text"
                                  value={newSectionTitle}
                                  onChange={(e) => setNewSectionTitle(e.target.value)}
                                  placeholder={t("workshop.chapterTitlePlaceholder")}
                                  className="flex-1 min-w-0 rounded-lg border border-border bg-background px-2 py-1 text-xs text-foreground"
                                />
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="outline"
                                  disabled={!newSectionTitle.trim() || creatingSection}
                                  onClick={() => void handleCreateSection("chapter")}
                                  className="h-7 px-2 text-xs shrink-0"
                                >
                                  <Plus className="size-3.5" />
                                </Button>
                              </div>
                            )
                          )}
                        </div>
                      );

                      return (
                        <>
                          {/* 移动端章节目录抽屉触发按钮 */}
                          <div className="lg:hidden w-full">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              onClick={() => setMobileChapterDrawerOpen(true)}
                              className="gap-1.5 text-xs"
                            >
                              <ListTree className="size-3.5" />
                              {t("workshop.tabChapters")}
                            </Button>
                          </div>
                          {mobileChapterDrawerOpen && (
                            <div className="fixed inset-0 z-50 lg:hidden flex bg-black/40 backdrop-blur-xs">
                              <div className="w-72 max-w-[85vw] h-full bg-card border-r border-border p-4 overflow-y-auto space-y-3">
                                <div className="flex items-center justify-between">
                                  <span className="text-sm font-semibold">{t("workshop.tabChapters")}</span>
                                  <button
                                    type="button"
                                    onClick={() => setMobileChapterDrawerOpen(false)}
                                    className="p-1 text-muted-foreground hover:text-foreground"
                                  >
                                    <X className="size-4" />
                                  </button>
                                </div>
                                {railContent}
                              </div>
                              <div
                                className="flex-1"
                                onClick={() => setMobileChapterDrawerOpen(false)}
                              />
                            </div>
                          )}
                          <aside className="hidden lg:block w-60 shrink-0 rounded-2xl border border-border/60 bg-card p-3.5">
                            {railContent}
                          </aside>
                        </>
                      );
                    })()}

                    <div className="flex-1 min-w-0 w-full">
                      <ProblemBankCore
                        adapter={setBankAdapter}
                        externalFilterPatch={railFilterPatch}
                        reloadSignal={coreReloadSignal}
                        showQuickStartStrip
                        allowCreateProblem={detail.can_edit}
                        openCreateSignal={openCreateSignal}
                        focusedProblemId={focusedProblemId}
                        onForked={(newSetId, focusedNewProblemId) => {
                          router.push(
                            focusedNewProblemId
                              ? `/sets/${newSetId}?focus=${encodeURIComponent(focusedNewProblemId)}`
                              : `/sets/${newSetId}`,
                          );
                        }}
                      />
                    </div>
                  </div>
                )}

                {/* Tab 2: 试卷与模考（R3 已对所有题目集开放） */}
                {activeTab === "papers" && (
                  <section className="space-y-4">
                    {detail.can_edit && (
                      <div className="space-y-3 rounded-2xl border border-border/60 bg-card p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="text-xs text-muted-foreground">
                            {t("exam.workbench.setPapersToolbarHint")}
                          </div>
                          <div className="flex flex-wrap items-center gap-2">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              data-testid="set-import-paper-btn"
                              onClick={() => setPaperImportOpen(true)}
                              className="gap-1.5"
                            >
                              <Upload className="size-3.5" />
                                {t("exam.importPaperBtn")}
                              </Button>
                            <Button
                              type="button"
                              size="sm"
                              data-testid="set-open-workbench-btn"
                              onClick={() => {
                                setEditingSetPaper(null);
                                setComposerOpen(true);
                              }}
                              className="gap-1.5"
                            >
                              <Plus className="size-3.5" />
                              {t("exam.workbench.openWorkbenchBtn")}
                            </Button>
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 border-t border-border/50 pt-3">
                          <input
                            type="text"
                            value={newSectionTitle}
                            onChange={(e) => setNewSectionTitle(e.target.value)}
                            placeholder={t("workshop.paperTitlePlaceholder")}
                            className="flex-1 min-w-[180px] rounded-xl border border-border bg-background px-3 py-1.5 text-xs text-foreground"
                          />
                          <input
                            type="number"
                            min={5}
                            max={600}
                            value={newPaperDuration}
                            onChange={(e) => setNewPaperDuration(e.target.value)}
                            placeholder={t("workshop.paperDurationLabel")}
                            className="w-28 rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
                          />
                          <input
                            type="number"
                            min={1990}
                            max={2100}
                            value={newPaperYear}
                            onChange={(e) => setNewPaperYear(e.target.value)}
                            placeholder={t("workshop.paperYearLabel")}
                            className="w-28 rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
                          />
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={!newSectionTitle.trim() || creatingSection}
                            onClick={() => void handleCreateSection("paper")}
                          >
                            <Plus className="size-3.5 mr-1" />
                            {t("workshop.addPaperBtn")}
                          </Button>
                        </div>
                      </div>
                    )}

                    {papers.length === 0 ? (
                      <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                        {t("workshop.papersEmpty")}
                      </div>
                    ) : (
                      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                        {papers.map((sec) => {
                          const cfg = sec.paper_config ?? {};
                          const isHighlighted = highlightedPaperId === sec.id;
                          return (
                            <div
                              key={sec.id}
                              id={`paper-card-${sec.id}`}
                              className={`flex flex-col justify-between gap-3 rounded-2xl border bg-card p-4 transition-all ${
                                isHighlighted
                                  ? "border-brand ring-2 ring-brand/30"
                                  : "border-border/60"
                              }`}
                            >
                              <div className="space-y-1">
                                <div className="flex items-center justify-between gap-2">
                                  <h3 className="text-sm font-semibold text-foreground">
                                    {sec.title}
                                  </h3>
                                  {cfg.year && (
                                    <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
                                      {cfg.year}
                                    </span>
                                  )}
                                </div>
                                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                                  <span>{tf("workshop.cardProblems", { count: sec.problem_count })}</span>
                                  {cfg.total_points != null && (
                                    <span>{tf("exam.paperTotalPointsTag", { points: cfg.total_points })}</span>
                                  )}
                                  {cfg.duration_minutes != null && (
                                    <span className="inline-flex items-center gap-1">
                                      <Clock className="size-3" />
                                      {cfg.duration_minutes} min
                                    </span>
                                  )}
                                </div>
                              </div>
                              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 pt-3">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <Button
                                    type="button"
                                    size="sm"
                                    disabled={sec.problem_count === 0 || startingExamSecId === sec.id}
                                    onClick={() => void handleStartPaperExam(sec)}
                                  >
                                    <Play className="size-3.5 mr-1" />
                                    {t("workshop.startPaperExamBtn")}
                                  </Button>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="outline"
                                    disabled={sec.problem_count === 0}
                                    onClick={() => void handleStartPractice({ sectionId: sec.id })}
                                  >
                                    {t("workshop.practiceSectionBtn")}
                                  </Button>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="outline"
                                    disabled={sec.problem_count === 0 || busyPaperSecId === sec.id}
                                    onClick={async () => {
                                      setBusyPaperSecId(sec.id);
                                      try {
                                        const exp = await exportProblemSetPaperMarkdown(
                                          detail.id,
                                          sec.id,
                                          false,
                                        );
                                        downloadMarkdownFile(exp.filename, exp.markdown);
                                      } catch (err) {
                                        toast.error(
                                          err instanceof Error
                                            ? err.message
                                            : t("exam.exportFailed"),
                                        );
                                      } finally {
                                        setBusyPaperSecId(null);
                                      }
                                    }}
                                  >
                                    <Download className="size-3.5 mr-1" />
                                    {t("exam.exportPaperBtn")}
                                  </Button>
                                  {!isGuest && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      disabled={sec.problem_count === 0 || busyPaperSecId === sec.id}
                                      onClick={async () => {
                                        setBusyPaperSecId(sec.id);
                                        try {
                                          const exp = await exportProblemSetPaperMarkdown(
                                            detail.id,
                                            sec.id,
                                            true,
                                          );
                                          downloadMarkdownFile(exp.filename, exp.markdown);
                                        } catch (err) {
                                          toast.error(
                                            err instanceof Error
                                              ? err.message
                                              : t("exam.exportFailed"),
                                          );
                                        } finally {
                                          setBusyPaperSecId(null);
                                        }
                                      }}
                                      className="text-xs"
                                    >
                                      {t("exam.exportWithAnswersBtn")}
                                    </Button>
                                  )}
                                </div>
                                <div className="flex flex-wrap items-center gap-1">
                                  {detail.can_edit && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="outline"
                                      disabled={busyPaperSecId === sec.id}
                                      onClick={async () => {
                                        setBusyPaperSecId(sec.id);
                                        try {
                                          const paperDetail = await getProblemSetPaperDetail(
                                            detail.id,
                                            sec.id,
                                          );
                                          setEditingSetPaper(paperDetail);
                                          setComposerOpen(true);
                                        } catch (err) {
                                          toast.error(
                                            err instanceof Error
                                              ? err.message
                                              : t("exam.loadFailed"),
                                          );
                                        } finally {
                                          setBusyPaperSecId(null);
                                        }
                                      }}
                                    >
                                      <Pencil className="size-3.5 mr-1" />
                                      {t("exam.workbench.editStructureBtn")}
                                    </Button>
                                  )}
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="outline"
                                    disabled={busyPaperSecId === sec.id}
                                    onClick={async () => {
                                      setBusyPaperSecId(sec.id);
                                      try {
                                        const currentlyShielded =
                                          sec.paper_shield?.effective_shield ?? true;
                                        if (isGuest) {
                                          setGuestPaperShieldOverride(
                                            sec.id,
                                            currentlyShielded ? "unlock" : "lock",
                                          );
                                        } else {
                                          await setProblemSetPaperShieldPreference(
                                            detail.id,
                                            sec.id,
                                            currentlyShielded ? "unlock" : "lock",
                                          );
                                        }
                                        toast.success(
                                          currentlyShielded
                                            ? t("problemBank.shield.unlockedToast")
                                            : t("problemBank.shield.lockedToast"),
                                        );
                                        await loadDetail();
                                        setCoreReloadSignal((n) => n + 1);
                                      } catch (err) {
                                        toast.error(
                                          err instanceof Error
                                            ? err.message
                                            : t("workshop.actionFailed"),
                                        );
                                      } finally {
                                        setBusyPaperSecId(null);
                                      }
                                    }}
                                    className="gap-1 text-xs"
                                  >
                                    {(sec.paper_shield?.effective_shield ?? true) ? (
                                      <Unlock className="size-3" />
                                    ) : (
                                      <Lock className="size-3" />
                                    )}
                                    {(sec.paper_shield?.effective_shield ?? true)
                                      ? t("problemBank.shield.unlockForMe")
                                      : t("problemBank.shield.lockForMe")}
                                  </Button>
                                  {detail.can_edit && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      onClick={() => setDeletingSection(sec)}
                                      aria-label={t("common.delete")}
                                      title={t("common.delete")}
                                      className="text-destructive hover:text-destructive"
                                    >
                                      <Trash2 className="size-3.5" />
                                    </Button>
                                  )}
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>
                )}

                {/* Tab 3: 错题复盘 */}
                {activeTab === "wrong" && (
                  <section className="space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      {isGuest ? (
                        <p className="text-xs text-muted-foreground">{t("workshop.guestWrongHint")}</p>
                      ) : (
                        <span className="text-xs text-muted-foreground">
                          {tf("workshop.cardProblems", { count: wrongAnswers.length })}
                        </span>
                      )}
                      {((isGuest && guestWrongProblems.length > 0) ||
                        (!isGuest && wrongAnswers.length > 0)) && (
                        <Button
                          type="button"
                          size="sm"
                          disabled={retryingWrong}
                          onClick={handleRetryAllWrong}
                          className="rounded-full gap-1.5"
                        >
                          <RotateCcw className="size-3.5" />
                          {t("workshop.wrongRetryBtn")}
                        </Button>
                      )}
                    </div>

                    {isGuest ? (
                      guestWrongProblems.length === 0 ? (
                        <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                          {t("workshop.wrongEmpty")}
                        </div>
                      ) : (
                        <div className="space-y-2.5">
                          {guestWrongProblems.map((p) => (
                            <div
                              key={p.id}
                              className="rounded-xl border border-border/60 bg-card p-4 space-y-1.5"
                            >
                              <div className="text-xs text-muted-foreground">
                                {getQuestionTypeLabel(p.question_type, t)}
                              </div>
                              <MarkdownRenderer content={p.question} className="text-sm text-foreground" />
                            </div>
                          ))}
                        </div>
                      )
                    ) : wrongAnswers.length === 0 ? (
                      <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                        {t("workshop.wrongEmpty")}
                      </div>
                    ) : (
                      <div className="space-y-3">
                        {wrongAnswers.map((wa) => (
                          <div
                            key={wa.id}
                            className="rounded-xl border border-border/60 bg-card p-4 space-y-2.5"
                          >
                            <div className="flex items-start justify-between gap-3">
                              <MarkdownRenderer
                                content={wa.question}
                                className="text-sm font-medium text-foreground flex-1"
                              />
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                disabled={markingWrongId === wa.id}
                                onClick={() => void handleMarkWrongMastered(wa.id)}
                                className="shrink-0 gap-1"
                              >
                                <CheckCircle2 className="size-3.5" />
                                {t("workshop.wrongMarkMastered")}
                              </Button>
                            </div>
                            <div className="grid grid-cols-1 gap-2 rounded-lg bg-muted/40 p-3 text-xs sm:grid-cols-2">
                              <div>
                                <span className="text-muted-foreground">
                                  {t("wrongAnswers.yourLastAnswer")}:{" "}
                                </span>
                                <span className="font-medium text-destructive">{wa.user_answer}</span>
                              </div>
                              {wa.correct_answer && (
                                <div>
                                  <span className="text-muted-foreground">
                                    {t("wrongAnswers.correctAnswerLabel")}:{" "}
                                  </span>
                                  <span className="font-medium text-success">
                                    {wa.correct_answer}
                                  </span>
                                </div>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}

                {/* Tab 6: 模考记录 */}
                {activeTab === "history" && (
                  <section className="space-y-3">
                    {examHistory.length === 0 ? (
                      <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                        {t("workshop.examHistoryEmpty")}
                      </div>
                    ) : (
                      examHistory.map((h) => (
                        <div
                          key={h.id}
                          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/60 bg-card px-4 py-3"
                        >
                          <div className="space-y-0.5">
                            <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                              <History className="size-3.5 text-muted-foreground" />
                              <span>{h.paper_title || detail.title}</span>
                            </div>
                            <div className="text-xs text-muted-foreground">
                              {h.total_points != null && h.earned_points != null
                                ? tf("exam.historyPointsMeta", {
                                    earned: h.earned_points,
                                    totalPoints: h.total_points,
                                    correct: h.correct_count,
                                    total: h.total_count,
                                  })
                                : `${h.correct_count}/${h.total_count} (${h.accuracy}%)`}
                            </div>
                          </div>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            onClick={() => void handleOpenHistoryReport(h)}
                          >
                            {t("workshop.viewReportBtn")}
                          </Button>
                        </div>
                      ))
                    )}
                  </section>
                )}
              </>
            )}
          </div>
        </main>
      </div>

      {detail && editSetOpen && (
        <SetFormModal
          mode="edit"
          initial={detail}
          isAdmin={isAdmin}
          onClose={() => setEditSetOpen(false)}
          onSubmit={(payload) => handleUpdateSet(payload as ProblemSetUpdatePayload)}
        />
      )}

      {detail && deletingSection && (
        <SectionDeleteDialog
          setId={detail.id}
          section={deletingSection}
          onClose={() => setDeletingSection(null)}
          onDeleted={() => {
            if (deletingSection && selectedChapterRail === deletingSection.id) {
              setSelectedChapterRail("all");
            }
            void loadDetail();
            setCoreReloadSignal((n) => n + 1);
          }}
        />
      )}

      <Suspense fallback={null}>
        <SetDetailSearchParamsSync onSync={handleSearchParamsSync} />
      </Suspense>

      {detail && detail.can_edit && (importOpen || paperImportOpen) && (
        <UnifiedImportDialog
          open={importOpen || paperImportOpen}
          courseId={null}
          defaultTargetMode="existing_set"
          defaultImportMode={paperImportOpen ? "single_paper" : "bank"}
          targetProblemSetId={detail.id}
          targetProblemSetTitle={detail.title}
          initialJobId={importJobId}
          aiActionsEnabled={health ? health.llm_available : true}
          onOpenChange={(next) => {
            setImportOpen(next);
            setPaperImportOpen(next);
            if (!next) {
              setImportJobId(null);
              clearImportJobQueryParam();
            }
          }}
          onApplied={async () => {
            await loadDetail();
            setCoreReloadSignal((n) => n + 1);
          }}
        />
      )}

      {detail && detail.can_edit && detail.forked_from_id && upstreamSyncOpen && (
        <UpstreamSyncDialog
          open={upstreamSyncOpen}
          problemSetId={detail.id}
          onClose={() => setUpstreamSyncOpen(false)}
          onSynced={() => {
            void loadDetail();
            setCoreReloadSignal((n) => n + 1);
          }}
        />
      )}

      <Dialog
        open={chapterBatchDialog !== null}
        onOpenChange={(open) => {
          if (!open && !batchChapterActing) setChapterBatchDialog(null);
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>
              {chapterBatchDialog === "reparent"
                ? t("workshop.chapterBatch.reparentTitle")
                : chapterBatchDialog === "merge"
                  ? t("workshop.chapterBatch.mergeTitle")
                  : t("workshop.chapterBatch.deleteTitle")}
            </DialogTitle>
            <DialogDescription>
              {chapterBatchDialog === "reparent"
                ? tf("workshop.chapterBatch.reparentDesc", { count: selectedChapterIds.size })
                : chapterBatchDialog === "merge"
                  ? tf("workshop.chapterBatch.mergeDesc", { count: selectedChapterIds.size })
                  : tf("workshop.chapterBatch.deleteDesc", { count: selectedChapterIds.size })}
            </DialogDescription>
          </DialogHeader>

          {chapterBatchDialog === "reparent" && (
            <div className="space-y-2 py-2">
              <label className="text-xs font-medium text-foreground block">
                {t("workshop.chapterBatch.targetParentLabel")}
              </label>
              <select
                value={batchTargetParentId}
                onChange={(e) => setBatchTargetParentId(e.target.value)}
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
              >
                <option value="">{t("workshop.chapterBatch.topLevelOption")}</option>
                {chapters.map((ch) => (
                  <option
                    key={ch.id}
                    value={ch.id}
                    disabled={forbiddenBatchParentIds.has(ch.id)}
                  >
                    {ch.parent_id ? `↳ ${ch.title}` : ch.title}
                  </option>
                ))}
              </select>
            </div>
          )}

          {chapterBatchDialog === "merge" && (
            <div className="space-y-2 py-2">
              <label className="text-xs font-medium text-foreground block">
                {t("workshop.chapterBatch.targetMergeLabel")}
              </label>
              <select
                value={batchMergeTargetId}
                onChange={(e) => setBatchMergeTargetId(e.target.value)}
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
              >
                {chapters
                  .filter((ch) => selectedChapterIds.has(ch.id))
                  .map((ch) => (
                    <option key={ch.id} value={ch.id}>
                      {ch.title} ({ch.problem_count})
                    </option>
                  ))}
              </select>
            </div>
          )}

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setChapterBatchDialog(null)}
              disabled={batchChapterActing}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              variant={chapterBatchDialog === "delete" ? "destructive" : "default"}
              data-testid="chapter-batch-confirm-btn"
              onClick={() => void handleConfirmChapterBatch()}
              disabled={
                batchChapterActing ||
                (chapterBatchDialog === "merge" && !batchMergeTargetId)
              }
              className="gap-1.5"
            >
              {batchChapterActing && <Loader2 className="size-3.5 animate-spin" />}
              {t("common.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={reconcileOpen} onOpenChange={setReconcileOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-1.5">
              <Sparkles className="size-4 text-brand" />
              {t("workshop.reconcileModalTitle")}
            </DialogTitle>
            <DialogDescription>{t("workshop.reconcileModalDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2 text-xs">
            <div className="space-y-1.5">
              <label className="font-medium text-foreground block">
                {t("workshop.reconcileScopeLabel")}
              </label>
              <div className="grid grid-cols-1 gap-1.5">
                <label className="flex items-center gap-2 rounded-xl border border-border px-3 py-2 cursor-pointer hover:bg-muted/40">
                  <input
                    type="radio"
                    name="reconcile-mode"
                    checked={reconcileMode === "unassigned_only"}
                    onChange={() => setReconcileMode("unassigned_only")}
                  />
                  <span>{t("workshop.reconcileScopeUnassigned")}</span>
                </label>
                <label className="flex items-center gap-2 rounded-xl border border-border px-3 py-2 cursor-pointer hover:bg-muted/40">
                  <input
                    type="radio"
                    name="reconcile-mode"
                    checked={reconcileMode === "all"}
                    onChange={() => setReconcileMode("all")}
                  />
                  <span>{t("workshop.reconcileScopeAll")}</span>
                </label>
              </div>
            </div>
            <label className="flex items-start gap-2 rounded-xl border border-border/70 bg-muted/20 px-3 py-2.5 cursor-pointer">
              <input
                type="checkbox"
                checked={reconcileAllowCreate}
                onChange={(e) => setReconcileAllowCreate(e.target.checked)}
                className="mt-0.5"
              />
              <span className="space-y-0.5">
                <span className="block font-medium text-foreground">
                  {t("workshop.reconcileAllowCreate")}
                </span>
                <span className="block text-[11px] text-muted-foreground">
                  {t("workshop.reconcileAllowCreateHint")}
                </span>
              </span>
            </label>
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setReconcileOpen(false)}
              disabled={reconcilingChapters}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              data-testid="set-reconcile-confirm-btn"
              onClick={() => void handleReconcileChapters()}
              disabled={reconcilingChapters}
              className="gap-1.5"
            >
              {reconcilingChapters ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  {t("workshop.reconcileRunning")}
                </>
              ) : (
                <>
                  <Sparkles className="size-3.5" />
                  {t("workshop.reconcileConfirmBtn")}
                </>
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={mountModalOpen} onOpenChange={setMountModalOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{t("workshop.mountModalTitle")}</DialogTitle>
            <DialogDescription>{t("workshop.mountModalDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-2 py-2">
            <label className="text-xs font-medium text-foreground block">
              {t("workshop.mountSelectCourseLabel")}
            </label>
            <select
              value={mountCourseId}
              onChange={(e) => setMountCourseId(e.target.value)}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
            >
              {courses.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setMountModalOpen(false)}
              disabled={mountingToCourse}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              onClick={() => void handleMountToCourse()}
              disabled={!mountCourseId || mountingToCourse}
            >
              {t("workshop.mountConfirmBtn")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
