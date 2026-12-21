"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import {
  CheckCircle2,
  Database,
  Layers,
  Play,
  RefreshCw,
  Sparkles,
  Tag,
  Trash2,
  Upload,
  Wand2,
} from "lucide-react";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import {
  alignQuestionBankConcepts,
  batchArchiveProblems,
  batchCompleteCourseSolutions,
  getQuestionBankSummary,
  listCourseConcepts,
  listQuestionBank,
  listSourceLabels,
  type ContentNode,
  type CourseConceptItem,
  type QuestionBankItem,
  type QuestionBankSummary,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import {
  OPEN_IMPORT_JOB_EVENT,
  type OpenImportJobEventDetail,
} from "@/components/shell/task-center-drawer";
import { EMPTY_CONTENT_TREE, useCourseStore } from "@/store/course";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  isProblemInGuestActiveExam,
  overlayGuestBankItems,
} from "@/lib/guest-local-store";
import { BankDetailDrawer } from "./_components/bank-detail-drawer";
import { BankPracticeRunner } from "./_components/bank-practice-runner";
import { BankPracticeSetupDialog } from "./_components/bank-practice-setup-dialog";
import { ConceptPullDialog } from "./_components/concept-pull-dialog";
import { QuizImportDialog } from "@/components/sections/practice/quiz-import-dialog";
import { UnifiedImportDialog } from "@/components/import-center/unified-import-dialog";

function ImportJobParamSync({ onDetectJobId }: { onDetectJobId: (jobId: string) => void }) {
  const searchParams = useSearchParams();
  const jobParam = searchParams.get("importJob");
  useEffect(() => {
    if (jobParam) {
      onDetectJobId(jobParam);
    }
  }, [jobParam, onDetectJobId]);
  return null;
}

const PRIORITY_BADGE_STYLE: Record<SourcePriority, string> = {
  past_exam: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300",
  predicted: "bg-orange-100 text-orange-700 dark:bg-orange-900/30 dark:text-orange-300",
  mock: "bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300",
  exercise: "bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300",
  ai_generated: "bg-muted text-muted-foreground",
};

function flattenTree(nodes: ContentNode[], depth = 0): Array<{ id: string; label: string }> {
  const out: Array<{ id: string; label: string }> = [];
  for (const n of nodes) {
    out.push({ id: n.id, label: `${"— ".repeat(depth)}${n.title}` });
    if (n.children && n.children.length > 0) {
      out.push(...flattenTree(n.children, depth + 1));
    }
  }
  return out;
}

function QuestionBankWorkspace({
  courseId,
  isGuest = false,
  aiActionsEnabled = true,
}: {
  courseId: string;
  isGuest?: boolean;
  aiActionsEnabled?: boolean;
}) {
  const t = useT();
  const router = useRouter();
  const pathname = usePathname();
  const contentTree = useCourseStore((s) => s.contentTrees[courseId] ?? EMPTY_CONTENT_TREE);
  const fetchContentTree = useCourseStore((s) => s.fetchContentTree);

  const [summary, setSummary] = useState<QuestionBankSummary | null>(null);
  const [items, setItems] = useState<QuestionBankItem[]>([]);
  const [total, setTotal] = useState(0);
  const [concepts, setConcepts] = useState<CourseConceptItem[]>([]);
  const [sourceLabels, setSourceLabels] = useState<SourceLabelItem[]>([]);
  const [sourceLabelFilter, setSourceLabelFilter] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);

  // 组合筛选状态
  const [chapterId, setChapterId] = useState("");
  const [conceptFilter, setConceptFilter] = useState("");
  const [questionType, setQuestionType] = useState("all");
  const [difficulty, setDifficulty] = useState<string>("all");
  const [sourcePriority, setSourcePriority] = useState<"all" | SourcePriority>("all");
  const [quickFilter, setQuickFilter] = useState<"all" | "missing_solution" | "unclassified">("all");
  const [includeStaging, setIncludeStaging] = useState(false);
  const [search, setSearch] = useState("");
  const [sortBy, setSortBy] = useState<
    "question_type" | "priority" | "difficulty" | "accuracy" | "created_at"
  >("question_type");

  // 选中与抽屉/弹窗/原地练习模式
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [selectingAllFiltered, setSelectingAllFiltered] = useState(false);
  const [detailProblemId, setDetailProblemId] = useState<string | null>(null);
  const [pullOpen, setPullOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [unifiedImportOpen, setUnifiedImportOpen] = useState(false);
  const [unifiedImportJobId, setUnifiedImportJobId] = useState<string | null>(null);
  const [practiceSetupOpen, setPracticeSetupOpen] = useState(false);

  const handleDetectImportJob = useCallback((jobId: string) => {
    setUnifiedImportJobId(jobId);
    setUnifiedImportOpen(true);
  }, []);

  const clearImportJobQueryParam = useCallback(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    if (!params.has("importJob")) return;
    params.delete("importJob");
    const qs = params.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [pathname, router]);

  useEffect(() => {
    if (isGuest) return;
    const onOpenImportJob = (e: Event) => {
      const detail = (e as CustomEvent<OpenImportJobEventDetail>).detail;
      if (detail?.courseId === courseId && detail.jobId) {
        setUnifiedImportJobId(detail.jobId);
        setUnifiedImportOpen(true);
      }
    };
    window.addEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
    return () => window.removeEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
  }, [courseId, isGuest]);
  const [practiceItems, setPracticeItems] = useState<QuestionBankItem[] | null>(null);

  useEffect(() => {
    void fetchContentTree(courseId);
  }, [courseId, fetchContentTree]);

  const loadMeta = useCallback(async () => {
    try {
      const [sumRes, conceptRes, labelRes] = await Promise.all([
        getQuestionBankSummary(courseId),
        listCourseConcepts(courseId).catch(() => ({ concepts: [] as CourseConceptItem[] })),
        listSourceLabels(courseId).catch(() => ({ course_id: courseId, labels: [] as SourceLabelItem[] })),
      ]);
      setSummary(sumRes);
      setConcepts(conceptRes.concepts ?? []);
      setSourceLabels(labelRes.labels ?? []);
    } catch {
      // ignore
    }
  }, [courseId]);

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listQuestionBank(courseId, {
        contentNodeId: chapterId || undefined,
        includeDescendants: true,
        concept: conceptFilter || undefined,
        questionType: questionType === "all" ? undefined : questionType,
        difficultyLayer: difficulty === "all" ? undefined : Number(difficulty),
        sourcePriority,
        sourceLabel: sourceLabelFilter || undefined,
        unclassifiedOnly: quickFilter === "unclassified",
        missingSolutionOnly: quickFilter === "missing_solution",
        includeStaging,
        q: search.trim() || undefined,
        sortBy,
        limit: 100,
        offset: 0,
      });
      let nextItems = isGuest ? overlayGuestBankItems(courseId, res.items) : res.items;
      if (isGuest && sortBy === "accuracy") {
        nextItems = [...nextItems].sort((a, b) => {
          const aNull = a.accuracy === null ? 1 : 0;
          const bNull = b.accuracy === null ? 1 : 0;
          if (aNull !== bNull) return aNull - bNull;
          const aAcc = a.accuracy ?? 2;
          const bAcc = b.accuracy ?? 2;
          if (aAcc !== bAcc) return aAcc - bAcc;
          return a.id.localeCompare(b.id);
        });
      }
      setItems(nextItems);
      setTotal(res.total);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [
    courseId,
    chapterId,
    conceptFilter,
    questionType,
    difficulty,
    sourcePriority,
    sourceLabelFilter,
    quickFilter,
    includeStaging,
    search,
    sortBy,
    isGuest,
    t,
  ]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta]);

  useEffect(() => {
    setSelectedIds(new Set());
    void loadList();
  }, [loadList]);

  const refreshAll = useCallback(() => {
    setSelectedIds(new Set());
    void loadMeta();
    void loadList();
  }, [loadMeta, loadList]);

  const handleBatchCompleteSolutions = async () => {
    setActing(true);
    try {
      const res = await batchCompleteCourseSolutions(courseId, { onlyImported: true });
      toast.success(
        t("bank.actions.solutionsDone")
          .replace("{updated}", String(res.updated_problems))
          .replace("{answers}", String(res.filled_answers))
          .replace("{explanations}", String(res.filled_explanations)),
      );
      refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.actions.failed"));
    } finally {
      setActing(false);
    }
  };

  const handleAlignConcepts = async () => {
    setActing(true);
    try {
      const res = await alignQuestionBankConcepts(courseId);
      toast.success(
        t("bank.actions.alignDone")
          .replace("{aligned}", String(res.aligned ?? 0))
          .replace("{unmatched}", String(res.unmatched ?? 0)),
      );
      refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.actions.failed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchArchive = async () => {
    if (selectedIds.size === 0) return;
    setActing(true);
    try {
      const ids = [...selectedIds];
      let totalArchived = 0;
      // 后端单次 batch-archive 上限 200，超过时自动分批提交
      for (let i = 0; i < ids.length; i += 200) {
        const res = await batchArchiveProblems(ids.slice(i, i + 200));
        totalArchived += res.archived_count;
      }
      toast.success(
        t("bank.actions.archivedDone").replace("{count}", String(totalArchived)),
      );
      refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.actions.failed"));
    } finally {
      setActing(false);
    }
  };

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allLoadedSelected =
    items.length > 0 && items.every((item) => selectedIds.has(item.id));
  const someLoadedSelected =
    items.some((item) => selectedIds.has(item.id)) && !allLoadedSelected;

  const handleToggleSelectLoaded = () => {
    if (allLoadedSelected) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(items.map((item) => item.id)));
    }
  };

  const handleSelectAllFiltered = async () => {
    if (total <= items.length) {
      setSelectedIds(new Set(items.map((item) => item.id)));
      return;
    }
    setSelectingAllFiltered(true);
    try {
      const collected = new Set<string>(items.map((item) => item.id));
      let offset = items.length;
      while (offset < total) {
        const res = await listQuestionBank(courseId, {
          contentNodeId: chapterId || undefined,
          includeDescendants: true,
          concept: conceptFilter || undefined,
          questionType: questionType === "all" ? undefined : questionType,
          difficultyLayer: difficulty === "all" ? undefined : Number(difficulty),
          sourcePriority,
          sourceLabel: sourceLabelFilter || undefined,
          unclassifiedOnly: quickFilter === "unclassified",
          missingSolutionOnly: quickFilter === "missing_solution",
          includeStaging,
          q: search.trim() || undefined,
          sortBy,
          limit: 200,
          offset,
        });
        if (!res.items.length) break;
        for (const item of res.items) {
          collected.add(item.id);
        }
        offset += res.items.length;
      }
      setSelectedIds(collected);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.loadFailed"));
    } finally {
      setSelectingAllFiltered(false);
    }
  };

  const chapterOptions = useMemo(() => flattenTree(contentTree), [contentTree]);

  const practiceInitialFilters = useMemo(
    () => ({
      chapterId,
      conceptFilter,
      questionType,
      difficulty,
      sourcePriority,
      sourceLabelFilter,
      includeStaging,
      search,
    }),
    [
      chapterId,
      conceptFilter,
      questionType,
      difficulty,
      sourcePriority,
      sourceLabelFilter,
      includeStaging,
      search,
    ],
  );

  if (practiceItems !== null) {
    return (
      <>
        <BankPracticeRunner
          courseId={courseId}
          items={practiceItems}
          isGuest={isGuest}
          aiActionsEnabled={!isGuest && aiActionsEnabled}
          onExit={() => {
            setPracticeItems(null);
            refreshAll();
          }}
          onReconfigure={() => {
            setPracticeItems(null);
            setPracticeSetupOpen(true);
            refreshAll();
          }}
        />
        <BankPracticeSetupDialog
          open={practiceSetupOpen}
          courseId={courseId}
          isGuest={isGuest}
          summary={summary}
          chapters={chapterOptions}
          concepts={concepts}
          sourceLabels={sourceLabels}
          selectedIds={selectedIds}
          initialFilters={practiceInitialFilters}
          onClose={() => setPracticeSetupOpen(false)}
          onStartPractice={(picked) => setPracticeItems(picked)}
        />
      </>
    );
  }

  return (
    <div className="space-y-4" data-testid="question-bank-workspace">
      {isGuest && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 px-3.5 py-2 text-xs text-muted-foreground">
          {t("bank.guestLocalNotice")}
        </div>
      )}
      {/* 顶部概览卡片 */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <div className="rounded-2xl border border-border bg-card p-4 card-shadow">
          <span className="text-xs text-muted-foreground flex items-center gap-1.5">
            <Database className="size-3.5 text-brand" />
            {t("bank.kpi.inBank")}
          </span>
          <p className="mt-1 text-2xl font-semibold tabular-nums">
            {summary?.total_in_bank ?? 0}
          </p>
        </div>
        <div className="rounded-2xl border border-border bg-card p-4 card-shadow">
          <span className="text-xs text-muted-foreground">{t("bank.kpi.unclassified")}</span>
          <p className="mt-1 text-2xl font-semibold tabular-nums text-amber-600 dark:text-amber-400">
            {summary?.unclassified_count ?? 0}
          </p>
        </div>
        <div className="rounded-2xl border border-border bg-card p-4 card-shadow">
          <span className="text-xs text-muted-foreground">{t("bank.kpi.missingSolutions")}</span>
          <p className="mt-1 text-2xl font-semibold tabular-nums text-orange-600 dark:text-orange-400">
            {summary?.missing_solution_count ?? 0}
          </p>
        </div>
        <div className="rounded-2xl border border-border bg-card p-4 card-shadow">
          <span className="text-xs text-muted-foreground">{t("bank.kpi.stagingAi")}</span>
          <p className="mt-1 text-2xl font-semibold tabular-nums text-muted-foreground">
            {summary?.staging_ai_count ?? 0}
          </p>
        </div>
      </div>

      {/* 批量维护与 D16 取题工具条 */}
      <div className="rounded-2xl border border-border bg-card p-4 card-shadow space-y-3">
        <div className="flex flex-wrap items-center gap-2 justify-between">
          {!isGuest ? (
            <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={acting}
              onClick={() => setPracticeSetupOpen(true)}
              data-testid="bank-practice-mode-btn"
              className="inline-flex items-center gap-1.5 rounded-full bg-brand px-3.5 py-1.5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
            >
              <Play className="size-3.5" />
              {selectedIds.size > 0
                ? t("bank.practice.modeBtnSelected").replace("{count}", String(selectedIds.size))
                : t("bank.practice.modeBtn")}
            </button>
            <button
              type="button"
              disabled={acting}
              onClick={() => {
                setUnifiedImportJobId(null);
                setUnifiedImportOpen(true);
              }}
              data-testid="bank-unified-import-btn"
              className="inline-flex items-center gap-1.5 rounded-full border border-brand/40 bg-brand/5 px-3.5 py-1.5 text-xs font-medium text-brand hover:bg-brand/10 disabled:opacity-40"
            >
              <Layers className="size-3.5" />
              {t("importCenter.openBtn")}
            </button>
            <button
              type="button"
              disabled={acting}
              onClick={() => setImportOpen(true)}
              data-testid="bank-import-btn"
              className="inline-flex items-center gap-1.5 rounded-full border border-border px-3.5 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-40"
            >
              <Upload className="size-3.5" />
              {t("quiz.import.action")}
            </button>
            <button
              type="button"
              disabled={acting || concepts.length === 0}
              onClick={() => setPullOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-full border border-border px-3.5 py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-40"
            >
              <Layers className="size-3.5" />
              {t("bank.actions.pullForConcept")}
            </button>
            <button
              type="button"
              disabled={acting}
              onClick={() => void handleBatchCompleteSolutions()}
              className="inline-flex items-center gap-1.5 rounded-full border border-border px-3 py-1.5 text-xs hover:bg-muted disabled:opacity-40"
            >
              <Wand2 className="size-3.5" />
              {t("bank.actions.completeSolutions")}
            </button>
            <button
              type="button"
              disabled={acting}
              onClick={() => void handleAlignConcepts()}
              className="inline-flex items-center gap-1.5 rounded-full border border-border px-3 py-1.5 text-xs hover:bg-muted disabled:opacity-40"
            >
              <Tag className="size-3.5" />
              {t("bank.actions.alignConcepts")}
            </button>
            {selectedIds.size > 0 && (
              <button
                type="button"
                disabled={acting}
                onClick={() => void handleBatchArchive()}
                className="inline-flex items-center gap-1.5 rounded-full border border-destructive/40 px-3 py-1.5 text-xs text-destructive hover:bg-destructive/10"
              >
                <Trash2 className="size-3.5" />
                {t("bank.actions.archiveSelected").replace("{count}", String(selectedIds.size))}
              </button>
            )}
          </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={acting}
                onClick={() => setPracticeSetupOpen(true)}
                data-testid="bank-practice-mode-btn"
                className="inline-flex items-center gap-1.5 rounded-full bg-brand px-3.5 py-1.5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
              >
                <Play className="size-3.5" />
                {t("bank.practice.modeBtn")}
              </button>
              <span className="text-xs text-muted-foreground">{t("guest.readOnlyHint")}</span>
            </div>
          )}

          <button
            type="button"
            onClick={refreshAll}
            className="inline-flex items-center gap-1 rounded-full border border-border px-3 py-1.5 text-xs text-muted-foreground hover:bg-muted"
          >
            <RefreshCw className="size-3.5" />
            {t("today.refresh")}
          </button>
        </div>

        {/* 多条件组合筛选栏 */}
        <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6 text-xs pt-2 border-t border-border/60">
          <select
            value={chapterId}
            onChange={(e) => setChapterId(e.target.value)}
            aria-label={t("bank.filter.chapter")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="">{t("concepts.allChapters")}</option>
            {chapterOptions.map((ch) => (
              <option key={ch.id} value={ch.id}>
                {ch.label}
              </option>
            ))}
          </select>

          <select
            value={conceptFilter}
            onChange={(e) => setConceptFilter(e.target.value)}
            aria-label={t("bank.filter.concept")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="">{t("bank.filter.allConcepts")}</option>
            {concepts.map((c) => (
              <option key={c.id} value={c.name}>
                {c.name}
              </option>
            ))}
          </select>

          <select
            value={questionType}
            onChange={(e) => setQuestionType(e.target.value)}
            aria-label={t("bank.filter.type")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="all">{t("bank.filter.allTypes")}</option>
            {["mc", "select_all", "tf", "fill_blank", "short_answer", "matching", "calculation", "coding", "free_response"].map(
              (qt) => (
                <option key={qt} value={qt}>
                  {getQuestionTypeLabel(qt, t)}
                </option>
              ),
            )}
          </select>

          <select
            value={difficulty}
            onChange={(e) => setDifficulty(e.target.value)}
            aria-label={t("bank.filter.difficulty")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="all">{t("bank.filter.allDifficulties")}</option>
            <option value="1">{t("bank.difficulty.1")}</option>
            <option value="2">{t("bank.difficulty.2")}</option>
            <option value="3">{t("bank.difficulty.3")}</option>
          </select>

          <select
            value={sourcePriority}
            onChange={(e) => setSourcePriority(e.target.value as "all" | SourcePriority)}
            aria-label={t("bank.filter.priority")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="all">{t("bank.filter.allPriorities")}</option>
            {(["past_exam", "predicted", "mock", "exercise", "ai_generated"] as SourcePriority[]).map(
              (p) => (
                <option key={p} value={p}>
                  {t(`bank.priority.${p}`)}
                </option>
              ),
            )}
          </select>

          <SourceLabelCombobox
            courseId={courseId}
            labels={sourceLabels}
            value={sourceLabelFilter}
            onChange={setSourceLabelFilter}
            onLabelsUpdated={setSourceLabels}
            allowCreate={!isGuest}
            emptyOptionLabel={t("bank.filter.allSourceLabels")}
            placeholder={t("bank.filter.allSourceLabels")}
            className="min-w-[160px]"
          />

          <select
            value={sortBy}
            onChange={(e) =>
              setSortBy(
                e.target.value as
                  | "question_type"
                  | "priority"
                  | "difficulty"
                  | "accuracy"
                  | "created_at",
              )
            }
            aria-label={t("bank.filter.sortBy")}
            className="rounded-xl border border-border bg-background px-2.5 py-1.5"
          >
            <option value="question_type">{t("bank.sort.questionType")}</option>
            <option value="priority">{t("bank.sort.priority")}</option>
            <option value="difficulty">{t("bank.sort.difficulty")}</option>
            <option value="accuracy">{t("bank.sort.accuracy")}</option>
            <option value="created_at">{t("bank.sort.newest")}</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center gap-3 text-xs">
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t("bank.filter.searchPlaceholder")}
            className="flex-1 min-w-[200px] rounded-xl border border-border bg-background px-3 py-1.5"
          />

          <div className="inline-flex rounded-xl border border-border bg-muted/40 p-0.5">
            {(
              [
                ["all", "bank.quick.all"],
                ["unclassified", "bank.quick.unclassified"],
                ["missing_solution", "bank.quick.missingSolution"],
              ] as const
            ).map(([key, labelKey]) => (
              <button
                key={key}
                type="button"
                onClick={() => setQuickFilter(key)}
                className={`rounded-lg px-2.5 py-1 text-[11px] transition-colors ${
                  quickFilter === key
                    ? "bg-background font-medium text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                {t(labelKey)}
              </button>
            ))}
          </div>

          <label className="inline-flex items-center gap-1.5 cursor-pointer select-none text-muted-foreground">
            <input
              type="checkbox"
              checked={includeStaging}
              onChange={(e) => setIncludeStaging(e.target.checked)}
            />
            <span>{t("bank.filter.includeStaging")}</span>
          </label>
        </div>
      </div>

      {/* 题目列表 */}
      <div className="rounded-2xl border border-border bg-card card-shadow overflow-hidden">
        <div className="border-b border-border/60 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <div className="flex flex-wrap items-center gap-3">
            {items.length > 0 ? (
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none text-foreground font-medium">
                <input
                  type="checkbox"
                  checked={allLoadedSelected}
                  ref={(el) => {
                    if (el) el.indeterminate = someLoadedSelected;
                  }}
                  onChange={handleToggleSelectLoaded}
                  data-testid="bank-select-all-checkbox"
                />
                <span>
                  {total > items.length
                    ? t("bank.list.selectPage").replace("{count}", String(items.length))
                    : t("bank.list.selectAll")}
                </span>
              </label>
            ) : null}

            <span>
              {t("bank.list.count").replace("{count}", String(total))}
            </span>

            {selectedIds.size > 0 ? (
              <span className="text-brand font-medium" data-testid="bank-selected-count">
                {t("bank.list.selectedCount").replace("{count}", String(selectedIds.size))}
              </span>
            ) : null}

            {total > items.length && selectedIds.size < total ? (
              <button
                type="button"
                disabled={selectingAllFiltered || acting}
                onClick={() => void handleSelectAllFiltered()}
                data-testid="bank-select-all-filtered-btn"
                className="text-brand hover:underline disabled:opacity-50"
              >
                {selectingAllFiltered
                  ? t("bank.list.selectingAllFiltered")
                  : t("bank.list.selectAllFiltered").replace("{count}", String(total))}
              </button>
            ) : null}

            {selectedIds.size > 0 ? (
              <button
                type="button"
                disabled={acting}
                onClick={() => setSelectedIds(new Set())}
                className="text-muted-foreground hover:text-foreground hover:underline"
              >
                {t("bank.list.clearSelection")}
              </button>
            ) : null}
          </div>

          <span className="inline-flex items-center gap-1">
            <Sparkles className="size-3 text-brand" />
            {t("bank.list.hiddenAnswerNotice")}
          </span>
        </div>

        {loading ? (
          <div className="py-12 text-center text-xs text-muted-foreground">{t("today.loading")}</div>
        ) : items.length === 0 ? (
          <div className="py-12 text-center text-xs text-muted-foreground">{t("bank.list.empty")}</div>
        ) : (
          <ul className="divide-y divide-border/60">
            {items.map((item) => {
              const accText =
                item.accuracy == null
                  ? t("today.noEvidence")
                  : `${Math.round(item.accuracy * 100)}%`;
              return (
                <li
                  key={item.id}
                  className="px-4 py-3 flex items-start gap-3 hover:bg-muted/30 transition-colors"
                >
                  <input
                    type="checkbox"
                    checked={selectedIds.has(item.id)}
                    onChange={() => toggleSelect(item.id)}
                    aria-label={item.question.slice(0, 40)}
                    className="mt-1 shrink-0"
                  />

                  <button
                    type="button"
                    onClick={() => {
                      if (isGuest && isProblemInGuestActiveExam(courseId, item.id)) {
                        toast.warning(t("bank.guestActiveExamBlocked"));
                        return;
                      }
                      setDetailProblemId(item.id);
                    }}
                    className="min-w-0 flex-1 text-left space-y-1.5"
                  >
                    <MarkdownRenderer
                      content={item.question}
                      inline
                      className="text-sm font-medium text-foreground line-clamp-2"
                    />
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      <span
                        className={`rounded-full px-2 py-0.5 font-medium ${PRIORITY_BADGE_STYLE[item.source_priority]}`}
                      >
                        {t(`bank.priority.${item.source_priority}`)}
                      </span>
                      <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
                        {getQuestionTypeLabel(item.question_type, t)}
                      </span>
                      <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
                        L{item.difficulty_layer}
                      </span>
                      {!item.is_daily_eligible && (
                        <span className="rounded-full bg-red-50 dark:bg-red-900/20 px-2 py-0.5 text-red-600 dark:text-red-400">
                          {t("bank.badge.examOnly")}
                        </span>
                      )}
                      {item.bank_status === "staging" && (
                        <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
                          {t("bank.badge.staging")}
                        </span>
                      )}
                      {item.knowledge_points.map((kp) => (
                        <span
                          key={kp}
                          className="rounded-full bg-brand/10 px-2 py-0.5 text-brand"
                        >
                          {kp}
                        </span>
                      ))}
                      {item.chapter_title && (
                        <span className="text-muted-foreground truncate max-w-[180px]">
                          · {item.chapter_title}
                        </span>
                      )}
                    </div>
                  </button>

                  <div className="shrink-0 text-right text-[11px] tabular-nums space-y-1">
                    <div className="font-medium text-foreground">
                      {item.total_attempts > 0
                        ? `${item.correct_attempts}/${item.total_attempts} (${accText})`
                        : accText}
                    </div>
                    <div className="flex items-center justify-end gap-1 text-muted-foreground">
                      {item.has_answer && item.has_explanation ? (
                        <span className="inline-flex items-center gap-0.5 text-emerald-600 dark:text-emerald-400">
                          <CheckCircle2 className="size-3" />
                          {t("bank.badge.complete")}
                        </span>
                      ) : (
                        <span className="text-orange-600 dark:text-orange-400">
                          {t("bank.badge.missingSolution")}
                        </span>
                      )}
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      <BankDetailDrawer
        courseId={courseId}
        problemId={detailProblemId}
        chapters={contentTree}
        sourceLabels={sourceLabels}
        readOnly={isGuest}
        onSourceLabelsUpdated={setSourceLabels}
        onClose={() => setDetailProblemId(null)}
        onUpdated={refreshAll}
      />

      {!isGuest && (
        <>
          <ConceptPullDialog
            open={pullOpen}
            courseId={courseId}
            concepts={concepts}
            difficultyStructure={summary?.difficulty_structure ?? { "1": 5, "2": 3, "3": 2 }}
            onClose={() => setPullOpen(false)}
            onStructureSaved={(next) =>
              setSummary((prev) => (prev ? { ...prev, difficulty_structure: next } : prev))
            }
            onPulled={refreshAll}
          />
          <QuizImportDialog
            open={importOpen}
            courseId={courseId}
            contentNodeId={chapterId || undefined}
            onOpenChange={setImportOpen}
            onImported={refreshAll}
          />
          <Suspense fallback={null}>
            <ImportJobParamSync onDetectJobId={handleDetectImportJob} />
          </Suspense>
          <UnifiedImportDialog
            open={unifiedImportOpen}
            courseId={courseId}
            initialJobId={unifiedImportJobId}
            aiActionsEnabled={aiActionsEnabled}
            onOpenChange={(next) => {
              setUnifiedImportOpen(next);
              if (!next) {
                setUnifiedImportJobId(null);
                clearImportJobQueryParam();
              }
            }}
            onApplied={async () => {
              await fetchContentTree(courseId);
              await refreshAll();
            }}
          />
        </>
      )}

      <BankPracticeSetupDialog
        open={practiceSetupOpen}
        courseId={courseId}
        isGuest={isGuest}
        summary={summary}
        chapters={chapterOptions}
        concepts={concepts}
        sourceLabels={sourceLabels}
        selectedIds={selectedIds}
        initialFilters={practiceInitialFilters}
        onClose={() => setPracticeSetupOpen(false)}
        onStartPractice={(picked) => setPracticeItems(picked)}
      />
    </div>
  );
}

export default function QuestionBankPage() {
  const t = useT();
  return (
    <CourseSubpageShell fallbackTitle={t("nav.questionBank")} logTag="QuestionBank">
      {({ courseId, isGuest, aiActionsEnabled }) => (
        <QuestionBankWorkspace
          courseId={courseId}
          isGuest={isGuest}
          aiActionsEnabled={aiActionsEnabled}
        />
      )}
    </CourseSubpageShell>
  );
}
