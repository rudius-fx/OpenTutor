"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  ArrowLeft,
  BookOpen,
  CalendarCheck2,
  CheckCircle2,
  Clock,
  Download,
  FileText,
  GitFork,
  Globe,
  History,
  Layers,
  Library,
  Lock,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Settings2,
  Sparkles,
  Trash2,
  Upload,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import {
  abandonProblemSetExam,
  buildProblemSetPracticeSet,
  createProblemSetProblem,
  createProblemSetSection,
  deleteProblemSet,
  deleteProblemSetProblem,
  deleteProblemSetSection,
  exportProblemSetPaperMarkdown,
  forkProblemSet,
  getActiveProblemSetExam,
  getHealthStatus,
  getProblemDetail,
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
  startProblemSetPaperExam,
  submitProblemSetExam,
  updateProblemSet,
  updateProblemSetPreference,
  updateProblemSetProblem,
  type ExamHistoryItem,
  type ExamReport,
  type ExamRoundActive,
  type HealthStatus,
  type ProblemSetDetail,
  type ProblemSetPaperDetail,
  type ProblemSetProblemCreatePayload,
  type ProblemSetProblemUpdatePayload,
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
  listGuestExamHistory,
  getGuestExamReport,
  saveGuestActiveExam,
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
import { UnifiedImportDialog } from "@/components/import-center/unified-import-dialog";
import {
  PaperComposerWorkbench,
  PaperImportModal,
  downloadMarkdownFile,
} from "@/components/exam-workbench";
import { BankPracticeRunner } from "@/app/course/[id]/bank/_components/bank-practice-runner";
import { ExamSession } from "@/app/course/[id]/exam/_components/exam-session";
import { ExamReportView } from "@/app/course/[id]/exam/_components/exam-report";
import { SetFormModal } from "../_components/set-form-modal";
import { ProblemEditorModal } from "./components/problem-editor-modal";

type DetailTab = "practice" | "chapters" | "papers" | "problems" | "wrong" | "history";

const VALID_DETAIL_TABS: readonly DetailTab[] = [
  "practice",
  "chapters",
  "papers",
  "problems",
  "wrong",
  "history",
];

function SetDetailSearchParamsSync({
  onSync,
}: {
  onSync: (params: { tab: DetailTab | null; paperId: string | null; importJobId: string | null }) => void;
}) {
  const searchParams = useSearchParams();
  const tabParam = searchParams.get("tab");
  const paperParam = searchParams.get("paper");
  const jobParam = searchParams.get("importJob");

  useEffect(() => {
    const validTab =
      tabParam && (VALID_DETAIL_TABS as readonly string[]).includes(tabParam)
        ? (tabParam as DetailTab)
        : null;
    if (validTab || paperParam || jobParam) {
      onSync({
        tab: validTab,
        paperId: paperParam || null,
        importJobId: jobParam || null,
      });
    }
  }, [tabParam, paperParam, jobParam, onSync]);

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
  const [activeTab, setActiveTab] = useState<DetailTab>("practice");
  const [tabInitialized, setTabInitialized] = useState(false);
  const [highlightedPaperId, setHighlightedPaperId] = useState<string | null>(null);
  const [showTodayAnchor, setShowTodayAnchor] = useState(false);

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
  const [createProbOpen, setCreateProbOpen] = useState(false);
  const [editingProblem, setEditingProblem] = useState<{
    id: string;
    question_type: string;
    question: string;
    options?: Record<string, string> | null;
    correct_answer?: string | null;
    explanation?: string | null;
    difficulty_layer?: number | null;
    knowledge_points?: string[];
    section_id?: string | null;
  } | null>(null);
  const [newSectionTitle, setNewSectionTitle] = useState("");
  const [newPaperDuration, setNewPaperDuration] = useState("90");
  const [newPaperYear, setNewPaperYear] = useState("");
  const [togglingToday, setTogglingToday] = useState(false);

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
    }: {
      tab: DetailTab | null;
      paperId: string | null;
      importJobId: string | null;
    }) => {
      if (tab) {
        setActiveTab(tab);
        setTabInitialized(true);
      }
      if (paperId) {
        setHighlightedPaperId(paperId);
        if (!tab) {
          setActiveTab("papers");
          setTabInitialized(true);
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
      if (!tabInitialized) {
        if (data.organization_mode === "workbook") {
          setActiveTab("chapters");
        } else if (data.organization_mode === "past_papers") {
          setActiveTab("papers");
        } else {
          setActiveTab("practice");
        }
        setTabInitialized(true);
      }
    } catch {
      setNotFound(true);
      setDetail(null);
    } finally {
      setLoading(false);
    }
  }, [roleReady, setId, tabInitialized]);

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

  const loadExamMeta = useCallback(async () => {
    if (!setId || !roleReady || notFound) return;
    if (isGuest) {
      setExamHistory(listGuestExamHistory(guestScopeKey));
      return;
    }
    try {
      const [active, hist] = await Promise.all([
        getActiveProblemSetExam(setId),
        listProblemSetExamHistory(setId, 20),
      ]);
      setActiveExam(active);
      setActiveExamSectionId(active?.section_id ?? active?.paper_id ?? null);
      setExamHistory(hist);
    } catch {
      // ignore
    }
  }, [guestScopeKey, isGuest, notFound, roleReady, setId]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (detail) {
      void loadProblems();
      void loadWrongAnswers();
      void loadExamMeta();
    }
  }, [detail, loadExamMeta, loadProblems, loadWrongAnswers]);

  const chapters = useMemo(
    () => (detail?.sections ?? []).filter((s) => s.section_type !== "paper"),
    [detail?.sections],
  );
  const papers = useMemo(
    () => (detail?.sections ?? []).filter((s) => s.section_type === "paper"),
    [detail?.sections],
  );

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
    if (!detail) return;
    const updated = await updateProblemSet(detail.id, payload);
    setDetail(updated);
    toast.success(t("workshop.savedToast"));
  };

  const handleDeleteSet = async () => {
    if (!detail) return;
    if (typeof window !== "undefined" && !window.confirm(t("workshop.confirmDeleteSet"))) {
      return;
    }
    try {
      await deleteProblemSet(detail.id);
      toast.success(t("workshop.deletedToast"));
      router.push("/sets");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const handleCreateSection = async (sectionType: "chapter" | "paper") => {
    if (!detail || !newSectionTitle.trim()) return;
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
    }
  };

  const handleDeleteSection = async (secId: string) => {
    if (!detail) return;
    try {
      await deleteProblemSetSection(detail.id, secId);
      toast.success(t("workshop.savedToast"));
      await loadDetail();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const handleCreateProblem = async (payload: ProblemSetProblemCreatePayload) => {
    if (!detail) return;
    await createProblemSetProblem(detail.id, payload);
    toast.success(t("workshop.problemCreatedToast"));
    await Promise.all([loadDetail(), loadProblems()]);
  };

  const handleOpenEditProblem = async (p: QuestionBankItem & { section_id?: string | null }) => {
    try {
      const full = await getProblemDetail(p.id);
      setEditingProblem({
        id: p.id,
        question_type: full.question_type,
        question: full.question,
        options: full.options ?? null,
        correct_answer: full.correct_answer ?? null,
        explanation: full.explanation ?? null,
        difficulty_layer: full.difficulty_layer ?? 2,
        knowledge_points: p.knowledge_points ?? [],
        section_id: p.section_id ?? null,
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const handleSaveEditProblem = async (payload: ProblemSetProblemUpdatePayload) => {
    if (!detail || !editingProblem) return;
    await updateProblemSetProblem(detail.id, editingProblem.id, payload);
    toast.success(t("workshop.savedToast"));
    await Promise.all([loadDetail(), loadProblems()]);
  };

  const handleDeleteProblem = async (problemId: string) => {
    if (!detail) return;
    try {
      await deleteProblemSetProblem(detail.id, problemId);
      toast.success(t("workshop.problemDeletedToast"));
      await Promise.all([loadDetail(), loadProblems()]);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const handleMarkWrongMastered = async (waId: string) => {
    try {
      await markWrongAnswerMastered(waId, true);
      toast.success(t("workshop.wrongMasteredToast"));
      await loadWrongAnswers();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    }
  };

  const handleRetryAllWrong = () => {
    if (isGuest) {
      if (guestWrongProblems.length > 0) {
        setPracticeItems(guestWrongProblems);
      }
      return;
    }
    const wrongPidSet = new Set(wrongAnswers.map((w) => w.problem_id));
    const matched = problems.filter((p) => wrongPidSet.has(p.id));
    if (matched.length > 0) {
      setPracticeItems(matched);
    } else {
      void handleStartPractice();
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

  const tabs: { id: DetailTab; label: string; show: boolean }[] = [
    { id: "chapters", label: t("workshop.tabChapters"), show: detail?.organization_mode === "workbook" },
    {
      id: "papers",
      label: t("workshop.tabPapers"),
      show: detail?.organization_mode === "past_papers" || papers.length > 0,
    },
    { id: "practice", label: t("workshop.tabPractice"), show: true },
    { id: "problems", label: `${t("workshop.tabProblems")} (${problemsTotal})`, show: true },
    { id: "wrong", label: t("workshop.tabWrong"), show: true },
    {
      id: "history",
      label: t("workshop.tabExamHistory"),
      show: detail?.organization_mode === "past_papers" || papers.length > 0 || examHistory.length > 0,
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
            void loadProblems();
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
              void loadProblems();
              void loadWrongAnswers();
            }}
            onReconfigure={() => {
              setPracticeItems(null);
              setActiveTab("practice");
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
    <div className="min-h-screen bg-background">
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

        <main className="flex-1 overflow-y-auto scrollbar-thin">
          <div className="mx-auto flex max-w-5xl flex-col gap-6 px-4 py-6 sm:px-6 md:px-10 md:py-8">
            <div className="flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => router.push("/sets")}
                className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
              >
                <ArrowLeft className="size-3.5" />
                {t("workshop.backToPlaza")}
              </button>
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
                {/* 顶栏信息卡片 */}
                <section className="rounded-2xl border border-border/60 bg-card p-5 space-y-4 card-shadow">
                  <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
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
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 shrink-0">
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
                            onClick={() => void handleDeleteSet()}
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
                              onClick={() => void handleUpdateSet({ visibility: "guest_public" })}
                            >
                              {t("workshop.moderateGuestPublic")}
                            </Button>
                          )}
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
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

                {/* Tab 1: 开始刷题 */}
                {activeTab === "practice" && (
                  <section className="rounded-2xl border border-border/60 bg-card p-5 space-y-4">
                    <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
                      <div className="space-y-1.5">
                        <label className="text-xs font-medium text-foreground">
                          {t("bank.questionType")}
                        </label>
                        <select
                          value={practiceQType}
                          onChange={(e) => setPracticeQType(e.target.value)}
                          className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
                        >
                          <option value="all">{t("bank.practice.status.all")}</option>
                          {Object.entries(detail.by_question_type).map(([qt, cnt]) => (
                            <option key={qt} value={qt}>
                              {getQuestionTypeLabel(qt, t)} ({cnt})
                            </option>
                          ))}
                        </select>
                      </div>

                      {!isGuest && (
                        <div className="space-y-1.5">
                          <label className="text-xs font-medium text-foreground">
                            {t("workshop.practiceStatusLabel")}
                          </label>
                          <select
                            value={practiceStatus}
                            onChange={(e) =>
                              setPracticeStatus(
                                e.target.value as "all" | "unanswered" | "wrong" | "answered",
                              )
                            }
                            className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
                          >
                            <option value="all">{t("workshop.practiceStatus.all")}</option>
                            <option value="unanswered">{t("workshop.practiceStatus.unanswered")}</option>
                            <option value="wrong">{t("workshop.practiceStatus.wrong")}</option>
                            <option value="answered">{t("workshop.practiceStatus.answered")}</option>
                          </select>
                        </div>
                      )}

                      <div className="space-y-1.5">
                        <label className="text-xs font-medium text-foreground">
                          {t("workshop.practiceCountLabel")}
                        </label>
                        <select
                          value={practiceLimit}
                          onChange={(e) => setPracticeLimit(Number(e.target.value))}
                          className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
                        >
                          {[10, 20, 30, 50, 100].map((n) => (
                            <option key={n} value={n}>
                              {n}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
                      <label className="inline-flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
                        <input
                          type="checkbox"
                          checked={practiceShuffle}
                          onChange={(e) => setPracticeShuffle(e.target.checked)}
                        />
                        {t("workshop.practiceShuffle")}
                      </label>

                      <Button
                        type="button"
                        disabled={startingPractice}
                        onClick={() => void handleStartPractice()}
                        className="rounded-full gap-1.5"
                      >
                        <Play className="size-3.5" />
                        {t("workshop.practiceStartBtn")}
                      </Button>
                    </div>
                  </section>
                )}

                {/* Tab 2: 练习册章节目录 */}
                {activeTab === "chapters" && (
                  <section className="space-y-4">
                    {detail.can_edit && (
                      <div className="flex flex-wrap gap-2 rounded-2xl border border-border/60 bg-card p-4">
                        <input
                          type="text"
                          value={newSectionTitle}
                          onChange={(e) => setNewSectionTitle(e.target.value)}
                          placeholder={t("workshop.chapterTitlePlaceholder")}
                          className="flex-1 min-w-[200px] rounded-xl border border-border bg-background px-3 py-1.5 text-xs text-foreground"
                        />
                        <Button
                          type="button"
                          size="sm"
                          disabled={!newSectionTitle.trim()}
                          onClick={() => void handleCreateSection("chapter")}
                        >
                          <Plus className="size-3.5 mr-1" />
                          {t("workshop.addChapterBtn")}
                        </Button>
                      </div>
                    )}

                    {chapters.length === 0 ? (
                      <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                        {t("workshop.chaptersEmpty")}
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        {chapters.map((sec) => (
                          <div
                            key={sec.id}
                            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/60 bg-card px-4 py-3"
                          >
                            <div>
                              <div className="text-sm font-medium text-foreground">{sec.title}</div>
                              <div className="text-xs text-muted-foreground">
                                {tf("workshop.cardProblems", { count: sec.problem_count })}
                              </div>
                            </div>
                            <div className="flex items-center gap-2">
                              <Button
                                type="button"
                                size="sm"
                                variant="secondary"
                                disabled={sec.problem_count === 0}
                                onClick={() => void handleStartPractice({ sectionId: sec.id })}
                              >
                                <Play className="size-3.5 mr-1" />
                                {t("workshop.practiceSectionBtn")}
                              </Button>
                              {detail.can_edit && (
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="ghost"
                                  onClick={() => void handleDeleteSection(sec.id)}
                                  className="text-destructive hover:text-destructive"
                                >
                                  <Trash2 className="size-3.5" />
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}

                {/* Tab 3: 历年套卷模考 */}
                {activeTab === "papers" && (
                  <section className="space-y-4">
                    {detail.can_edit && (
                      <div className="space-y-3 rounded-2xl border border-border/60 bg-card p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="text-xs text-muted-foreground">
                            {t("exam.workbench.setPapersToolbarHint")}
                          </div>
                          <div className="flex flex-wrap items-center gap-2">
                            {detail.organization_mode === "past_papers" && (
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
                            )}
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
                            disabled={!newSectionTitle.trim()}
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
                                {detail.can_edit && (
                                  <div className="flex items-center gap-1">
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
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      onClick={() => void handleDeleteSection(sec.id)}
                                      className="text-destructive hover:text-destructive"
                                    >
                                      <Trash2 className="size-3.5" />
                                    </Button>
                                  </div>
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>
                )}

                {/* Tab 4: 全部题目 */}
                {activeTab === "problems" && (
                  <section className="space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="search"
                          value={problemSearch}
                          onChange={(e) => setProblemSearch(e.target.value)}
                          placeholder={t("workshop.searchPlaceholder")}
                          className="rounded-xl border border-border bg-card px-3 py-1.5 text-xs text-foreground"
                        />
                        {detail.sections.length > 0 && (
                          <select
                            value={problemSectionFilter}
                            onChange={(e) => setProblemSectionFilter(e.target.value)}
                            className="rounded-xl border border-border bg-card px-2.5 py-1.5 text-xs text-foreground"
                          >
                            <option value="">{t("bank.practice.status.all")}</option>
                            {detail.sections.map((s) => (
                              <option key={s.id} value={s.id}>
                                {s.title}
                              </option>
                            ))}
                          </select>
                        )}
                      </div>
                      {detail.can_edit && (
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => setCreateProbOpen(true)}
                          className="rounded-full gap-1"
                        >
                          <Plus className="size-3.5" />
                          {t("workshop.addProblemBtn")}
                        </Button>
                      )}
                    </div>

                    {problems.length === 0 ? (
                      <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                        {t("workshop.practiceEmpty")}
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        {problems.map((p, idx) => (
                          <div
                            key={p.id}
                            className="rounded-xl border border-border/60 bg-card p-4 space-y-2"
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="min-w-0 flex-1 space-y-1.5">
                                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                                  <span className="font-mono">#{idx + 1}</span>
                                  <span className="rounded-full bg-muted px-2 py-0.5 font-medium text-foreground/80">
                                    {getQuestionTypeLabel(p.question_type, t)}
                                  </span>
                                  <span>L{p.difficulty_layer}</span>
                                  {p.section_title && (
                                    <span className="rounded-full bg-brand/10 px-2 py-0.5 text-brand">
                                      {p.section_title}
                                    </span>
                                  )}
                                </div>
                                <MarkdownRenderer
                                  content={p.question}
                                  className="text-sm text-foreground"
                                />
                              </div>
                              {detail.can_edit && (
                                <div className="flex items-center gap-1 shrink-0">
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="ghost"
                                    onClick={() => void handleOpenEditProblem(p)}
                                  >
                                    <Pencil className="size-3.5" />
                                  </Button>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="ghost"
                                    onClick={() => void handleDeleteProblem(p.id)}
                                    className="text-destructive hover:text-destructive"
                                  >
                                    <Trash2 className="size-3.5" />
                                  </Button>
                                </div>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </section>
                )}

                {/* Tab 5: 错题复盘 */}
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

      {detail && createProbOpen && (
        <ProblemEditorModal
          mode="create"
          sections={detail.sections}
          onClose={() => setCreateProbOpen(false)}
          onSubmit={(payload) => handleCreateProblem(payload as ProblemSetProblemCreatePayload)}
        />
      )}

      {detail && editingProblem && (
        <ProblemEditorModal
          mode="edit"
          sections={detail.sections}
          initial={editingProblem}
          onClose={() => setEditingProblem(null)}
          onSubmit={(payload) => handleSaveEditProblem(payload as ProblemSetProblemUpdatePayload)}
        />
      )}

      <Suspense fallback={null}>
        <SetDetailSearchParamsSync onSync={handleSearchParamsSync} />
      </Suspense>

      {detail && detail.can_edit && (
        <UnifiedImportDialog
          open={importOpen}
          courseId={null}
          defaultTargetMode="existing_set"
          targetProblemSetId={detail.id}
          targetProblemSetTitle={detail.title}
          initialJobId={importJobId}
          aiActionsEnabled={health ? health.llm_available : true}
          onOpenChange={(next) => {
            setImportOpen(next);
            if (!next) {
              setImportJobId(null);
              clearImportJobQueryParam();
            }
          }}
          onApplied={async () => {
            await Promise.all([loadDetail(), loadProblems()]);
          }}
        />
      )}

      {detail && detail.can_edit && detail.organization_mode === "past_papers" && (
        <PaperImportModal
          open={paperImportOpen}
          onOpenChange={setPaperImportOpen}
          mode="problem_set"
          problemSetId={detail.id}
          onImported={() => {
            void loadDetail();
            void loadProblems();
          }}
        />
      )}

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
