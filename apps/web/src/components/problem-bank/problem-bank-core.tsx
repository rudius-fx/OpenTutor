"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  FileText,
  Filter,
  FolderPlus,
  Lock,
  Play,
  Plus,
  Search,
  Shuffle,
  SlidersHorizontal,
  Sparkles,
  Upload,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT, useTF } from "@/lib/i18n-context";
import {
  filterAndOrderGuestPracticeItems,
  overlayGuestBankItems,
} from "@/lib/guest-local-store";
import { createRequestSequencer } from "@/lib/latest-request";
import { getQuestionTypeLabel, PRACTICE_QUESTION_TYPE_ORDER } from "@/lib/question-types";
import type {
  BankPracticeOrder,
  QuestionBankItem,
  ShieldedPaperSummary,
  SourcePriority,
} from "@/lib/api";
import { ExamShieldBanner } from "./exam-shield-banner";
import { ProblemBatchDock } from "./problem-batch-dock";
import type { ProblemBankAdapter, ProblemBankFilterState } from "./types";

const ProblemDetailDrawer = dynamic(
  () => import("./problem-detail-drawer").then((m) => m.ProblemDetailDrawer),
  { ssr: false },
);
const ProblemTransferDialog = dynamic(
  () => import("./problem-transfer-dialog").then((m) => m.ProblemTransferDialog),
  { ssr: false },
);
const SolutionAuditDialog = dynamic(
  () => import("./solution-audit-dialog").then((m) => m.SolutionAuditDialog),
  { ssr: false },
);

const DEFAULT_FILTERS: ProblemBankFilterState = {
  q: "",
  questionType: "all",
  difficulty: "all",
  sourcePriority: "all",
  sourceLabel: "",
  attemptStatus: "all",
  missingSolutionOnly: false,
  includeExamProtected: false,
  sortBy: "order_index",
  chapterId: "",
  problemSetId: "",
  concept: "",
  hiddenFilter: "active",
  unclassifiedOnly: false,
  includeStaging: false,
  sectionId: "",
  unassignedSectionOnly: false,
};

const PRIORITY_BADGE_STYLE: Record<SourcePriority, string> = {
  past_exam: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300",
  predicted: "bg-orange-100 text-orange-700 dark:bg-orange-900/30 dark:text-orange-300",
  mock: "bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300",
  exercise: "bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300",
  ai_generated: "bg-muted text-muted-foreground",
};

export interface ProblemBankCoreProps {
  adapter: ProblemBankAdapter;
  /** 外部受控筛选覆盖（如点击左侧章节栏或顶栏状态条时） */
  externalFilterPatch?: Partial<ProblemBankFilterState> | null;
  /** 外部触发重新加载的版本号 */
  reloadSignal?: number;
  /** 是否在顶部显示一键开刷条（R6 减压 UX） */
  showQuickStartStrip?: boolean;
  /** 是否允许新建单题按钮 */
  allowCreateProblem?: boolean;
  /** 外部请求打开新建单题抽屉的递增信号 */
  openCreateSignal?: number;
  /** Fork 完成后自动切换查看的新题 ID */
  focusedProblemId?: string | null;
  onForked?: (newSetId: string, focusedNewProblemId?: string | null) => void;
}

export function ProblemBankCore({
  adapter,
  externalFilterPatch,
  reloadSignal = 0,
  showQuickStartStrip = true,
  allowCreateProblem = false,
  openCreateSignal = 0,
  focusedProblemId = null,
  onForked,
}: ProblemBankCoreProps) {
  const t = useT();
  const tf = useTF();
  const adapterRef = useRef(adapter);
  adapterRef.current = adapter;
  const tRef = useRef(t);
  tRef.current = t;

  const [filters, setFilters] = useState<ProblemBankFilterState>(() => ({
    ...DEFAULT_FILTERS,
    sortBy: adapter.mode === "course" ? "question_type" : "order_index",
    ...(externalFilterPatch ?? {}),
  }));
  const [searchInput, setSearchInput] = useState(filters.q);
  const [showSecondaryFilters, setShowSecondaryFilters] = useState(false);

  const [pageSize, setPageSize] = useState<number>(50);
  const [pageIndex, setPageIndex] = useState<number>(0);

  const [items, setItems] = useState<QuestionBankItem[]>([]);
  const [total, setTotal] = useState(0);
  const [examProtectedHiddenCount, setExamProtectedHiddenCount] = useState(0);
  const [shieldedPapers, setShieldedPapers] = useState<ShieldedPaperSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);
  const [listSequencer] = useState(createRequestSequencer);
  const listAbortRef = useRef<AbortController | null>(null);

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [selectingAllFiltered, setSelectingAllFiltered] = useState(false);
  const [revealedProtectedIds, setRevealedProtectedIds] = useState<Set<string>>(new Set());
  const [drawerProblemId, setDrawerProblemId] = useState<string | null>(null);
  const [drawerCreateMode, setDrawerCreateMode] = useState(false);
  const [drawerRefreshNonce, setDrawerRefreshNonce] = useState(0);
  const [auditTargetIds, setAuditTargetIds] = useState<string[] | null>(null);
  const [transferState, setTransferState] = useState<{
    open: boolean;
    mode: "copy" | "move";
  }>({ open: false, mode: "copy" });
  const [practiceMenuOpen, setPracticeMenuOpen] = useState(false);
  const [practiceLimit, setPracticeLimit] = useState(20);
  const [practiceOrder, setPracticeOrder] = useState<BankPracticeOrder>("random");

  // 同步外部筛选补丁（如点击左侧章节栏或顶部状态条）
  useEffect(() => {
    if (!externalFilterPatch) return;
    setFilters((prev) => ({ ...prev, ...externalFilterPatch }));
    if (externalFilterPatch.q !== undefined) {
      setSearchInput(externalFilterPatch.q);
    }
    setPageIndex(0);
  }, [externalFilterPatch]);

  // 搜索词独立防抖：输入过程仅更新 searchInput，250ms 后才写回 filters.q 触发请求
  useEffect(() => {
    if (searchInput === filters.q) return;
    const timer = window.setTimeout(() => {
      setFilters((prev) => (prev.q === searchInput ? prev : { ...prev, q: searchInput }));
      setPageIndex(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput, filters.q]);

  // 组件卸载时中止在途列表请求
  useEffect(() => {
    return () => {
      listAbortRef.current?.abort();
    };
  }, []);

  // 外部信号打开新建抽屉
  useEffect(() => {
    if (openCreateSignal > 0) {
      setDrawerProblemId(null);
      setDrawerCreateMode(true);
    }
  }, [openCreateSignal]);

  // Fork 后自动定位到新题抽屉
  useEffect(() => {
    if (focusedProblemId) {
      setDrawerCreateMode(false);
      setDrawerProblemId(focusedProblemId);
    }
  }, [focusedProblemId]);

  const effectiveFilters = filters;

  const fetchList = useCallback(async () => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    const ticket = listSequencer.begin();

    setLoading(true);
    try {
      const curAdapter = adapterRef.current;
      if (curAdapter.isGuest) {
        const needsLocalFilter =
          effectiveFilters.attemptStatus !== "all" || effectiveFilters.sortBy === "accuracy";
        const serverFilters: ProblemBankFilterState = {
          ...effectiveFilters,
          attemptStatus: "all",
          sortBy: effectiveFilters.sortBy === "accuracy" ? "order_index" : effectiveFilters.sortBy,
        };
        if (!needsLocalFilter) {
          const res = await curAdapter.loadProblems(serverFilters, {
            limit: pageSize,
            offset: pageIndex * pageSize,
            signal: controller.signal,
          });
          if (controller.signal.aborted || !listSequencer.isLatest(ticket)) return;
          setItems(overlayGuestBankItems(curAdapter.scopeKey, res.items));
          setTotal(res.total);
          setExamProtectedHiddenCount(res.examProtectedHiddenCount);
          setShieldedPapers(res.shieldedPapers);
        } else {
          // 访客作答状态存储在浏览器本地 localStorage：拉取当前非状态条件的题集并在本地筛选分页
          const chunk = 200;
          const cap = 2000;
          const collected: QuestionBankItem[] = [];
          let hiddenCount = 0;
          let shielded: ShieldedPaperSummary[] = [];
          for (let offset = 0; offset < cap; offset += chunk) {
            if (controller.signal.aborted || !listSequencer.isLatest(ticket)) return;
            const res = await curAdapter.loadProblems(serverFilters, {
              limit: chunk,
              offset,
              signal: controller.signal,
            });
            if (controller.signal.aborted || !listSequencer.isLatest(ticket)) return;
            if (offset === 0) {
              hiddenCount = res.examProtectedHiddenCount;
              shielded = res.shieldedPapers;
            }
            if (!res.items.length) break;
            collected.push(...res.items);
            if (collected.length >= res.total || res.items.length < chunk) break;
          }
          if (controller.signal.aborted || !listSequencer.isLatest(ticket)) return;
          const local = filterAndOrderGuestPracticeItems(curAdapter.scopeKey, collected, {
            attemptStatus: effectiveFilters.attemptStatus,
            accuracyThreshold: 0.6,
            order: effectiveFilters.sortBy === "accuracy" ? "lowest_accuracy" : "default",
            limit: Math.max(1, collected.length),
          });
          const start = pageIndex * pageSize;
          setItems(local.items.slice(start, start + pageSize));
          setTotal(local.totalMatched);
          setExamProtectedHiddenCount(hiddenCount);
          setShieldedPapers(shielded);
        }
        return;
      }

      const res = await curAdapter.loadProblems(effectiveFilters, {
        limit: pageSize,
        offset: pageIndex * pageSize,
        signal: controller.signal,
      });
      if (controller.signal.aborted || !listSequencer.isLatest(ticket)) return;
      setItems(res.items);
      setTotal(res.total);
      setExamProtectedHiddenCount(res.examProtectedHiddenCount);
      setShieldedPapers(res.shieldedPapers);
    } catch (err) {
      if (
        controller.signal.aborted ||
        !listSequencer.isLatest(ticket) ||
        (err instanceof DOMException && err.name === "AbortError")
      ) {
        return;
      }
      toast.error(err instanceof Error ? err.message : tRef.current("bank.loadFailed"));
    } finally {
      if (listSequencer.isLatest(ticket)) {
        setLoading(false);
      }
    }
  }, [effectiveFilters, listSequencer, pageSize, pageIndex]);

  useEffect(() => {
    void fetchList();
  }, [fetchList, reloadSignal]);

  const patchFilters = useCallback((patch: Partial<ProblemBankFilterState>) => {
    setFilters((prev) => ({ ...prev, ...patch }));
    if (patch.q !== undefined) {
      setSearchInput(patch.q);
    }
    setPageIndex(0);
  }, []);

  const hasActiveFilter = useMemo(
    () =>
      Boolean(
        searchInput.trim() ||
          filters.q.trim() ||
          filters.questionType !== "all" ||
          filters.difficulty !== "all" ||
          filters.sourcePriority !== "all" ||
          filters.sourceLabel.trim() ||
          filters.attemptStatus !== "all" ||
          filters.missingSolutionOnly ||
          filters.chapterId ||
          filters.problemSetId ||
          filters.concept ||
          filters.unclassifiedOnly ||
          filters.sectionId ||
          filters.unassignedSectionOnly,
      ),
    [filters, searchInput],
  );

  const isTrulyEmpty =
    !loading && total === 0 && examProtectedHiddenCount === 0 && !hasActiveFilter;

  // ── 刷题入口（一键开刷 / 所见即所刷 / 刷已选） ──
  const runPractice = async (opts: {
    problemIds?: string[];
    limit?: number;
    order?: BankPracticeOrder;
    attemptStatusOverride?: "all" | "unanswered" | "wrong_ever";
  }) => {
    setActing(true);
    try {
      const curAdapter = adapterRef.current;
      const desiredLimit = opts.limit ?? practiceLimit;
      const desiredOrder = opts.order ?? practiceOrder;
      const desiredStatus = opts.attemptStatusOverride ?? effectiveFilters.attemptStatus;

      if (curAdapter.isGuest && !opts.problemIds?.length) {
        const res = await curAdapter.buildPracticeSet({
          filters: { ...effectiveFilters, attemptStatus: "all" },
          limit: 1000,
          order: "default",
          attemptStatusOverride: "all",
          includeExamProtected: effectiveFilters.includeExamProtected,
        });
        const local = filterAndOrderGuestPracticeItems(curAdapter.scopeKey, res.items ?? [], {
          attemptStatus: desiredStatus,
          accuracyThreshold: 0.6,
          order: desiredOrder,
          limit: desiredLimit,
        });
        if (local.items.length === 0) {
          toast.info(t("problemBank.practice.emptyMatched"));
          return;
        }
        setPracticeMenuOpen(false);
        curAdapter.onStartPracticeSession?.({
          ...res,
          total_matched: local.totalMatched,
          selected_count: local.items.length,
          items: local.items,
        });
        return;
      }

      const res = await curAdapter.buildPracticeSet({
        filters: effectiveFilters,
        problemIds: opts.problemIds,
        limit: desiredLimit,
        order: desiredOrder,
        attemptStatusOverride: opts.attemptStatusOverride,
        includeExamProtected: Boolean(opts.problemIds?.length) || effectiveFilters.includeExamProtected,
      });
      if (!res.items || res.items.length === 0) {
        toast.info(t("problemBank.practice.emptyMatched"));
        return;
      }
      setPracticeMenuOpen(false);
      curAdapter.onStartPracticeSession?.(
        curAdapter.isGuest
          ? { ...res, items: overlayGuestBankItems(curAdapter.scopeKey, res.items) }
          : res,
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  // ── 批量操作 ──
  const selectedArray = useMemo(() => Array.from(selectedIds), [selectedIds]);
  const allPageSelected = items.length > 0 && items.every((it) => selectedIds.has(it.id));

  const toggleSelectAllPage = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allPageSelected) {
        items.forEach((it) => next.delete(it.id));
      } else {
        items.forEach((it) => next.add(it.id));
      }
      return next;
    });
  };

  const toggleSelectOne = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleSelectAllFiltered = async () => {
    if (selectingAllFiltered || total <= items.length) return;
    setSelectingAllFiltered(true);
    try {
      let allIds: string[] = [];
      if (adapterRef.current.selectAllFilteredIds) {
        allIds = await adapterRef.current.selectAllFilteredIds(effectiveFilters);
      } else {
        const cap = Math.min(total, 1000);
        const chunk = 200;
        const collected: string[] = [];
        for (let offset = 0; offset < cap; offset += chunk) {
          const res = await adapterRef.current.loadProblems(effectiveFilters, {
            limit: Math.min(chunk, cap - offset),
            offset,
          });
          if (!res.items.length) break;
          for (const it of res.items) collected.push(it.id);
          if (res.items.length < chunk) break;
        }
        allIds = collected;
      }
      setSelectedIds(new Set(allIds));
      toast.success(tf("problemBank.list.allFilteredSelected", { count: allIds.length }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setSelectingAllFiltered(false);
    }
  };

  const handleCompleteAllMissing = async () => {
    if (!adapterRef.current.batchCompleteSolutions || acting) return;
    setActing(true);
    try {
      const res = await adapterRef.current.batchCompleteSolutions(undefined);
      toast.success(
        res.message || tf("problemBank.dock.aiCompleteToast", { count: res.updated }),
      );
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchDelete = async () => {
    if (!adapterRef.current.batchDelete || selectedArray.length === 0) return;
    setActing(true);
    try {
      const res = await adapterRef.current.batchDelete(selectedArray);
      toast.success(tf("problemBank.dock.deletedToast", { count: res.deleted }));
      setSelectedIds(new Set());
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchComplete = async () => {
    if (!adapterRef.current.batchCompleteSolutions || selectedArray.length === 0) return;
    setActing(true);
    try {
      const res = await adapterRef.current.batchCompleteSolutions(selectedArray);
      toast.success(
        res.message || tf("problemBank.dock.aiCompleteToast", { count: res.updated }),
      );
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchUpdateTarget = async (targetId: string | null) => {
    if (!adapterRef.current.batchUpdate || selectedArray.length === 0) return;
    setActing(true);
    try {
      const patch =
        adapter.mode === "course"
          ? { contentNodeId: targetId, clearContentNode: targetId === null }
          : { sectionId: targetId, clearSection: targetId === null };
      const res = await adapterRef.current.batchUpdate(selectedArray, patch);
      toast.success(tf("problemBank.dock.updatedToast", { count: res.updated }));
      setSelectedIds(new Set());
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchUpdatePriority = async (priority: SourcePriority) => {
    if (!adapterRef.current.batchUpdate || selectedArray.length === 0) return;
    setActing(true);
    try {
      const res = await adapterRef.current.batchUpdate(selectedArray, { sourcePriority: priority });
      toast.success(tf("problemBank.dock.updatedToast", { count: res.updated }));
      setSelectedIds(new Set());
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchSetHidden = async (isHidden: boolean) => {
    if (!adapterRef.current.batchSetHidden || selectedArray.length === 0) return;
    setActing(true);
    try {
      const res = await adapterRef.current.batchSetHidden(selectedArray, isHidden);
      toast.success(
        tf(isHidden ? "problemBank.dock.hiddenToast" : "problemBank.dock.unhiddenToast", {
          count: res.updated,
        }),
      );
      setSelectedIds(new Set());
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleBatchReconcile = async () => {
    if (!adapterRef.current.batchReconcileChapters || selectedArray.length === 0) return;
    setActing(true);
    try {
      await adapterRef.current.batchReconcileChapters(selectedArray);
      setSelectedIds(new Set());
      await fetchList();
      adapterRef.current.onMutated?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  // 抽屉上下题导航
  const activeIndex = useMemo(
    () => (drawerProblemId ? items.findIndex((it) => it.id === drawerProblemId) : -1),
    [items, drawerProblemId],
  );
  const activeItem = activeIndex >= 0 ? items[activeIndex] : null;

  const canMoveSelected =
    adapter.canEdit &&
    !adapter.isGuest &&
    (adapter.mode === "course" || adapter.problemSetVisibility === "private");

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div data-testid="problem-bank-core" className="space-y-3 pb-16">
      {/* 态 1：0 题空状态 3 卡引导 */}
      {isTrulyEmpty ? (
        <div className="rounded-2xl border border-dashed border-border bg-card/50 p-6 text-center space-y-5">
          <div className="space-y-1">
            <h3 className="text-base font-semibold text-foreground">
              {t("problemBank.empty.title")}
            </h3>
            <p className="text-xs text-muted-foreground">{t("problemBank.empty.desc")}</p>
          </div>
          {adapter.canEdit && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 max-w-2xl mx-auto text-left">
              {adapter.onOpenImport && (
                <button
                  type="button"
                  onClick={adapter.onOpenImport}
                  className="rounded-xl border border-border bg-background p-4 hover:border-brand/60 hover:shadow-sm transition-all space-y-1.5"
                >
                  <Upload className="size-5 text-brand" />
                  <div className="text-sm font-medium text-foreground">
                    {t("problemBank.empty.importTitle")}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {t("problemBank.empty.importDesc")}
                  </div>
                </button>
              )}
              {allowCreateProblem && (
                <button
                  type="button"
                  onClick={() => {
                    setDrawerProblemId(null);
                    setDrawerCreateMode(true);
                  }}
                  className="rounded-xl border border-border bg-background p-4 hover:border-brand/60 hover:shadow-sm transition-all space-y-1.5"
                >
                  <Plus className="size-5 text-brand" />
                  <div className="text-sm font-medium text-foreground">
                    {t("problemBank.empty.createTitle")}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {t("problemBank.empty.createDesc")}
                  </div>
                </button>
              )}
              {adapter.onOpenCreateSection && (
                <button
                  type="button"
                  onClick={() => adapter.onOpenCreateSection?.("chapter")}
                  className="rounded-xl border border-border bg-background p-4 hover:border-brand/60 hover:shadow-sm transition-all space-y-1.5"
                >
                  <FolderPlus className="size-5 text-brand" />
                  <div className="text-sm font-medium text-foreground">
                    {t("problemBank.empty.structureTitle")}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {t("problemBank.empty.structureDesc")}
                  </div>
                </button>
              )}
            </div>
          )}
        </div>
      ) : (
        <>
          {/* R6 一键开刷条（减压首屏，访客/轻度刷题用户零负担开刷） */}
          {showQuickStartStrip && total > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-card/70 px-3.5 py-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  type="button"
                  size="sm"
                  disabled={acting}
                  onClick={() =>
                    void runPractice({
                      limit: 20,
                      order: "default",
                      attemptStatusOverride: "unanswered",
                    })
                  }
                  className="h-8 gap-1.5 text-xs"
                >
                  <Play className="size-3.5" />
                  {t("problemBank.quickStart.unanswered20")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={acting}
                  onClick={() =>
                    void runPractice({ limit: 20, order: "random", attemptStatusOverride: "all" })
                  }
                  className="h-8 gap-1.5 text-xs"
                >
                  <Shuffle className="size-3.5" />
                  {t("problemBank.quickStart.random20")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={acting}
                  onClick={() =>
                    void runPractice({
                      limit: 50,
                      order: "lowest_accuracy",
                      attemptStatusOverride: "wrong_ever",
                    })
                  }
                  className="h-8 gap-1.5 text-xs"
                >
                  <FileText className="size-3.5" />
                  {t("problemBank.quickStart.wrongOnly")}
                </Button>
              </div>

              {/* 所见即所刷：自定义气泡 */}
              <div className="relative flex items-center gap-1.5">
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={acting || total === 0}
                  onClick={() => setPracticeMenuOpen((prev) => !prev)}
                  className="h-8 gap-1.5 text-xs"
                >
                  <Play className="size-3" />
                  {tf("problemBank.quickStart.practiceFiltered", { count: total })}
                </Button>
                {allowCreateProblem && adapter.canEdit && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setDrawerProblemId(null);
                      setDrawerCreateMode(true);
                    }}
                    className="h-8 gap-1 text-xs"
                  >
                    <Plus className="size-3.5" />
                    {t("problemBank.drawer.createShort")}
                  </Button>
                )}
                {practiceMenuOpen && (
                  <div className="absolute right-0 top-10 z-30 w-64 rounded-xl border border-border bg-card p-3 shadow-lg space-y-2.5 text-xs">
                    <label className="block text-muted-foreground">
                      {t("problemBank.practice.countLabel")}
                      <select
                        value={practiceLimit}
                        onChange={(e) => setPracticeLimit(Number(e.target.value))}
                        className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs text-foreground"
                      >
                        {[10, 20, 30, 50, 100].map((n) => (
                          <option key={n} value={n}>
                            {n}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="block text-muted-foreground">
                      {t("problemBank.practice.orderLabel")}
                      <select
                        value={practiceOrder}
                        onChange={(e) => setPracticeOrder(e.target.value as BankPracticeOrder)}
                        className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 text-xs text-foreground"
                      >
                        <option value="random">{t("problemBank.practice.orderRandom")}</option>
                        <option value="default">{t("problemBank.practice.orderDefault")}</option>
                        <option value="difficulty_asc">{t("problemBank.practice.orderDiffAsc")}</option>
                        <option value="difficulty_desc">{t("problemBank.practice.orderDiffDesc")}</option>
                        <option value="lowest_accuracy">
                          {t("problemBank.practice.orderLowestAcc")}
                        </option>
                      </select>
                    </label>
                    <div className="flex justify-end gap-1.5 pt-1">
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        className="h-7 text-xs"
                        onClick={() => setPracticeMenuOpen(false)}
                      >
                        {t("common.cancel")}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        className="h-7 text-xs"
                        disabled={acting}
                        onClick={() => void runPractice({})}
                      >
                        {t("problemBank.practice.startNow")}
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 单行可点击状态统计条 + 外壳专属操作栏 */}
          {(adapter.statusSummary || adapter.extraHeaderActions) && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border/70 bg-card px-3.5 py-2 text-xs">
              {adapter.statusSummary ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() =>
                      patchFilters({
                        unclassifiedOnly: false,
                        unassignedSectionOnly: false,
                        missingSolutionOnly: false,
                        includeStaging: false,
                      })
                    }
                    className={`rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                      !filters.unclassifiedOnly &&
                      !filters.unassignedSectionOnly &&
                      !filters.missingSolutionOnly &&
                      !filters.includeStaging
                        ? "bg-brand/15 text-brand"
                        : "bg-muted text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {tf("problemBank.statusBar.total", {
                      count: adapter.statusSummary.totalInBank,
                    })}
                  </button>
                  {typeof adapter.statusSummary.unclassifiedCount === "number" && (
                    <button
                      type="button"
                      onClick={() =>
                        adapter.mode === "course"
                          ? patchFilters({
                              unclassifiedOnly: !filters.unclassifiedOnly,
                              missingSolutionOnly: false,
                            })
                          : patchFilters({
                              unassignedSectionOnly: !filters.unassignedSectionOnly,
                              sectionId: "",
                            })
                      }
                      className={`rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                        filters.unclassifiedOnly || filters.unassignedSectionOnly
                          ? "bg-amber-500/20 text-amber-700 dark:text-amber-300"
                          : "bg-muted text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {tf(
                        adapter.mode === "course"
                          ? "problemBank.statusBar.unclassifiedConcept"
                          : "problemBank.statusBar.unclassified",
                        {
                          count: adapter.statusSummary.unclassifiedCount,
                        },
                      )}
                    </button>
                  )}
                  {typeof adapter.statusSummary.missingSolutionCount === "number" && (
                    <button
                      type="button"
                      onClick={() =>
                        patchFilters({
                          missingSolutionOnly: !filters.missingSolutionOnly,
                          unclassifiedOnly: false,
                        })
                      }
                      className={`rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                        filters.missingSolutionOnly
                          ? "bg-orange-500/20 text-orange-700 dark:text-orange-300"
                          : "bg-muted text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {tf("problemBank.statusBar.missingSolution", {
                        count: adapter.statusSummary.missingSolutionCount,
                      })}
                    </button>
                  )}
                  {adapter.mode === "course" &&
                    typeof adapter.statusSummary.stagingAiCount === "number" && (
                      <button
                        type="button"
                        onClick={() =>
                          patchFilters({ includeStaging: !filters.includeStaging })
                        }
                        className={`rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                          filters.includeStaging
                            ? "bg-sky-500/20 text-sky-700 dark:text-sky-300"
                            : "bg-muted text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {tf("problemBank.statusBar.stagingAi", {
                          count: adapter.statusSummary.stagingAiCount,
                        })}
                      </button>
                    )}
                </div>
              ) : (
                <div />
              )}
              <div className="flex flex-wrap items-center gap-1.5">
                {adapter.canEdit &&
                  adapter.aiActionsEnabled &&
                  adapter.batchCompleteSolutions &&
                  (adapter.statusSummary?.missingSolutionCount ?? 1) > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={acting}
                      onClick={() => void handleCompleteAllMissing()}
                      className="h-7 px-2.5 text-xs gap-1"
                    >
                      <Sparkles className="size-3 text-brand" />
                      {t("problemBank.statusBar.completeSolutionsBtn")}
                    </Button>
                  )}
                {adapter.extraHeaderActions}
              </div>
            </div>
          )}

          {/* R5 透明防剧透状态条 */}
          <ExamShieldBanner
            hiddenCount={examProtectedHiddenCount}
            shieldedPapers={shieldedPapers}
            showingProtected={filters.includeExamProtected}
            onToggleShowProtected={() =>
              patchFilters({ includeExamProtected: !filters.includeExamProtected })
            }
            onTogglePaperShield={
              adapter.onTogglePaperShield
                ? async (paper, override) => {
                    await adapter.onTogglePaperShield?.(paper, override);
                    await fetchList();
                    adapter.onMutated?.();
                  }
                : undefined
            }
          />

          {/* 主筛选行 */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative flex-1 min-w-[180px]">
              <Search className="size-3.5 text-muted-foreground absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder={t("bank.searchPlaceholder")}
                className="w-full h-8 rounded-lg border border-border bg-background pl-8 pr-3 text-xs text-foreground"
              />
            </div>

            <select
              value={filters.questionType}
              onChange={(e) => patchFilters({ questionType: e.target.value })}
              className="h-8 rounded-lg border border-border bg-background px-2.5 text-xs"
            >
              <option value="all">{t("bank.allTypes")}</option>
              {PRACTICE_QUESTION_TYPE_ORDER.map((qt) => (
                <option key={qt} value={qt}>
                  {getQuestionTypeLabel(qt, t)}
                </option>
              ))}
            </select>

            <select
              value={filters.difficulty}
              onChange={(e) => patchFilters({ difficulty: e.target.value })}
              className="h-8 rounded-lg border border-border bg-background px-2.5 text-xs"
            >
              <option value="all">{t("bank.allDifficulties")}</option>
              <option value="1">L1</option>
              <option value="2">L2</option>
              <option value="3">L3</option>
            </select>

            <select
              data-testid="problem-bank-attempt-status-select"
              value={filters.attemptStatus}
              onChange={(e) =>
                patchFilters({
                  attemptStatus: e.target.value as ProblemBankFilterState["attemptStatus"],
                })
              }
              className="h-8 rounded-lg border border-border bg-background px-2.5 text-xs"
            >
              <option value="all">{t("problemBank.status.all")}</option>
              <option value="unanswered">{t("problemBank.status.unanswered")}</option>
              <option value="attempted">{t("problemBank.status.attempted")}</option>
              <option value="wrong_ever">{t("problemBank.status.wrong")}</option>
            </select>

            {adapter.extraPrimaryFilters?.(filters, patchFilters)}

            <Button
              type="button"
              size="sm"
              variant={showSecondaryFilters ? "secondary" : "outline"}
              onClick={() => setShowSecondaryFilters((prev) => !prev)}
              className="h-8 gap-1 text-xs"
            >
              <SlidersHorizontal className="size-3.5" />
              {t("problemBank.moreFilters")}
            </Button>
          </div>

          {/* 次要维护筛选行（默认折叠，减压首屏） */}
          {showSecondaryFilters && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-muted/20 px-3 py-2.5 text-xs">
              <select
                value={filters.sourcePriority}
                onChange={(e) =>
                  patchFilters({
                    sourcePriority: e.target.value as ProblemBankFilterState["sourcePriority"],
                  })
                }
                className="h-7 rounded-md border border-border bg-background px-2 text-xs"
              >
                <option value="all">{t("bank.allPriorities")}</option>
                {(["past_exam", "predicted", "mock", "exercise", "ai_generated"] as const).map(
                  (p) => (
                    <option key={p} value={p}>
                      {t(`bank.priority.${p}`)}
                    </option>
                  ),
                )}
              </select>

              <select
                value={filters.sortBy}
                onChange={(e) =>
                  patchFilters({
                    sortBy: e.target.value as ProblemBankFilterState["sortBy"],
                  })
                }
                className="h-7 rounded-md border border-border bg-background px-2 text-xs"
              >
                {adapter.mode === "problem_set" && (
                  <option value="order_index">{t("problemBank.sort.defaultOrder")}</option>
                )}
                <option value="question_type">{t("bank.sort.question_type")}</option>
                <option value="priority">{t("bank.sort.priority")}</option>
                <option value="difficulty">{t("bank.sort.difficulty")}</option>
                <option value="accuracy">{t("bank.sort.accuracy")}</option>
                <option value="created_at">{t("bank.sort.created_at")}</option>
              </select>

              <label className="inline-flex items-center gap-1.5 cursor-pointer text-muted-foreground">
                <input
                  type="checkbox"
                  checked={filters.missingSolutionOnly}
                  onChange={(e) => patchFilters({ missingSolutionOnly: e.target.checked })}
                />
                {t("problemBank.filter.missingSolution")}
              </label>

              {adapter.mode === "problem_set" && (
                <input
                  type="text"
                  value={filters.sourceLabel}
                  onChange={(e) => patchFilters({ sourceLabel: e.target.value })}
                  placeholder={t("problemBank.filter.sourceLabelPlaceholder")}
                  className="h-7 w-40 rounded-md border border-border bg-background px-2 text-xs text-foreground"
                />
              )}

              {adapter.extraSecondaryFilters?.(filters, patchFilters)}

              {hasActiveFilter && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-xs ml-auto"
                  onClick={() => {
                    setSearchInput("");
                    setFilters({
                      ...DEFAULT_FILTERS,
                      sortBy: adapter.mode === "course" ? "question_type" : "order_index",
                    });
                    setPageIndex(0);
                  }}
                >
                  <Filter className="size-3 mr-1" />
                  {t("problemBank.resetFilters")}
                </Button>
              )}
            </div>
          )}

          {/* 列表主区 */}
          <div className="rounded-xl border border-border bg-card overflow-hidden">
            {/* 表头选择栏 */}
            <div className="flex items-center justify-between px-3.5 py-2 border-b border-border bg-muted/25 text-xs text-muted-foreground">
              <div className="flex flex-wrap items-center gap-2">
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="bank-select-all-checkbox"
                    checked={allPageSelected}
                    onChange={toggleSelectAllPage}
                    disabled={items.length === 0}
                  />
                  <span>{tf("problemBank.list.summary", { total })}</span>
                </label>
                {allPageSelected && total > items.length && selectedIds.size < total && (
                  <button
                    type="button"
                    disabled={selectingAllFiltered}
                    onClick={() => void handleSelectAllFiltered()}
                    className="text-brand font-medium hover:underline disabled:opacity-50"
                  >
                    {selectingAllFiltered
                      ? t("problemBank.list.selectingAllFiltered")
                      : tf("problemBank.list.selectAllFiltered", { total })}
                  </button>
                )}
              </div>
              <div className="flex items-center gap-2">
                <select
                  value={pageSize}
                  onChange={(e) => {
                    setPageSize(Number(e.target.value));
                    setPageIndex(0);
                  }}
                  className="h-6 rounded border border-border bg-background px-1.5 text-[11px]"
                >
                  {[20, 50, 100].map((sz) => (
                    <option key={sz} value={sz}>
                      {sz} / {t("problemBank.list.pageUnit")}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {loading ? (
              <div className="py-12 text-center text-sm text-muted-foreground">
                {t("common.loading")}
              </div>
            ) : items.length === 0 ? (
              <div className="py-12 text-center text-sm text-muted-foreground">
                {t("problemBank.list.noMatch")}
              </div>
            ) : (
              <div className="divide-y divide-border">
                {items.map((item) => {
                  const isProtected = Boolean(item.is_exam_protected);
                  const isSpoilerCollapsed = isProtected && !revealedProtectedIds.has(item.id);
                  const isChecked = selectedIds.has(item.id);
                  const prioStyle =
                    PRIORITY_BADGE_STYLE[item.source_priority] ?? PRIORITY_BADGE_STYLE.exercise;

                  return (
                    <div
                      key={item.id}
                      className={`flex items-start gap-3 px-3.5 py-3 transition-colors hover:bg-muted/30 ${
                        isChecked ? "bg-brand/5" : ""
                      } ${item.is_hidden ? "opacity-60" : ""}`}
                    >
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={() => toggleSelectOne(item.id)}
                        className="mt-1 shrink-0"
                      />

                      <div className="flex-1 min-w-0">
                        {isSpoilerCollapsed ? (
                          <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-200/70 bg-amber-50/40 dark:border-amber-900/50 dark:bg-amber-950/20 px-3 py-2 text-xs">
                            <div className="flex items-center gap-2 min-w-0 text-amber-900 dark:text-amber-200">
                              <Lock className="size-3.5 shrink-0" />
                              <span className="truncate">
                                {tf("problemBank.shield.collapsedRow", {
                                  papers:
                                    item.protected_paper_titles?.join(" / ") ||
                                    t("problemBank.shield.examPaperFallback"),
                                })}
                              </span>
                            </div>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              className="h-6 px-2 text-xs shrink-0 gap-1"
                              onClick={() =>
                                setRevealedProtectedIds((prev) => new Set(prev).add(item.id))
                              }
                            >
                              <Eye className="size-3" />
                              {t("problemBank.shield.revealRow")}
                            </Button>
                          </div>
                        ) : (
                          <div
                            role="button"
                            tabIndex={0}
                            onClick={() => {
                              setDrawerCreateMode(false);
                              setDrawerProblemId(item.id);
                            }}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                setDrawerCreateMode(false);
                                setDrawerProblemId(item.id);
                              }
                            }}
                            className="w-full text-left space-y-1.5 group cursor-pointer rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"
                          >
                            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                              <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-foreground">
                                {getQuestionTypeLabel(item.question_type, t)}
                              </span>
                              <span className="rounded bg-muted/70 px-1.5 py-0.5 text-muted-foreground">
                                L{item.difficulty_layer || 2}
                              </span>
                              <span className={`rounded px-1.5 py-0.5 ${prioStyle}`}>
                                {t(`bank.priority.${item.source_priority}`)}
                              </span>
                              {item.section_title && (
                                <span className="rounded bg-muted/60 px-1.5 py-0.5 text-muted-foreground truncate max-w-[160px]">
                                  {item.section_title}
                                </span>
                              )}
                              {adapter.mode === "course" && item.chapter_title && (
                                <span className="rounded bg-brand/10 px-1.5 py-0.5 text-brand truncate max-w-[160px]">
                                  {item.chapter_title}
                                </span>
                              )}
                              {isProtected && (
                                <span className="inline-flex items-center gap-0.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300 px-1.5 py-0.5">
                                  <Lock className="size-2.5" />
                                  {t("problemBank.shield.badge")}
                                </span>
                              )}
                              {!item.has_answer && (
                                <span className="rounded bg-rose-100 text-rose-700 dark:bg-rose-900/30 dark:text-rose-300 px-1.5 py-0.5">
                                  {t("bank.badge.noAnswer")}
                                </span>
                              )}
                              {item.total_attempts > 0 && (
                                <span className="ml-auto text-muted-foreground">
                                  {item.accuracy != null
                                    ? `${Math.round(item.accuracy * 100)}% (${item.total_attempts})`
                                    : `${item.total_attempts}`}
                                </span>
                              )}
                            </div>

                            <div className="text-sm text-foreground line-clamp-3 leading-relaxed group-hover:text-brand transition-colors">
                              <MarkdownRenderer content={item.question} compact />
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* 服务端真分页底栏 */}
            {total > pageSize && (
              <div className="flex items-center justify-between px-3.5 py-2.5 border-t border-border bg-muted/15 text-xs">
                <span className="text-muted-foreground">
                  {tf("problemBank.pagination.summary", {
                    page: pageIndex + 1,
                    pages: totalPages,
                    total,
                  })}
                </span>
                <div className="flex items-center gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs"
                    disabled={pageIndex <= 0 || loading}
                    onClick={() => setPageIndex((p) => Math.max(0, p - 1))}
                  >
                    <ChevronLeft className="size-3.5" />
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2 text-xs"
                    disabled={pageIndex + 1 >= totalPages || loading}
                    onClick={() => setPageIndex((p) => p + 1)}
                  >
                    <ChevronRight className="size-3.5" />
                  </Button>
                </div>
              </div>
            )}
          </div>
        </>
      )}

      {/* 吸底批量操作 Dock（桌面端完整 + 移动端 ActionSheet） */}
      <ProblemBatchDock
        mode={adapter.mode}
        selectedCount={selectedArray.length}
        canEdit={adapter.canEdit}
        canMove={canMoveSelected}
        isGuest={adapter.isGuest}
        aiActionsEnabled={adapter.aiActionsEnabled}
        busy={acting}
        courseChapters={adapter.courseChapters}
        setChapters={adapter.setChapters}
        onClear={() => setSelectedIds(new Set())}
        onPracticeSelected={() =>
          void runPractice({
            problemIds: selectedArray,
            limit: selectedArray.length,
            order: "default",
          })
        }
        onCopyToSet={() => setTransferState({ open: true, mode: "copy" })}
        onMoveToSet={() => setTransferState({ open: true, mode: "move" })}
        onBatchDelete={adapter.batchDelete ? () => void handleBatchDelete() : undefined}
        onBatchCompleteSolutions={
          adapter.batchCompleteSolutions ? () => void handleBatchComplete() : undefined
        }
        onBatchAuditSolutions={
          adapter.auditSolutions && adapter.applySolutionFixes
            ? () => {
                if (selectedArray.length === 0) return;
                if (selectedArray.length > 50) {
                  toast.warning(tf("problemBank.audit.maxLimitWarning", { max: 50 }));
                  return;
                }
                setAuditTargetIds(selectedArray);
              }
            : undefined
        }
        onBatchReconcileChapters={
          adapter.batchReconcileChapters ? () => void handleBatchReconcile() : undefined
        }
        onBatchSetHidden={
          adapter.batchSetHidden ? (hidden) => void handleBatchSetHidden(hidden) : undefined
        }
        onBatchUpdateTarget={
          adapter.batchUpdate ? (tid) => void handleBatchUpdateTarget(tid) : undefined
        }
        onBatchUpdatePriority={
          adapter.batchUpdate ? (prio) => void handleBatchUpdatePriority(prio) : undefined
        }
      />

      {/* 唯一详情 / 编辑 / 新建抽屉（z-50，按需挂载） */}
      {(drawerCreateMode || Boolean(drawerProblemId)) && (
        <ProblemDetailDrawer
          mode={adapter.mode}
          open={drawerCreateMode || Boolean(drawerProblemId)}
          problemId={drawerProblemId}
          createMode={drawerCreateMode}
          bankItem={activeItem}
          courseId={adapter.courseId}
          problemSetId={adapter.problemSetId}
          courseChapters={adapter.courseChapters}
          setChapters={adapter.setChapters}
          sourceLabels={adapter.sourceLabels}
          readOnly={!adapter.canEdit}
          isGuest={adapter.isGuest}
          hasPrev={activeIndex > 0}
          hasNext={activeIndex >= 0 && activeIndex + 1 < items.length}
          onPrev={() => {
            if (activeIndex > 0) setDrawerProblemId(items[activeIndex - 1].id);
          }}
          onNext={() => {
            if (activeIndex >= 0 && activeIndex + 1 < items.length) {
              setDrawerProblemId(items[activeIndex + 1].id);
            }
          }}
          onForked={onForked}
          onAuditSingleProblem={
            adapter.canEdit &&
            adapter.aiActionsEnabled &&
            adapter.auditSolutions &&
            adapter.applySolutionFixes
              ? (pid) => setAuditTargetIds([pid])
              : undefined
          }
          refreshNonce={drawerRefreshNonce}
          disableEscapeClose={auditTargetIds !== null}
          onClose={() => {
            setDrawerProblemId(null);
            setDrawerCreateMode(false);
          }}
          onUpdated={() => {
            void fetchList();
            adapterRef.current.onMutated?.();
          }}
        />
      )}

      {/* AI 答案与解析核验修复弹窗（批量与单题共用，按需挂载） */}
      {adapter.auditSolutions &&
        adapter.applySolutionFixes &&
        auditTargetIds !== null &&
        auditTargetIds.length > 0 && (
          <SolutionAuditDialog
            open
            problemIds={auditTargetIds}
            onClose={() => setAuditTargetIds(null)}
            auditSolutions={adapter.auditSolutions}
            applySolutionFixes={adapter.applySolutionFixes}
            onApplied={(updatedIds) => {
              void fetchList();
              adapterRef.current.onMutated?.();
              if (drawerProblemId && updatedIds.includes(drawerProblemId)) {
                setDrawerRefreshNonce((n) => n + 1);
              }
            }}
          />
        )}

      {/* R8 跨集复制 / 安全移动弹窗（按需挂载） */}
      {transferState.open && (
        <ProblemTransferDialog
          open={transferState.open}
          mode={transferState.mode}
          problemIds={selectedArray}
          excludeSetId={adapter.mode === "problem_set" ? adapter.problemSetId : undefined}
          sourceCourseId={adapter.mode === "course" ? adapter.courseId : undefined}
          onClose={() => setTransferState((prev) => ({ ...prev, open: false }))}
          onCompleted={() => {
            setSelectedIds(new Set());
            void fetchList();
            adapterRef.current.onMutated?.();
          }}
        />
      )}
    </div>
  );
}
