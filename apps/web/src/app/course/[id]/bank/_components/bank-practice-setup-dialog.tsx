"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Loader2, Play, RotateCcw, X } from "lucide-react";
import {
  buildQuestionBankPracticeSet,
  type BankAttemptStatus,
  type BankPracticeOrder,
  type BankPracticeSetRequest,
  type CourseConceptItem,
  type QuestionBankItem,
  type QuestionBankSummary,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";
import { filterAndOrderGuestPracticeItems } from "@/lib/guest-local-store";
import {
  getQuestionTypeConfig,
  getQuestionTypeLabel,
  PRACTICE_QUESTION_TYPE_ORDER,
} from "@/lib/question-types";

const QUESTION_TYPE_OPTIONS = PRACTICE_QUESTION_TYPE_ORDER;

const SOURCE_PRIORITY_OPTIONS: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

const DIFFICULTY_OPTIONS: Array<1 | 2 | 3> = [1, 2, 3];
const LIMIT_OPTIONS = [10, 20, 30, 50, 200] as const;
const ACCURACY_THRESHOLDS = [0.6, 0.7, 0.8] as const;
/** 访客本地筛选需拉取全量候选池（服务端上限 1000），否则超过上限的题目的已答/曾答错记录会被截断丢失。 */
const GUEST_LOCAL_FILTER_POOL_LIMIT = 1000;

export interface BankPracticeInitialFilters {
  chapterId: string;
  conceptFilter: string;
  questionType: string;
  difficulty: string;
  sourcePriority: "all" | SourcePriority;
  sourceLabelFilter: string;
  includeStaging: boolean;
  search: string;
}

interface BankPracticeSetupDialogProps {
  open: boolean;
  courseId: string;
  isGuest?: boolean;
  summary: QuestionBankSummary | null;
  chapters: Array<{ id: string; label: string }>;
  concepts: CourseConceptItem[];
  sourceLabels: SourceLabelItem[];
  selectedIds: Set<string>;
  initialFilters: BankPracticeInitialFilters;
  onClose: () => void;
  onStartPractice: (items: QuestionBankItem[]) => void;
}

function toggleArrayItem<T>(list: T[], item: T): T[] {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}

export function BankPracticeSetupDialog({
  open,
  courseId,
  isGuest = false,
  summary,
  chapters,
  concepts,
  sourceLabels,
  selectedIds,
  initialFilters,
  onClose,
  onStartPractice,
}: BankPracticeSetupDialogProps) {
  const t = useT();

  const [scopeMode, setScopeMode] = useState<"filters" | "selected">("filters");
  const [questionTypes, setQuestionTypes] = useState<string[]>([]);
  const [sourcePriorities, setSourcePriorities] = useState<SourcePriority[]>([]);
  const [difficultyLayers, setDifficultyLayers] = useState<Array<1 | 2 | 3>>([]);
  const [chapterIds, setChapterIds] = useState<string[]>([]);
  const [selectedConcepts, setSelectedConcepts] = useState<string[]>([]);
  const [selectedLabels, setSelectedLabels] = useState<string[]>([]);
  const [attemptStatus, setAttemptStatus] = useState<BankAttemptStatus>("all");
  const [accuracyThreshold, setAccuracyThreshold] = useState<number>(0.6);
  const [order, setOrder] = useState<BankPracticeOrder>("random");
  const [limit, setLimit] = useState<number>(20);
  const [includeStaging, setIncludeStaging] = useState<boolean>(false);
  const [search, setSearch] = useState<string>("");

  const [preview, setPreview] = useState<{
    totalMatched: number;
    selectedCount: number;
    excludedUngradable: number;
  } | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [starting, setStarting] = useState(false);

  const wasOpenRef = useRef(false);
  const requestIdRef = useRef(0);
  const selectedIdsSnapshotRef = useRef<string[]>([]);

  // 仅在 open 从 false -> true 时初始化本地 state，防止父组件重渲染触发无限重拉
  useEffect(() => {
    if (open && !wasOpenRef.current) {
      const snapIds = Array.from(selectedIds);
      selectedIdsSnapshotRef.current = snapIds;
      setScopeMode(snapIds.length > 0 ? "selected" : "filters");
      setQuestionTypes(
        initialFilters.questionType &&
          initialFilters.questionType !== "all" &&
          !(isGuest && !getQuestionTypeConfig(initialFilters.questionType).guestPracticeAllowed)
          ? [initialFilters.questionType]
          : [],
      );
      setSourcePriorities(
        initialFilters.sourcePriority && initialFilters.sourcePriority !== "all"
          ? [initialFilters.sourcePriority]
          : [],
      );
      const diffNum = Number(initialFilters.difficulty);
      setDifficultyLayers(
        diffNum === 1 || diffNum === 2 || diffNum === 3 ? [diffNum] : [],
      );
      setChapterIds(initialFilters.chapterId ? [initialFilters.chapterId] : []);
      setSelectedConcepts(initialFilters.conceptFilter ? [initialFilters.conceptFilter] : []);
      setSelectedLabels(initialFilters.sourceLabelFilter ? [initialFilters.sourceLabelFilter] : []);
      setAttemptStatus("all");
      setAccuracyThreshold(0.6);
      setOrder("random");
      setLimit(20);
      setIncludeStaging(initialFilters.includeStaging);
      setSearch(initialFilters.search);
      setPreview(null);
      setStarting(false);
    }
    wasOpenRef.current = open;
  }, [open, initialFilters, isGuest, selectedIds]);

  const requestPayload: BankPracticeSetRequest = useMemo(() => {
    if (scopeMode === "selected") {
      return {
        problem_ids: selectedIdsSnapshotRef.current,
        include_staging: true,
        exclude_ungradable: true,
        order,
        limit: Math.max(limit, selectedIdsSnapshotRef.current.length || 20),
      };
    }
    return {
      content_node_ids: chapterIds.length > 0 ? chapterIds : undefined,
      include_descendants: true,
      concepts: selectedConcepts.length > 0 ? selectedConcepts : undefined,
      question_types: questionTypes.length > 0 ? questionTypes : undefined,
      difficulty_layers: difficultyLayers.length > 0 ? difficultyLayers : undefined,
      source_priorities: sourcePriorities.length > 0 ? sourcePriorities : undefined,
      source_labels: selectedLabels.length > 0 ? selectedLabels : undefined,
      attempt_status: attemptStatus,
      accuracy_threshold: accuracyThreshold,
      include_staging: includeStaging,
      exclude_ungradable: true,
      q: search.trim() || undefined,
      order,
      limit,
    };
  }, [
    scopeMode,
    chapterIds,
    selectedConcepts,
    questionTypes,
    difficultyLayers,
    sourcePriorities,
    selectedLabels,
    attemptStatus,
    accuracyThreshold,
    includeStaging,
    search,
    order,
    limit,
  ]);

  const payloadKey = useMemo(() => JSON.stringify(requestPayload), [requestPayload]);
  const needsGuestLocalFiltering =
    isGuest && (attemptStatus !== "all" || order === "lowest_accuracy");

  // 防抖 250ms 实时预览命中题数，并用递增 requestIdRef 防止旧响应覆盖新状态
  useEffect(() => {
    if (!open) return;
    const reqId = ++requestIdRef.current;
    const timer = setTimeout(() => {
      setPreviewLoading(true);
      const parsed = JSON.parse(payloadKey) as BankPracticeSetRequest;
      const previewReq: BankPracticeSetRequest = needsGuestLocalFiltering
        ? {
            ...parsed,
            attempt_status: "all",
            order: "default",
            limit: GUEST_LOCAL_FILTER_POOL_LIMIT,
            preview_only: false,
          }
        : { ...parsed, preview_only: true };

      buildQuestionBankPracticeSet(courseId, previewReq)
        .then((res) => {
          if (reqId !== requestIdRef.current) return;
          if (needsGuestLocalFiltering) {
            const localRes = filterAndOrderGuestPracticeItems(courseId, res.items, {
              attemptStatus: parsed.attempt_status ?? "all",
              accuracyThreshold: parsed.accuracy_threshold ?? 0.6,
              order: parsed.order ?? "default",
              limit: parsed.limit ?? 20,
            });
            setPreview({
              totalMatched: localRes.totalMatched,
              selectedCount: localRes.items.length,
              excludedUngradable: res.excluded_ungradable_count,
            });
          } else {
            setPreview({
              totalMatched: res.total_matched,
              selectedCount: res.selected_count,
              excludedUngradable: res.excluded_ungradable_count,
            });
          }
        })
        .catch(() => {
          if (reqId !== requestIdRef.current) return;
          setPreview(null);
        })
        .finally(() => {
          if (reqId === requestIdRef.current) setPreviewLoading(false);
        });
    }, 250);

    return () => {
      clearTimeout(timer);
    };
  }, [open, courseId, payloadKey, needsGuestLocalFiltering]);

  if (!open) return null;

  const selectedCountSnap = selectedIdsSnapshotRef.current.length;

  const handleResetFilters = () => {
    setQuestionTypes([]);
    setSourcePriorities([]);
    setDifficultyLayers([]);
    setChapterIds([]);
    setSelectedConcepts([]);
    setSelectedLabels([]);
    setAttemptStatus("all");
    setAccuracyThreshold(0.6);
    setIncludeStaging(false);
    setSearch("");
  };

  const handleStart = async () => {
    if (starting) return;
    setStarting(true);
    try {
      const startReq: BankPracticeSetRequest = needsGuestLocalFiltering
        ? {
            ...requestPayload,
            attempt_status: "all",
            order: "default",
            limit: GUEST_LOCAL_FILTER_POOL_LIMIT,
            preview_only: false,
          }
        : {
            ...requestPayload,
            preview_only: false,
          };
      const res = await buildQuestionBankPracticeSet(courseId, startReq);
      const pickedItems = needsGuestLocalFiltering
        ? filterAndOrderGuestPracticeItems(courseId, res.items, {
            attemptStatus: requestPayload.attempt_status ?? "all",
            accuracyThreshold: requestPayload.accuracy_threshold ?? 0.6,
            order: requestPayload.order ?? "default",
            limit: requestPayload.limit ?? 20,
          }).items
        : res.items;

      if (pickedItems.length === 0) {
        toast.info(t("bank.practice.emptyMatched"));
        return;
      }
      onStartPractice(pickedItems);
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.practice.startFailed"));
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4">
      <div
        data-testid="bank-practice-setup-dialog"
        className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-2xl border border-border bg-card shadow-2xl overflow-hidden text-xs"
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3.5 shrink-0">
          <div>
            <h3 className="text-sm font-semibold text-foreground">{t("bank.practice.setupTitle")}</h3>
            <p className="text-[11px] text-muted-foreground mt-0.5">
              {isGuest ? t("bank.practice.guestSetupSubtitle") : t("bank.practice.setupSubtitle")}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("bank.detail.close")}
            className="rounded-lg p-1 text-muted-foreground hover:bg-muted"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {selectedCountSnap > 0 && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/70 bg-muted/20 p-2.5">
              <button
                type="button"
                onClick={() => setScopeMode("filters")}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  scopeMode === "filters"
                    ? "bg-brand text-brand-foreground"
                    : "border border-border bg-background text-muted-foreground hover:text-foreground"
                }`}
              >
                {t("bank.practice.scopeByFilters")}
              </button>
              <button
                type="button"
                onClick={() => setScopeMode("selected")}
                className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                  scopeMode === "selected"
                    ? "bg-brand text-brand-foreground"
                    : "border border-border bg-background text-muted-foreground hover:text-foreground"
                }`}
              >
                {t("bank.practice.scopeSelectedOnly").replace("{count}", String(selectedCountSnap))}
              </button>
            </div>
          )}

          {scopeMode === "filters" && (
            <>
              {/* 题型多选 */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-foreground">{t("bank.filter.type")}</span>
                  <button
                    type="button"
                    onClick={handleResetFilters}
                    className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
                  >
                    <RotateCcw className="size-3" />
                    {t("bank.practice.resetFilters")}
                  </button>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {QUESTION_TYPE_OPTIONS.filter(
                    (qt) => !isGuest || getQuestionTypeConfig(qt).guestPracticeAllowed,
                  ).map((qt) => {
                    const active = questionTypes.includes(qt);
                    const count = summary?.by_type?.[qt] ?? 0;
                    return (
                      <button
                        key={qt}
                        type="button"
                        onClick={() => setQuestionTypes((prev) => toggleArrayItem(prev, qt))}
                        className={`rounded-full px-2.5 py-1 text-xs transition-colors border ${
                          active
                            ? "border-brand bg-brand/15 text-brand font-medium"
                            : "border-border bg-background text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {getQuestionTypeLabel(qt, t)}
                        {count > 0 ? ` (${count})` : ""}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* 来源优先级多选 */}
              <div className="space-y-1.5">
                <span className="font-medium text-foreground block">{t("bank.filter.priority")}</span>
                <div className="flex flex-wrap gap-1.5">
                  {SOURCE_PRIORITY_OPTIONS.map((sp) => {
                    const active = sourcePriorities.includes(sp);
                    const count = summary?.by_priority?.[sp] ?? 0;
                    return (
                      <button
                        key={sp}
                        type="button"
                        onClick={() => setSourcePriorities((prev) => toggleArrayItem(prev, sp))}
                        className={`rounded-full px-2.5 py-1 text-xs transition-colors border ${
                          active
                            ? "border-brand bg-brand/15 text-brand font-medium"
                            : "border-border bg-background text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {t(`bank.priority.${sp}`)}
                        {count > 0 ? ` (${count})` : ""}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* 难度多选 */}
              <div className="space-y-1.5">
                <span className="font-medium text-foreground block">{t("bank.filter.difficulty")}</span>
                <div className="flex flex-wrap gap-1.5">
                  {DIFFICULTY_OPTIONS.map((lvl) => {
                    const active = difficultyLayers.includes(lvl);
                    const count = summary?.by_difficulty?.[String(lvl)] ?? 0;
                    return (
                      <button
                        key={lvl}
                        type="button"
                        onClick={() => setDifficultyLayers((prev) => toggleArrayItem(prev, lvl))}
                        className={`rounded-full px-2.5 py-1 text-xs transition-colors border ${
                          active
                            ? "border-brand bg-brand/15 text-brand font-medium"
                            : "border-border bg-background text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {t(`bank.difficulty.${lvl}`)}
                        {count > 0 ? ` (${count})` : ""}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* 章节 / 知识点 / 出处标签多选 */}
              <div className="grid gap-3 sm:grid-cols-3">
                {chapters.length > 0 && (
                  <div className="space-y-1.5">
                    <span className="font-medium text-foreground block">{t("bank.filter.chapter")}</span>
                    <select
                      value=""
                      onChange={(e) => {
                        const val = e.target.value;
                        if (val) setChapterIds((prev) => (prev.includes(val) ? prev : [...prev, val]));
                      }}
                      className="w-full rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs"
                    >
                      <option value="">+ {t("bank.practice.addChapter")}</option>
                      {chapters.map((ch) => (
                        <option key={ch.id} value={ch.id}>
                          {ch.label}
                        </option>
                      ))}
                    </select>
                    {chapterIds.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {chapterIds.map((id) => {
                          const label = chapters.find((c) => c.id === id)?.label ?? id;
                          return (
                            <span
                              key={id}
                              className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px]"
                            >
                              <span className="truncate max-w-[110px]">{label}</span>
                              <button
                                type="button"
                                onClick={() => setChapterIds((prev) => prev.filter((x) => x !== id))}
                                className="text-muted-foreground hover:text-foreground"
                              >
                                ×
                              </button>
                            </span>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {concepts.length > 0 && (
                  <div className="space-y-1.5">
                    <span className="font-medium text-foreground block">{t("bank.filter.concept")}</span>
                    <select
                      value=""
                      onChange={(e) => {
                        const val = e.target.value;
                        if (val) {
                          setSelectedConcepts((prev) => (prev.includes(val) ? prev : [...prev, val]));
                        }
                      }}
                      className="w-full rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs"
                    >
                      <option value="">+ {t("bank.practice.addConcept")}</option>
                      {concepts.map((c) => (
                        <option key={c.id} value={c.name}>
                          {c.name}
                        </option>
                      ))}
                    </select>
                    {selectedConcepts.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {selectedConcepts.map((name) => (
                          <span
                            key={name}
                            className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px]"
                          >
                            <span className="truncate max-w-[110px]">{name}</span>
                            <button
                              type="button"
                              onClick={() =>
                                setSelectedConcepts((prev) => prev.filter((x) => x !== name))
                              }
                              className="text-muted-foreground hover:text-foreground"
                            >
                              ×
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {sourceLabels.length > 0 && (
                  <div className="space-y-1.5">
                    <span className="font-medium text-foreground block">{t("bank.sourceLabelTitle")}</span>
                    <select
                      value=""
                      onChange={(e) => {
                        const val = e.target.value;
                        if (val) {
                          setSelectedLabels((prev) => (prev.includes(val) ? prev : [...prev, val]));
                        }
                      }}
                      className="w-full rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs"
                    >
                      <option value="">+ {t("bank.practice.addSourceLabel")}</option>
                      {sourceLabels.map((sl) => (
                        <option key={sl.label} value={sl.label}>
                          {sl.label} ({sl.count})
                        </option>
                      ))}
                    </select>
                    {selectedLabels.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {selectedLabels.map((lbl) => (
                          <span
                            key={lbl}
                            className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px]"
                          >
                            <span className="truncate max-w-[110px]">{lbl}</span>
                            <button
                              type="button"
                              onClick={() =>
                                setSelectedLabels((prev) => prev.filter((x) => x !== lbl))
                              }
                              className="text-muted-foreground hover:text-foreground"
                            >
                              ×
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* 作答状态 */}
              <div className="space-y-1.5">
                <span className="font-medium text-foreground block">
                  {t("bank.practice.attemptStatusLabel")}
                </span>
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    ["all", "unanswered", "wrong_ever", "low_accuracy", "attempted"] as const
                  ).map((st) => (
                    <button
                      key={st}
                      type="button"
                      onClick={() => setAttemptStatus(st)}
                      className={`rounded-full px-2.5 py-1 text-xs border transition-colors ${
                        attemptStatus === st
                          ? "border-brand bg-brand/15 text-brand font-medium"
                          : "border-border bg-background text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {t(`bank.practice.status.${st}`)}
                    </button>
                  ))}
                  {attemptStatus === "low_accuracy" && (
                    <select
                      value={String(accuracyThreshold)}
                      onChange={(e) => setAccuracyThreshold(Number(e.target.value))}
                      className="rounded-lg border border-border bg-background px-2 py-1 text-xs"
                    >
                      {ACCURACY_THRESHOLDS.map((th) => (
                        <option key={th} value={String(th)}>
                          &lt; {Math.round(th * 100)}%
                        </option>
                      ))}
                    </select>
                  )}
                </div>
              </div>

              {/* 关键词与含草稿 */}
              <div className="flex flex-wrap items-center gap-3">
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder={t("bank.filter.searchPlaceholder")}
                  className="flex-1 min-w-[180px] rounded-xl border border-border bg-background px-3 py-1.5 text-xs"
                />
                <label className="inline-flex items-center gap-1.5 text-muted-foreground cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={includeStaging}
                    onChange={(e) => setIncludeStaging(e.target.checked)}
                  />
                  {t("bank.filter.includeStaging")}
                </label>
              </div>
            </>
          )}

          {/* 排序与题量 */}
          <div className="grid gap-3 sm:grid-cols-2 border-t border-border/60 pt-3">
            <div className="space-y-1.5">
              <span className="font-medium text-foreground block">{t("bank.practice.orderLabel")}</span>
              <select
                value={order}
                onChange={(e) => setOrder(e.target.value as BankPracticeOrder)}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs"
              >
                <option value="random">{t("bank.practice.order.random")}</option>
                <option value="default">{t("bank.practice.order.default")}</option>
                <option value="lowest_accuracy">{t("bank.practice.order.lowest_accuracy")}</option>
                <option value="difficulty_asc">{t("bank.practice.order.difficulty_asc")}</option>
                <option value="difficulty_desc">{t("bank.practice.order.difficulty_desc")}</option>
              </select>
            </div>
            {scopeMode === "filters" && (
              <div className="space-y-1.5">
                <span className="font-medium text-foreground block">{t("bank.practice.limitLabel")}</span>
                <div className="flex flex-wrap gap-1.5">
                  {LIMIT_OPTIONS.map((cnt) => (
                    <button
                      key={cnt}
                      type="button"
                      onClick={() => setLimit(cnt)}
                      className={`rounded-full px-2.5 py-1 text-xs border transition-colors ${
                        limit === cnt
                          ? "border-brand bg-brand/15 text-brand font-medium"
                          : "border-border bg-background text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {cnt === 200 ? t("bank.practice.limitAll") : String(cnt)}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* 底部实时预览计数与启动按钮 */}
        <div className="border-t border-border bg-muted/20 px-5 py-3 flex flex-wrap items-center justify-between gap-2 shrink-0">
          <div className="text-xs text-muted-foreground">
            {previewLoading ? (
              <span className="inline-flex items-center gap-1.5">
                <Loader2 className="size-3.5 animate-spin" />
                {t("bank.practice.previewLoading")}
              </span>
            ) : preview ? (
              <span>
                {t("bank.practice.previewSummary")
                  .replace("{matched}", String(preview.totalMatched))
                  .replace("{selected}", String(preview.selectedCount))}
                {preview.excludedUngradable > 0
                  ? ` ${t("bank.practice.previewExcludedSuffix").replace(
                      "{count}",
                      String(preview.excludedUngradable),
                    )}`
                  : ""}
              </span>
            ) : null}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="h-9 rounded-full border border-border px-4 text-xs text-muted-foreground hover:bg-muted"
            >
              {t("bank.detail.close")}
            </button>
            <button
              type="button"
              disabled={starting || (preview !== null && preview.selectedCount === 0)}
              onClick={() => void handleStart()}
              data-testid="bank-practice-start-confirm"
              className="inline-flex items-center gap-1.5 h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
            >
              {starting ? <Loader2 className="size-3.5 animate-spin" /> : <Play className="size-3.5" />}
              {t("bank.practice.startAction")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
