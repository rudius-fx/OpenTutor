"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import {
  FolderSync,
  Layers,
  Library,
  Sparkles,
  Upload,
  Wand2,
} from "lucide-react";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import {
  alignQuestionBankConcepts,
  batchArchiveProblems,
  batchCompleteCourseSolutions,
  auditCourseSolutions,
  applyCourseSolutionFixes,
  batchUpdateQuestionBankProblems,
  buildQuestionBankPracticeSet,
  getQuestionBankSummary,
  listCourseConcepts,
  listCourseProblemSets,
  listQuestionBank,
  listSourceLabels,
  reconcileCourseChapters,
  setCoursePaperShieldPreference,
  setCourseProblemsVisibility,
  setProblemSetPaperShieldPreference,
  type ContentNode,
  type CourseConceptItem,
  type MountedProblemSetItem,
  type QuestionBankItem,
  type QuestionBankSummary,
  type ShieldedPaperSummary,
  type SourceLabelItem,
} from "@/lib/api";
import { ProblemBankCore } from "@/components/problem-bank/problem-bank-core";
import type { ProblemBankAdapter } from "@/components/problem-bank/types";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import {
  OPEN_IMPORT_JOB_EVENT,
  type OpenImportJobEventDetail,
} from "@/components/shell/task-center-drawer";
import { EMPTY_CONTENT_TREE, useCourseStore } from "@/store/course";
import { useT } from "@/lib/i18n-context";
import {
  getGuestShieldQueryParams,
  overlayGuestBankItems,
  setGuestPaperShieldOverride,
} from "@/lib/guest-local-store";
const BankPracticeRunner = dynamic(
  () => import("./_components/bank-practice-runner").then((m) => m.BankPracticeRunner),
  { ssr: false },
);
const ConceptPullDialog = dynamic(
  () => import("./_components/concept-pull-dialog").then((m) => m.ConceptPullDialog),
  { ssr: false },
);
const MountedSetsDrawer = dynamic(
  () => import("./_components/mounted-sets-drawer").then((m) => m.MountedSetsDrawer),
  { ssr: false },
);
const SectionMappingModal = dynamic(
  () => import("./_components/section-mapping-modal").then((m) => m.SectionMappingModal),
  { ssr: false },
);
const UnifiedImportDialog = dynamic(
  () =>
    import("@/components/import-center/unified-import-dialog").then(
      (m) => m.UnifiedImportDialog,
    ),
  { ssr: false },
);

const UNASSIGNED_CHAPTER_SENTINEL = "__unassigned__";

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

function flattenChapters(
  nodes: ContentNode[],
  depth = 0,
): Array<{ id: string; label: string }> {
  const out: Array<{ id: string; label: string }> = [];
  for (const node of nodes) {
    out.push({ id: node.id, label: `${"— ".repeat(depth)}${node.title}` });
    if (node.children?.length) {
      out.push(...flattenChapters(node.children, depth + 1));
    }
  }
  return out;
}

function QuestionBankWorkspace({
  courseId,
  isGuest,
  canEditCourse,
  aiActionsEnabled,
}: {
  courseId: string;
  isGuest: boolean;
  canEditCourse: boolean;
  aiActionsEnabled: boolean;
}) {
  const t = useT();
  const router = useRouter();
  const pathname = usePathname();
  const contentTree = useCourseStore((s) => s.contentTrees[courseId] ?? EMPTY_CONTENT_TREE);
  const fetchContentTree = useCourseStore((s) => s.fetchContentTree);

  const [summary, setSummary] = useState<QuestionBankSummary | null>(null);
  const [concepts, setConcepts] = useState<CourseConceptItem[]>([]);
  const [sourceLabels, setSourceLabels] = useState<SourceLabelItem[]>([]);
  const [mountedSets, setMountedSets] = useState<MountedProblemSetItem[]>([]);
  const [reloadSignal, setReloadSignal] = useState(0);
  const [acting, setActing] = useState(false);

  // 课程外壳专属弹窗与刷题状态
  const [practiceItems, setPracticeItems] = useState<QuestionBankItem[] | null>(null);
  const [mountedDrawerOpen, setMountedDrawerOpen] = useState(false);
  const [mappingSet, setMappingSet] = useState<MountedProblemSetItem | null>(null);
  const [pullOpen, setPullOpen] = useState(false);
  const [unifiedImportOpen, setUnifiedImportOpen] = useState(false);
  const [unifiedImportJobId, setUnifiedImportJobId] = useState<string | null>(null);
  const [activeChapterForImport, setActiveChapterForImport] = useState<string | undefined>(undefined);

  const relevantPaperIdsRef = useRef<string[]>([]);
  relevantPaperIdsRef.current = Array.from(
    new Set(
      mountedSets.flatMap((ms) =>
        (ms.sections ?? [])
          .filter((sec) => sec.section_type === "paper")
          .map((sec) => sec.id),
      ),
    ),
  );

  const chapterOptions = useMemo(() => flattenChapters(contentTree), [contentTree]);

  useEffect(() => {
    void fetchContentTree(courseId);
  }, [courseId, fetchContentTree]);

  const loadMeta = useCallback(async () => {
    try {
      const [sumRes, conceptRes, labelRes, mountedRes] = await Promise.all([
        getQuestionBankSummary(courseId),
        listCourseConcepts(courseId).catch(() => ({ concepts: [] as CourseConceptItem[] })),
        listSourceLabels(courseId).catch(() => ({
          course_id: courseId,
          labels: [] as SourceLabelItem[],
        })),
        listCourseProblemSets(courseId).catch(() => [] as MountedProblemSetItem[]),
      ]);
      setSummary(sumRes);
      setConcepts(conceptRes.concepts ?? []);
      setSourceLabels(labelRes.labels ?? []);
      setMountedSets(mountedRes ?? []);
    } catch {
      // ignore
    }
  }, [courseId]);

  useEffect(() => {
    void loadMeta();
  }, [loadMeta, reloadSignal]);

  const refreshAll = useCallback(() => {
    setReloadSignal((n) => n + 1);
  }, []);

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
    if (!canEditCourse) return;
    const onOpenImportJob = (e: Event) => {
      const detail = (e as CustomEvent<OpenImportJobEventDetail>).detail;
      if (detail?.courseId === courseId && detail.jobId) {
        setUnifiedImportJobId(detail.jobId);
        setUnifiedImportOpen(true);
      }
    };
    window.addEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
    return () => window.removeEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
  }, [courseId, canEditCourse]);

  // ── 课程外壳专属批量维护动作 ──
  const handleReconcileAllChapters = useCallback(async () => {
    if (!canEditCourse || acting) return;
    setActing(true);
    try {
      const res = await reconcileCourseChapters(courseId, {
        mode: "unassigned_only",
        useLlm: aiActionsEnabled,
      });
      toast.success(
        t("bank.toast.reconcileDone")
          .replace("{assigned}", String(res.problems_assigned))
          .replace("{remaining}", String(res.problems_still_unassigned)),
      );
      refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  }, [acting, aiActionsEnabled, canEditCourse, courseId, refreshAll, t]);

  const handleAlignConcepts = useCallback(async () => {
    if (!canEditCourse || acting) return;
    setActing(true);
    try {
      const res = await alignQuestionBankConcepts(courseId);
      toast.success(
        t("bank.toast.alignedDone").replace("{updated}", String(res.aligned ?? 0)),
      );
      refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  }, [acting, canEditCourse, courseId, refreshAll, t]);

  // ── 唯一核心控件适配器（CourseBankAdapter） ──
  const courseBankAdapter = useMemo<ProblemBankAdapter>(
    () => ({
      mode: "course",
      scopeKey: courseId,
      courseId,
      isGuest,
      canEdit: canEditCourse,
      aiActionsEnabled,
      courseChapters: contentTree,
      sourceLabels,
      knowledgePoints: concepts.map((c) => c.name),
      statusSummary: summary
        ? {
            totalInBank: summary.total_in_bank,
            unclassifiedCount: summary.unclassified_count,
            missingSolutionCount: summary.missing_solution_count,
            stagingAiCount: summary.staging_ai_count,
          }
        : null,
      loadProblems: async (filters, pagination) => {
        const effCh =
          filters.chapterId && filters.chapterId !== UNASSIGNED_CHAPTER_SENTINEL
            ? filters.chapterId
            : undefined;
        setActiveChapterForImport(effCh);
        const guestShield = isGuest
          ? getGuestShieldQueryParams(courseId, relevantPaperIdsRef.current)
          : undefined;
        const res = await listQuestionBank(courseId, {
          contentNodeId: effCh,
          includeDescendants: true,
          unassignedChapterOnly: filters.chapterId === UNASSIGNED_CHAPTER_SENTINEL,
          problemSetId: filters.problemSetId || undefined,
          includeHidden: filters.hiddenFilter !== "active",
          hiddenOnly: filters.hiddenFilter === "only",
          concept: filters.concept || undefined,
          questionType: filters.questionType === "all" ? undefined : filters.questionType,
          difficultyLayer: filters.difficulty === "all" ? undefined : Number(filters.difficulty),
          sourcePriority: filters.sourcePriority,
          sourceLabel: filters.sourceLabel.trim() || undefined,
          unclassifiedOnly: filters.unclassifiedOnly,
          missingSolutionOnly: filters.missingSolutionOnly,
          includeStaging: filters.includeStaging,
          includeExamProtected: filters.includeExamProtected || undefined,
          unlockedPaperIds: guestShield?.unlockedPaperIds,
          lockedPaperIds: guestShield?.lockedPaperIds,
          q: filters.q.trim() || undefined,
          sortBy: filters.sortBy === "order_index" ? "question_type" : filters.sortBy,
          limit: pagination.limit,
          offset: pagination.offset,
          signal: pagination.signal,
        });
        const nextItems = isGuest ? overlayGuestBankItems(courseId, res.items) : res.items;
        return {
          total: res.total,
          items: nextItems,
          examProtectedHiddenCount: res.exam_protected_hidden_count ?? 0,
          shieldedPapers: res.shielded_papers ?? [],
        };
      },
      buildPracticeSet: async ({
        filters,
        problemIds,
        limit,
        order,
        attemptStatusOverride,
        includeExamProtected,
      }) => {
        const effCh =
          filters.chapterId && filters.chapterId !== UNASSIGNED_CHAPTER_SENTINEL
            ? filters.chapterId
            : undefined;
        const guestShield = isGuest
          ? getGuestShieldQueryParams(courseId, relevantPaperIdsRef.current)
          : undefined;
        return buildQuestionBankPracticeSet(courseId, {
          content_node_ids: effCh ? [effCh] : undefined,
          include_descendants: true,
          concepts: filters.concept ? [filters.concept] : undefined,
          question_types: filters.questionType === "all" ? undefined : [filters.questionType],
          difficulty_layers:
            filters.difficulty === "all"
              ? undefined
              : [Number(filters.difficulty) as 1 | 2 | 3],
          source_priorities:
            filters.sourcePriority === "all" ? undefined : [filters.sourcePriority],
          source_labels: filters.sourceLabel.trim() ? [filters.sourceLabel.trim()] : undefined,
          problem_ids: problemIds,
          attempt_status: attemptStatusOverride ?? filters.attemptStatus,
          include_staging: filters.includeStaging,
          include_exam_protected: includeExamProtected,
          unlocked_paper_ids: guestShield?.unlockedPaperIds,
          locked_paper_ids: guestShield?.lockedPaperIds,
          q: filters.q.trim() || undefined,
          order,
          limit,
        });
      },
      batchUpdate: async (problemIds, patch) => {
        const res = await batchUpdateQuestionBankProblems(courseId, {
          problem_ids: problemIds,
          content_node_id: patch.contentNodeId,
          clear_content_node: patch.clearContentNode,
          source_priority: patch.sourcePriority,
          source_label: patch.clearSourceLabel ? "" : patch.sourceLabel,
        });
        return { updated: res.updated_count };
      },
      batchDelete: async (problemIds) => {
        const res = await batchArchiveProblems(problemIds);
        return { deleted: res.archived_count ?? problemIds.length };
      },
      batchCompleteSolutions: async () => {
        const res = await batchCompleteCourseSolutions(courseId);
        return {
          updated: res.updated_problems,
          message: t("bank.toast.completeSolutionsDone")
            .replace("{updated}", String(res.updated_problems))
            .replace("{remaining}", String(res.remaining_missing)),
        };
      },
      auditSolutions: (problemIds) => auditCourseSolutions(courseId, problemIds),
      applySolutionFixes: (fixes) => applyCourseSolutionFixes(courseId, fixes),
      batchSetHidden: async (problemIds, isHidden) => {
        const res = await setCourseProblemsVisibility(courseId, problemIds, isHidden);
        return { updated: res.updated_count };
      },
      batchReconcileChapters: async (problemIds) => {
        // 分批每 60 题调用一次，防止单次超时
        let assigned = 0;
        let remaining = 0;
        for (let i = 0; i < problemIds.length; i += 60) {
          const chunk = problemIds.slice(i, i + 60);
          const res = await reconcileCourseChapters(courseId, {
            mode: "unassigned_only",
            useLlm: aiActionsEnabled,
            problemIds: chunk,
          });
          assigned += res.problems_assigned;
          remaining += res.problems_still_unassigned;
        }
        toast.success(
          t("bank.toast.reconcileDone")
            .replace("{assigned}", String(assigned))
            .replace("{remaining}", String(remaining)),
        );
      },
      onTogglePaperShield: async (paper: ShieldedPaperSummary, override) => {
        if (isGuest) {
          setGuestPaperShieldOverride(paper.paper_id, override);
          return;
        }
        if (paper.target_type === "section" && paper.problem_set_id) {
          await setProblemSetPaperShieldPreference(
            paper.problem_set_id,
            paper.paper_id,
            override,
          );
        } else {
          await setCoursePaperShieldPreference(paper.paper_id, override);
        }
      },
      onMutated: refreshAll,
      onStartPracticeSession: (res) => {
        setPracticeItems(res.items);
      },
      onOpenImport: () => setUnifiedImportOpen(true),
      onOpenMountedSets: () => setMountedDrawerOpen(true),
      extraHeaderActions: canEditCourse ? (
        <>
          <button
            type="button"
            disabled={acting}
            onClick={() => setMountedDrawerOpen(true)}
            data-testid="bank-mounted-sets-btn"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40"
          >
            <Library className="size-3 text-brand" />
            {t("courseMount.manageBtn").replace("{count}", String(mountedSets.length))}
          </button>
          <button
            type="button"
            disabled={acting}
            onClick={() => setUnifiedImportOpen(true)}
            data-testid="bank-unified-import-btn"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40"
          >
            <Upload className="size-3 text-brand" />
            {t("importCenter.openBtn")}
          </button>
          <button
            type="button"
            disabled={acting}
            onClick={() => setPullOpen(true)}
            data-testid="bank-pull-concept-btn"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40"
          >
            <Sparkles className="size-3 text-brand" />
            {t("bank.pull.openBtn")}
          </button>
          <button
            type="button"
            disabled={acting}
            onClick={() => void handleReconcileAllChapters()}
            data-testid="bank-reconcile-chapters-btn"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40"
          >
            <FolderSync className="size-3 text-brand" />
            {t("quiz.chapter.reconcileBtn")}
          </button>
          <button
            type="button"
            disabled={acting}
            onClick={() => void handleAlignConcepts()}
            data-testid="bank-align-concepts-btn"
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground hover:bg-muted disabled:opacity-40"
          >
            <Wand2 className="size-3 text-brand" />
            {t("bank.align.btn")}
          </button>
        </>
      ) : null,
      extraPrimaryFilters: (filters, patch) => (
        <>
          <select
            value={filters.chapterId}
            onChange={(e) => patch({ chapterId: e.target.value })}
            aria-label={t("bank.filter.chapter")}
            data-testid="bank-chapter-filter"
            className="h-8 rounded-lg border border-border bg-background px-2.5 text-xs max-w-[180px]"
          >
            <option value="">{t("concepts.allChapters")}</option>
            <option value={UNASSIGNED_CHAPTER_SENTINEL}>
              {t("quiz.chapter.unassignedFilter")}
            </option>
            {chapterOptions.map((ch) => (
              <option key={ch.id} value={ch.id}>
                {ch.label}
              </option>
            ))}
          </select>
          {mountedSets.length > 0 && (
            <select
              value={filters.problemSetId}
              onChange={(e) => patch({ problemSetId: e.target.value })}
              aria-label={t("bank.filter.problemSet")}
              data-testid="bank-problem-set-filter"
              className="h-8 rounded-lg border border-border bg-background px-2.5 text-xs max-w-[180px]"
            >
              <option value="">{t("bank.filter.allProblemSets")}</option>
              {mountedSets
                .filter((m) => !m.is_unavailable)
                .map((m) => (
                  <option key={m.problem_set_id} value={m.problem_set_id}>
                    {m.title || t("courseMount.untitledSet")} ({m.active_problem_count})
                  </option>
                ))}
            </select>
          )}
        </>
      ),
      extraSecondaryFilters: (filters, patch) => (
        <>
          <select
            value={filters.concept}
            onChange={(e) => patch({ concept: e.target.value })}
            aria-label={t("bank.filter.concept")}
            className="h-7 rounded-md border border-border bg-background px-2 text-xs max-w-[160px]"
          >
            <option value="">{t("bank.filter.allConcepts")}</option>
            {concepts.map((c) => (
              <option key={c.id} value={c.name}>
                {c.name}
              </option>
            ))}
          </select>

          <SourceLabelCombobox
            courseId={courseId}
            labels={sourceLabels}
            value={filters.sourceLabel}
            onChange={(val) => patch({ sourceLabel: val })}
            onLabelsUpdated={setSourceLabels}
            allowCreate={canEditCourse}
            ariaLabel={t("bank.sourceLabelTitle")}
            triggerTestId="bank-filter-label-combobox"
            emptyOptionLabel={t("bank.filter.allSourceLabels")}
            placeholder={t("bank.filter.allSourceLabels")}
            className="min-w-[150px]"
          />

          <select
            value={filters.hiddenFilter}
            onChange={(e) =>
              patch({ hiddenFilter: e.target.value as "active" | "include" | "only" })
            }
            aria-label={t("bank.filter.hiddenState")}
            data-testid="bank-hidden-filter"
            className="h-7 rounded-md border border-border bg-background px-2 text-xs"
          >
            <option value="active">{t("bank.filter.hiddenActive")}</option>
            <option value="include">
              {t("bank.filter.hiddenInclude").replace("{count}", String(summary?.hidden_count ?? 0))}
            </option>
            <option value="only">{t("bank.filter.hiddenOnly")}</option>
          </select>
        </>
      ),
    }),
    [
      acting,
      aiActionsEnabled,
      canEditCourse,
      chapterOptions,
      concepts,
      contentTree,
      courseId,
      handleAlignConcepts,
      handleReconcileAllChapters,
      isGuest,
      mountedSets,
      refreshAll,
      sourceLabels,
      summary,
      t,
    ],
  );

  // 原地题库刷题视图
  if (practiceItems) {
    return (
      <BankPracticeRunner
        courseId={courseId}
        items={practiceItems}
        isGuest={isGuest}
        aiActionsEnabled={aiActionsEnabled}
        onExit={() => {
          setPracticeItems(null);
          refreshAll();
        }}
        onReconfigure={() => {
          setPracticeItems(null);
        }}
      />
    );
  }

  return (
    <div className="space-y-4" data-testid="question-bank-workspace">
      <ProblemBankCore
        adapter={courseBankAdapter}
        reloadSignal={reloadSignal}
        showQuickStartStrip
        allowCreateProblem={canEditCourse}
        onForked={(newSetId, focusedNewProblemId) => {
          router.push(
            focusedNewProblemId
              ? `/sets/${newSetId}?focus=${encodeURIComponent(focusedNewProblemId)}&fromCourse=${encodeURIComponent(courseId)}`
              : `/sets/${newSetId}?fromCourse=${encodeURIComponent(courseId)}`,
          );
        }}
      />

      {canEditCourse && (
        <>
          {mountedDrawerOpen && (
            <MountedSetsDrawer
              open={mountedDrawerOpen}
              courseId={courseId}
              mountedSets={mountedSets}
              onClose={() => setMountedDrawerOpen(false)}
              onRefresh={async () => {
                await fetchContentTree(courseId);
                refreshAll();
              }}
              onOpenSectionMapping={(mounted) => {
                setMountedDrawerOpen(false);
                setMappingSet(mounted);
              }}
            />
          )}
          {mappingSet && (
            <SectionMappingModal
              open={Boolean(mappingSet)}
              courseId={courseId}
              mountedSet={mappingSet}
              contentTree={contentTree}
              onOpenChange={(open) => {
                if (!open) setMappingSet(null);
              }}
              onApplied={async () => {
                await fetchContentTree(courseId);
                refreshAll();
              }}
            />
          )}
          {pullOpen && (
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
          )}
          <Suspense fallback={null}>
            <ImportJobParamSync onDetectJobId={handleDetectImportJob} />
          </Suspense>
          {unifiedImportOpen && (
            <UnifiedImportDialog
              open={unifiedImportOpen}
              courseId={courseId}
              defaultContentNodeId={activeChapterForImport}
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
                refreshAll();
              }}
            />
          )}
        </>
      )}
    </div>
  );
}

export default function CourseQuestionBankPage() {
  const t = useT();
  return (
    <CourseSubpageShell fallbackTitle={t("nav.questionBank")} logTag="question-bank">
      {({ courseId, isGuest, canEditCourse, aiActionsEnabled }) => (
        <QuestionBankWorkspace
          courseId={courseId}
          isGuest={isGuest}
          canEditCourse={canEditCourse}
          aiActionsEnabled={aiActionsEnabled}
        />
      )}
    </CourseSubpageShell>
  );
}
