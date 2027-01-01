"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Plus, RefreshCw, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT, useTF } from "@/lib/i18n-context";
import { createRequestSequencer } from "@/lib/latest-request";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  listProblemSetProblems,
  listQuestionBank,
  type CourseConceptItem,
  type MountedProblemSetItem,
  type ProblemSetDetail,
  type QuestionBankItem,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import {
  bankItemToWorkbenchProblem,
  type WorkbenchChapterOption,
  type WorkbenchMode,
  type WorkbenchProblemItem,
} from "./types";

type UnifiedAttemptStatus = "all" | "unanswered" | "wrong_ever" | "attempted";

const PAGE_SIZE = 40;

const QUESTION_TYPE_OPTIONS = [
  "mc",
  "select_all",
  "tf",
  "fill_blank",
  "short_answer",
  "coding",
] as const;

const PRIORITY_OPTIONS: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

function mapStatusForProblemSet(
  status: UnifiedAttemptStatus,
): "all" | "unanswered" | "wrong" | "answered" {
  if (status === "wrong_ever") return "wrong";
  if (status === "attempted") return "answered";
  return status;
}

export interface PoolPaneProps {
  mode: WorkbenchMode;
  courseId?: string;
  problemSet?: ProblemSetDetail;
  mountedSets?: MountedProblemSetItem[];
  chapters?: WorkbenchChapterOption[];
  concepts?: CourseConceptItem[];
  sourceLabels?: SourceLabelItem[];
  activeSectionTitle: string;
  selectedSectionByProblemId: Map<string, { sectionId: string; sectionTitle: string }>;
  onAddProblems: (items: WorkbenchProblemItem[]) => void;
  onRemoveProblem: (problemId: string) => void;
}

export function PoolPane({
  mode,
  courseId,
  problemSet,
  mountedSets = [],
  chapters = [],
  concepts = [],
  sourceLabels = [],
  activeSectionTitle,
  selectedSectionByProblemId,
  onAddProblems,
  onRemoveProblem,
}: PoolPaneProps) {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;

  // 通用筛选条件
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [questionType, setQuestionType] = useState<string>("all");
  const [difficultyLayer, setDifficultyLayer] = useState<string>("all");
  const [sourcePriority, setSourcePriority] = useState<"all" | SourcePriority>("all");
  const [attemptStatus, setAttemptStatus] = useState<UnifiedAttemptStatus>("all");
  const [unpickedOnly, setUnpickedOnly] = useState(false);

  // 模式专属筛选条件
  const [selectedSetId, setSelectedSetId] = useState<string>("");
  const [selectedSectionId, setSelectedSectionId] = useState<string>("");
  const [selectedChapterId, setSelectedChapterId] = useState<string>("");
  const [selectedConcept, setSelectedConcept] = useState<string>("");
  const [selectedSourceLabel, setSelectedSourceLabel] = useState<string>("");

  // 数据列表与批量勾选
  const [items, setItems] = useState<QuestionBankItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [batchChecked, setBatchChecked] = useState<Set<string>>(() => new Set());
  const [poolSequencer] = useState(createRequestSequencer);
  const poolAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      poolAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQ(searchInput.trim()), 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  // 切换来源题目集时清空其子分节筛选
  const activeMountedSet = useMemo(
    () => mountedSets.find((m) => m.problem_set_id === selectedSetId) ?? null,
    [mountedSets, selectedSetId],
  );

  const availableSections = useMemo(() => {
    if (mode === "problem_set") {
      return problemSet?.sections ?? [];
    }
    return activeMountedSet?.sections ?? [];
  }, [activeMountedSet?.sections, mode, problemSet?.sections]);

  const fetchPool = useCallback(
    async (nextOffset: number, append: boolean) => {
      if (mode === "course" && !courseId) return;
      if (mode === "problem_set" && !problemSet?.id) return;

      poolAbortRef.current?.abort();
      const controller = new AbortController();
      poolAbortRef.current = controller;
      const ticket = poolSequencer.begin();

      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      setError(null);
      try {
        if (mode === "course" && courseId) {
          const res = await listQuestionBank(
            courseId,
            {
              problemSetId: selectedSetId || undefined,
              sectionId: selectedSectionId || undefined,
              contentNodeId: selectedChapterId || undefined,
              concept: selectedConcept || undefined,
              questionType: questionType === "all" ? undefined : questionType,
              difficultyLayer: difficultyLayer === "all" ? undefined : Number(difficultyLayer),
              sourcePriority: sourcePriority === "all" ? undefined : sourcePriority,
              sourceLabel: selectedSourceLabel || undefined,
              attemptStatus,
              examEligibleOnly: true,
              includeExamProtected: true,
              q: debouncedQ || undefined,
              limit: PAGE_SIZE,
              offset: nextOffset,
            },
            { signal: controller.signal },
          );
          if (controller.signal.aborted || !poolSequencer.isLatest(ticket)) return;
          setTotal(res.total);
          setOffset(nextOffset);
          setItems((prev) => (append ? [...prev, ...res.items] : res.items));
        } else if (mode === "problem_set" && problemSet?.id) {
          const res = await listProblemSetProblems(
            problemSet.id,
            {
              section_id: selectedSectionId || undefined,
              question_type: questionType === "all" ? undefined : questionType,
              difficulty_layer: difficultyLayer === "all" ? undefined : Number(difficultyLayer),
              knowledge_point: selectedConcept || undefined,
              source_priority: sourcePriority === "all" ? undefined : sourcePriority,
              exam_eligible_only: true,
              include_exam_protected: true,
              status: mapStatusForProblemSet(attemptStatus),
              q: debouncedQ || undefined,
              limit: PAGE_SIZE,
              offset: nextOffset,
            },
            { signal: controller.signal },
          );
          if (controller.signal.aborted || !poolSequencer.isLatest(ticket)) return;
          setTotal(res.total);
          setOffset(nextOffset);
          setItems((prev) => (append ? [...prev, ...res.items] : res.items));
        }
      } catch (err) {
        if (
          controller.signal.aborted ||
          !poolSequencer.isLatest(ticket) ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setError(err instanceof Error ? err.message : tRef.current("exam.workbench.poolLoadFailed"));
      } finally {
        if (poolSequencer.isLatest(ticket)) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [
      attemptStatus,
      courseId,
      debouncedQ,
      difficultyLayer,
      mode,
      poolSequencer,
      problemSet?.id,
      questionType,
      selectedChapterId,
      selectedConcept,
      selectedSectionId,
      selectedSetId,
      selectedSourceLabel,
      sourcePriority,
    ],
  );

  useEffect(() => {
    setBatchChecked(new Set());
    void fetchPool(0, false);
  }, [fetchPool]);

  const visibleItems = useMemo(() => {
    if (!unpickedOnly) return items;
    return items.filter((item) => !selectedSectionByProblemId.has(item.id));
  }, [items, selectedSectionByProblemId, unpickedOnly]);

  const toggleBatchCheck = (id: string) => {
    setBatchChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBatchAdd = () => {
    const toAdd = items
      .filter((it) => batchChecked.has(it.id) && !selectedSectionByProblemId.has(it.id))
      .map(bankItemToWorkbenchProblem);
    if (toAdd.length > 0) {
      onAddProblems(toAdd);
    }
    setBatchChecked(new Set());
  };

  const handleResetFilters = () => {
    setSearchInput("");
    setDebouncedQ("");
    setQuestionType("all");
    setDifficultyLayer("all");
    setSourcePriority("all");
    setAttemptStatus("all");
    setUnpickedOnly(false);
    setSelectedSetId("");
    setSelectedSectionId("");
    setSelectedChapterId("");
    setSelectedConcept("");
    setSelectedSourceLabel("");
  };

  const hasMore = items.length < total;

  return (
    <section
      data-testid="workbench-pool-pane"
      className="flex flex-col rounded-2xl border border-border/70 bg-card overflow-hidden"
    >
      {/* 筛选头 */}
      <div className="border-b border-border/60 bg-muted/20 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-foreground">
              {t("exam.workbench.poolTitle")}
            </h3>
            <p className="text-[11px] text-muted-foreground">
              {tf("exam.workbench.poolSummary", {
                shown: visibleItems.length,
                total,
                target: activeSectionTitle,
              })}
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <label className="inline-flex items-center gap-1.5 rounded-lg border border-border/60 bg-background px-2.5 py-1 text-[11px] text-muted-foreground cursor-pointer">
              <input
                type="checkbox"
                checked={unpickedOnly}
                onChange={(e) => setUnpickedOnly(e.target.checked)}
              />
              {t("exam.workbench.unpickedOnly")}
            </label>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={handleResetFilters}
              className="h-7 px-2 text-[11px]"
            >
              <RefreshCw className="size-3 mr-1" />
              {t("exam.workbench.resetFilters")}
            </Button>
          </div>
        </div>

        {/* 搜索框 */}
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder={t("exam.workbench.searchPlaceholder")}
            className="h-9 w-full rounded-xl border border-border bg-background pl-8 pr-8 text-xs text-foreground"
          />
          {searchInput && (
            <button
              type="button"
              onClick={() => setSearchInput("")}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>

        {/* 多维过滤网格 */}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {mode === "course" && mountedSets.length > 0 && (
            <select
              aria-label={t("exam.workbench.filterProblemSet")}
              value={selectedSetId}
              onChange={(e) => {
                setSelectedSetId(e.target.value);
                setSelectedSectionId("");
              }}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allProblemSets")}</option>
              {mountedSets
                .filter((m) => !m.is_unavailable)
                .map((m) => (
                  <option key={m.problem_set_id} value={m.problem_set_id}>
                    {m.is_default ? `${m.title} (${t("courseMount.defaultBadge")})` : m.title}
                  </option>
                ))}
            </select>
          )}

          {mode === "course" && chapters.length > 0 && (
            <select
              aria-label={t("exam.workbench.filterChapter")}
              value={selectedChapterId}
              onChange={(e) => setSelectedChapterId(e.target.value)}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allChapters")}</option>
              {chapters.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {"　".repeat(Math.min(ch.depth, 3))}
                  {ch.title}
                </option>
              ))}
            </select>
          )}

          {availableSections.length > 0 && (
            <select
              aria-label={t("exam.workbench.filterSection")}
              value={selectedSectionId}
              onChange={(e) => setSelectedSectionId(e.target.value)}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allSections")}</option>
              {availableSections.map((sec) => (
                <option key={sec.id} value={sec.id}>
                  {sec.title}
                </option>
              ))}
            </select>
          )}

          <select
            aria-label={t("bank.questionType")}
            value={questionType}
            onChange={(e) => setQuestionType(e.target.value)}
            className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
          >
            <option value="all">{t("exam.workbench.allQuestionTypes")}</option>
            {QUESTION_TYPE_OPTIONS.map((qt) => (
              <option key={qt} value={qt}>
                {getQuestionTypeLabel(qt, t)}
              </option>
            ))}
          </select>

          <select
            aria-label={t("exam.workbench.filterDifficulty")}
            value={difficultyLayer}
            onChange={(e) => setDifficultyLayer(e.target.value)}
            className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
          >
            <option value="all">{t("exam.workbench.allDifficulties")}</option>
            <option value="1">{t("bank.difficulty.1")}</option>
            <option value="2">{t("bank.difficulty.2")}</option>
            <option value="3">{t("bank.difficulty.3")}</option>
          </select>

          <select
            aria-label={t("exam.sourcePriorityFilter")}
            value={sourcePriority}
            onChange={(e) => setSourcePriority(e.target.value as "all" | SourcePriority)}
            className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
          >
            <option value="all">{t("exam.workbench.allPriorities")}</option>
            {PRIORITY_OPTIONS.map((pr) => (
              <option key={pr} value={pr}>
                {t(`bank.priority.${pr}`)}
              </option>
            ))}
          </select>

          <select
            aria-label={t("exam.workbench.filterStatus")}
            value={attemptStatus}
            onChange={(e) => setAttemptStatus(e.target.value as UnifiedAttemptStatus)}
            className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
          >
            <option value="all">{t("exam.workbench.status.all")}</option>
            <option value="unanswered">{t("exam.workbench.status.unanswered")}</option>
            <option value="wrong_ever">{t("exam.workbench.status.wrong_ever")}</option>
            <option value="attempted">{t("exam.workbench.status.attempted")}</option>
          </select>

          {mode === "course" && concepts.length > 0 && (
            <select
              aria-label={t("exam.workbench.filterConcept")}
              value={selectedConcept}
              onChange={(e) => setSelectedConcept(e.target.value)}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allConcepts")}</option>
              {concepts.map((c) => (
                <option key={c.id} value={c.name}>
                  {c.name}
                </option>
              ))}
            </select>
          )}

          {mode === "problem_set" && (problemSet?.knowledge_points?.length ?? 0) > 0 && (
            <select
              aria-label={t("exam.workbench.filterConcept")}
              value={selectedConcept}
              onChange={(e) => setSelectedConcept(e.target.value)}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allConcepts")}</option>
              {(problemSet?.knowledge_points ?? []).map((kp) => (
                <option key={kp} value={kp}>
                  {kp}
                </option>
              ))}
            </select>
          )}

          {mode === "course" && sourceLabels.length > 0 && (
            <select
              aria-label={t("bank.sourceLabelTitle")}
              value={selectedSourceLabel}
              onChange={(e) => setSelectedSourceLabel(e.target.value)}
              className="h-8 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="">{t("exam.workbench.allSourceLabels")}</option>
              {sourceLabels.map((lbl) => (
                <option key={lbl.label} value={lbl.label}>
                  {lbl.label} ({lbl.count})
                </option>
              ))}
            </select>
          )}
        </div>
      </div>

      {/* 题目列表区 */}
      <div className="flex-1 overflow-y-auto max-h-[68vh] divide-y divide-border/50">
        {loading ? (
          <div className="p-8 text-center text-xs text-muted-foreground">
            {t("common.loading")}
          </div>
        ) : error ? (
          <div className="p-4 text-xs text-destructive">{error}</div>
        ) : visibleItems.length === 0 ? (
          <div className="p-8 text-center text-xs text-muted-foreground">
            {t("exam.workbench.poolEmpty")}
          </div>
        ) : (
          visibleItems.map((item) => {
            const assigned = selectedSectionByProblemId.get(item.id);
            const checked = batchChecked.has(item.id);
            return (
              <div
                key={item.id}
                data-testid={`pool-item-${item.id}`}
                className={`flex items-start gap-2.5 p-3 text-xs transition-colors ${
                  assigned ? "bg-brand/5" : "hover:bg-muted/30"
                }`}
              >
                <input
                  type="checkbox"
                  disabled={Boolean(assigned)}
                  checked={checked}
                  onChange={() => toggleBatchCheck(item.id)}
                  className="mt-1 shrink-0"
                  aria-label={t("exam.workbench.selectForBatch")}
                />
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium text-foreground">
                      {getQuestionTypeLabel(item.question_type, t)}
                    </span>
                    <span className="rounded bg-muted/70 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                      L{item.difficulty_layer || 2}
                    </span>
                    {item.source_priority && (
                      <span className="rounded bg-brand/10 px-1.5 py-0.5 text-[10px] text-brand">
                        {t(`bank.priority.${item.source_priority}`)}
                      </span>
                    )}
                    {item.problem_set_title && mode === "course" && (
                      <span className="truncate max-w-[140px] rounded border border-border/60 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                        {item.problem_set_title}
                      </span>
                    )}
                    {item.chapter_title && (
                      <span className="truncate max-w-[140px] text-[10px] text-muted-foreground">
                        · {item.chapter_title}
                      </span>
                    )}
                    {item.total_attempts > 0 && item.accuracy != null && (
                      <span className="text-[10px] text-muted-foreground">
                        · {Math.round(item.accuracy * 100)}% ({item.total_attempts})
                      </span>
                    )}
                  </div>
                  <div className="text-foreground">
                    <MarkdownRenderer
                      content={item.question}
                      inline
                      className="line-clamp-3 text-xs leading-relaxed"
                    />
                  </div>
                  {assigned && (
                    <div className="inline-flex items-center gap-1 rounded-full bg-brand/15 px-2 py-0.5 text-[10px] font-medium text-brand">
                      <Check className="size-3" />
                      {tf("exam.workbench.inSectionBadge", { title: assigned.sectionTitle })}
                    </div>
                  )}
                </div>
                <div className="shrink-0">
                  {assigned ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      onClick={() => onRemoveProblem(item.id)}
                      className="h-7 px-2 text-[11px] text-destructive hover:text-destructive"
                    >
                      {t("exam.workbench.removeFromPaperBtn")}
                    </Button>
                  ) : (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => onAddProblems([bankItemToWorkbenchProblem(item)])}
                      className="h-7 px-2 text-[11px] gap-1"
                    >
                      <Plus className="size-3" />
                      {t("exam.workbench.addToSectionBtn")}
                    </Button>
                  )}
                </div>
              </div>
            );
          })
        )}

        {hasMore && (
          <div className="p-3 text-center">
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={loadingMore}
              onClick={() => void fetchPool(offset + PAGE_SIZE, true)}
            >
              {loadingMore
                ? t("common.loading")
                : tf("exam.workbench.loadMoreBtn", { remaining: total - items.length })}
            </Button>
          </div>
        )}
      </div>

      {/* 吸底批量加入操作栏 */}
      {batchChecked.size > 0 && (
        <div className="flex items-center justify-between gap-2 border-t border-brand/30 bg-brand/10 px-4 py-2.5 text-xs">
          <span className="font-medium text-brand">
            {tf("exam.workbench.batchSelectedCount", { count: batchChecked.size })}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => setBatchChecked(new Set())}
              className="h-7 text-xs"
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={handleBatchAdd}
              className="h-7 text-xs gap-1"
            >
              <Plus className="size-3" />
              {tf("exam.workbench.batchAddToActiveBtn", { title: activeSectionTitle })}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
