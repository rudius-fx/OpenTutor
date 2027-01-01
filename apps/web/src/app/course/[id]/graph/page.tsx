"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  Calendar,
  GitMerge,
  List,
  Network,
  Pause,
  Play,
  RefreshCw,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { GraphView } from "@/components/sections/analytics/graph-view";
import {
  applyConceptSrsAction,
  deleteCourseConcept,
  extractCourseConcepts,
  listCourseConcepts,
  mergeCourseConcepts,
  renameCourseConcept,
  syncFlashcardsByConcepts,
  updateCourse,
  type Course,
  type CourseConceptItem,
  type CourseConceptMetrics,
} from "@/lib/api";
import { useCourseStore } from "@/store/course";
import { useT } from "@/lib/i18n-context";

const RETENTION_OPTIONS: Array<{ value: number | null; labelKey?: string; label?: string }> = [
  { value: null, labelKey: "concepts.strategy.followGlobal" },
  { value: 0.8, label: "80%" },
  { value: 0.85, label: "85%" },
  { value: 0.9, label: "90%" },
  { value: 0.95, label: "95%" },
];

const CARDS_PER_CONCEPT_OPTIONS = [1, 2, 3] as const;

function CourseConceptWorkspace({
  courseId,
  isGuest = false,
  canEditCourse = true,
}: {
  courseId: string;
  isGuest?: boolean;
  canEditCourse?: boolean;
}) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const courses = useCourseStore((s) => s.courses);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);
  const course: Course | undefined = useMemo(
    () => courses.find((c) => c.id === courseId),
    [courses, courseId],
  );

  const [viewMode, setViewMode] = useState<"graph" | "list">("graph");
  const [concepts, setConcepts] = useState<CourseConceptItem[]>([]);
  const [metrics, setMetrics] = useState<CourseConceptMetrics | null>(null);
  const [loading, setLoading] = useState(true);
  const [extracting, setExtracting] = useState(false);
  const [search, setSearch] = useState("");
  const [selectedChapterId, setSelectedChapterId] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [graphRefreshKey, setGraphRefreshKey] = useState(0);

  // 编辑 / 合并 / 调期状态
  const [renameDraft, setRenameDraft] = useState("");
  const [descDraft, setDescDraft] = useState("");
  const [mergeTargetId, setMergeTargetId] = useState("");
  const [rescheduleDate, setRescheduleDate] = useState("");
  const [acting, setActing] = useState(false);
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [syncingConceptCards, setSyncingConceptCards] = useState(false);

  const loadConcepts = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listCourseConcepts(courseId);
      setConcepts(res.concepts);
      setMetrics(res.metrics);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tRef.current("concepts.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [courseId]);

  useEffect(() => {
    void loadConcepts();
  }, [loadConcepts]);

  const selectedConcept = useMemo(
    () => concepts.find((c) => c.id === selectedId) ?? null,
    [concepts, selectedId],
  );

  useEffect(() => {
    if (selectedConcept) {
      setRenameDraft(selectedConcept.name);
      setDescDraft(selectedConcept.description ?? "");
      setRescheduleDate(selectedConcept.mastery?.due_date ?? "");
      setMergeTargetId("");
    }
  }, [selectedConcept]);

  const chapterOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const c of concepts) {
      for (const a of c.anchors) {
        if (a.content_node_id && a.chapter_title && !map.has(a.content_node_id)) {
          map.set(a.content_node_id, a.chapter_title);
        }
      }
    }
    return [...map.entries()].map(([id, title]) => ({ id, title }));
  }, [concepts]);

  const chapterAllowedIds = useMemo(() => {
    if (!selectedChapterId) return null;
    const ids = new Set<string>();
    for (const c of concepts) {
      if (
        c.content_node_id === selectedChapterId ||
        c.anchors.some((a) => a.content_node_id === selectedChapterId)
      ) {
        ids.add(c.id);
      }
    }
    return ids;
  }, [concepts, selectedChapterId]);

  const filteredConcepts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return concepts.filter((c) => {
      if (chapterAllowedIds && !chapterAllowedIds.has(c.id)) return false;
      if (!q) return true;
      return (
        c.name.toLowerCase().includes(q) ||
        (c.description ?? "").toLowerCase().includes(q) ||
        c.anchors.some((a) => (a.chapter_title ?? "").toLowerCase().includes(q))
      );
    });
  }, [concepts, search, chapterAllowedIds]);

  const conceptSchedulingEnabled = Boolean(course?.metadata?.concept_scheduling_enabled);
  const courseRetention =
    typeof course?.metadata?.desired_retention === "number"
      ? course.metadata.desired_retention
      : null;
  const courseCardsPerConcept =
    typeof course?.metadata?.flashcards_per_concept === "number"
      ? course.metadata.flashcards_per_concept
      : 2;

  const handleUpdateCoursePolicy = async (patch: {
    concept_scheduling_enabled?: boolean;
    desired_retention?: number | null;
    flashcards_per_concept?: number | null;
  }) => {
    setSavingPolicy(true);
    try {
      await updateCourse(courseId, { metadata: patch });
      await fetchCourses();
      toast.success(t("concepts.strategy.saved"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.strategy.saveFailed"));
    } finally {
      setSavingPolicy(false);
    }
  };

  const handleSyncSingleConceptFlashcards = async (conceptId: string) => {
    if (syncingConceptCards) return;
    setSyncingConceptCards(true);
    try {
      const res = await syncFlashcardsByConcepts({
        course_id: courseId,
        concept_ids: [conceptId],
      });
      if (res.status === "up_to_date") {
        toast.success(t("flashcard.syncByConceptsUpToDate"));
      } else if (res.created_count > 0) {
        toast.success(
          t("flashcard.syncByConceptsDone")
            .replace("{concepts}", String(res.generated_concepts.length))
            .replace("{cards}", String(res.created_count)),
        );
      }
      await loadConcepts();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("flashcard.syncByConceptsFailed"));
    } finally {
      setSyncingConceptCards(false);
    }
  };

  const handleExtract = async () => {
    setExtracting(true);
    try {
      const res = await extractCourseConcepts(courseId, { maxNodes: 15, maxConceptsPerRun: 40 });
      toast.success(
        t("concepts.extractSuccess")
          .replace("{created}", String(res.concepts_created))
          .replace("{reused}", String(res.concepts_reused)),
      );
      await loadConcepts();
      setGraphRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.extractFailed"));
    } finally {
      setExtracting(false);
    }
  };

  const handleRename = async () => {
    if (!selectedConcept || !renameDraft.trim()) return;
    setActing(true);
    try {
      await renameCourseConcept(courseId, selectedConcept.id, {
        name: renameDraft.trim(),
        description: descDraft.trim() || null,
      });
      toast.success(t("concepts.renamed"));
      await loadConcepts();
      setGraphRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleMerge = async () => {
    if (!selectedConcept || !mergeTargetId || mergeTargetId === selectedConcept.id) return;
    setActing(true);
    try {
      await mergeCourseConcepts(courseId, [selectedConcept.id], mergeTargetId);
      toast.success(t("concepts.merged"));
      setSelectedId(mergeTargetId);
      await loadConcepts();
      setGraphRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleDelete = async () => {
    if (!selectedConcept) return;
    setActing(true);
    try {
      await deleteCourseConcept(courseId, selectedConcept.id);
      toast.success(t("concepts.deleted"));
      setSelectedId(null);
      await loadConcepts();
      setGraphRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  const handleSrsAction = async (
    action: "easy" | "suspend" | "resume" | "reschedule",
    extra?: { due_date?: string; offset_days?: number },
  ) => {
    if (!selectedConcept) return;
    setActing(true);
    try {
      const res = await applyConceptSrsAction(courseId, selectedConcept.id, {
        action,
        ...extra,
      });
      if (res.skipped_same_day) {
        toast.info(t("concepts.srs.skippedSameDay"));
      } else {
        toast.success(
          t("concepts.srs.updated").replace("{date}", res.due_date ?? "—"),
        );
      }
      await loadConcepts();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("concepts.actionFailed"));
    } finally {
      setActing(false);
    }
  };

  return (
    <div className="flex flex-col gap-4" data-testid="course-concepts-workspace">
      {/* 顶部工具栏与本课复习策略栏 */}
      <div className="rounded-2xl border border-border bg-card p-4 card-shadow flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3 justify-between">
          <div className="inline-flex rounded-xl border border-border bg-muted/40 p-1">
            <button
              type="button"
              onClick={() => setViewMode("graph")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                viewMode === "graph"
                  ? "bg-background text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              <Network className="size-3.5" />
              {t("concepts.view.graph")}
            </button>
            <button
              type="button"
              onClick={() => setViewMode("list")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                viewMode === "list"
                  ? "bg-background text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              <List className="size-3.5" />
              {t("concepts.view.list")} ({filteredConcepts.length})
            </button>
          </div>

          {chapterOptions.length > 0 && (
            <select
              value={selectedChapterId}
              onChange={(e) => setSelectedChapterId(e.target.value)}
              aria-label={t("concepts.filterByChapter")}
              className="rounded-xl border border-border bg-background px-3 py-1.5 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            >
              <option value="">
                {t("concepts.allChapters")} ({concepts.length})
              </option>
              {chapterOptions.map((ch) => (
                <option key={ch.id} value={ch.id}>
                  {ch.title}
                </option>
              ))}
            </select>
          )}

          <div className="flex flex-wrap items-center gap-2">
            {metrics && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {t("concepts.metricsSummary")
                  .replace("{total}", String(metrics.total_concepts))
                  .replace("{unextracted}", String(metrics.unextracted_content_nodes))}
              </span>
            )}
            {canEditCourse && (
              <button
                type="button"
                onClick={() => void handleExtract()}
                disabled={extracting}
                className="inline-flex items-center gap-1.5 rounded-full bg-brand px-3.5 py-1.5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-50"
              >
                <Sparkles className="size-3.5" />
                {extracting ? t("concepts.extracting") : t("concepts.extractAction")}
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                void loadConcepts();
                setGraphRefreshKey((k) => k + 1);
              }}
              className="inline-flex items-center gap-1 rounded-full border border-border px-3 py-1.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              <RefreshCw className="size-3.5" />
              {t("today.refresh")}
            </button>
          </div>
        </div>

        {/* 本课复习策略栏（仅课程所有者可修改课程元数据） */}
        {canEditCourse && (
          <div className="flex flex-wrap items-center gap-4 border-t border-border/60 pt-3 text-xs">
          <label className="inline-flex items-center gap-2 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={conceptSchedulingEnabled}
              disabled={savingPolicy}
              onChange={(e) =>
                void handleUpdateCoursePolicy({ concept_scheduling_enabled: e.target.checked })
              }
            />
            <span className="font-medium text-foreground">
              {t("concepts.strategy.conceptScheduling")}
            </span>
          </label>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-muted-foreground">{t("concepts.strategy.retentionLabel")}:</span>
            {RETENTION_OPTIONS.map((opt) => {
              const active =
                opt.value === null
                  ? courseRetention === null
                  : courseRetention !== null && Math.abs(courseRetention - opt.value) < 0.005;
              return (
                <button
                  key={opt.value ?? "global"}
                  type="button"
                  disabled={savingPolicy}
                  onClick={() => void handleUpdateCoursePolicy({ desired_retention: opt.value })}
                  className={`rounded-md px-2 py-1 text-[11px] transition-colors ${
                    active
                      ? "bg-primary text-primary-foreground font-medium"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                >
                  {opt.labelKey ? t(opt.labelKey) : opt.label}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-muted-foreground">
              {t("concepts.strategy.cardsPerConceptLabel")}:
            </span>
            {CARDS_PER_CONCEPT_OPTIONS.map((cnt) => {
              const active = courseCardsPerConcept === cnt;
              return (
                <button
                  key={cnt}
                  type="button"
                  disabled={savingPolicy}
                  onClick={() => void handleUpdateCoursePolicy({ flashcards_per_concept: cnt })}
                  className={`rounded-md px-2 py-1 text-[11px] transition-colors ${
                    active
                      ? "bg-primary text-primary-foreground font-medium"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                >
                  {t("concepts.strategy.cardsPerConceptOption").replace("{count}", String(cnt))}
                </button>
              );
            })}
          </div>
        </div>
        )}
      </div>

      {/* 主体：左侧图谱/列表 + 右侧概念详情与管理面板 */}
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="lg:col-span-2 rounded-2xl border border-border bg-card card-shadow overflow-hidden min-h-[520px] flex flex-col">
          {viewMode === "graph" ? (
            <div className="relative flex-1 h-[560px]">
              <GraphView
                key={graphRefreshKey}
                courseId={courseId}
                maxNodes={60}
                allowedNodeIds={chapterAllowedIds}
                selectedNodeId={selectedId}
                onSelectNodeId={setSelectedId}
              />
            </div>
          ) : (
            <div className="flex flex-col flex-1 p-4 gap-3">
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={t("concepts.searchPlaceholder")}
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
              />
              {loading ? (
                <div className="py-12 text-center text-xs text-muted-foreground">
                  {t("graph.loading")}
                </div>
              ) : filteredConcepts.length === 0 ? (
                <div className="py-12 text-center text-xs text-muted-foreground">
                  {t("concepts.emptyList")}
                </div>
              ) : (
                <ul className="divide-y divide-border/60 overflow-y-auto max-h-[500px]">
                  {filteredConcepts.map((c) => {
                    const active = c.id === selectedId;
                    const masteryPct = c.mastery
                      ? `${Math.round(c.mastery.mastery_score * 100)}%`
                      : "—";
                    return (
                      <li key={c.id}>
                        <button
                          type="button"
                          onClick={() => setSelectedId(c.id)}
                          className={`w-full px-3 py-2.5 text-left flex items-center justify-between gap-3 transition-colors ${
                            active ? "bg-brand/10" : "hover:bg-muted/40"
                          }`}
                        >
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <span className="truncate text-sm font-medium text-foreground">
                                {c.name}
                              </span>
                              {c.mastery?.review_suspended && (
                                <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                                  {t("concepts.badge.suspended")}
                                </span>
                              )}
                              {c.mastery?.needs_variant && (
                                <span className="rounded-full bg-warning-muted px-1.5 py-0.5 text-[10px] text-warning">
                                  {t("concepts.badge.needsVariant")}
                                </span>
                              )}
                            </div>
                            <p className="text-[11px] text-muted-foreground truncate">
                              {c.anchors[0]?.chapter_title ?? t("concepts.noChapter")} ·{" "}
                              {t("concepts.problemCount").replace("{count}", String(c.problem_count))} ·{" "}
                              {t("concepts.flashcardCount").replace(
                                "{count}",
                                String(c.flashcard_count ?? 0),
                              )}
                            </p>
                          </div>
                          <div className="shrink-0 text-right tabular-nums">
                            <div className="text-xs font-medium text-foreground">{masteryPct}</div>
                            <div className="text-[10px] text-muted-foreground">
                              {c.mastery?.due_date ?? "—"}
                            </div>
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}
        </div>

        {/* 右侧详情与管理抽屉 */}
        <aside className="rounded-2xl border border-border bg-card p-4 card-shadow flex flex-col gap-4">
          {!selectedConcept ? (
            <div className="flex-1 flex flex-col items-center justify-center text-center py-12 px-4">
              <p className="text-sm font-medium text-foreground">{t("concepts.drawer.emptyTitle")}</p>
              <p className="mt-1 text-xs text-muted-foreground">
                {t("concepts.drawer.emptyHint")}
              </p>
            </div>
          ) : (
            <>
              <div className="space-y-1">
                <h3 className="text-sm font-semibold text-foreground">{selectedConcept.name}</h3>
                {selectedConcept.description && (
                  <p className="text-xs text-muted-foreground">{selectedConcept.description}</p>
                )}
              </div>

              {/* 掌握度与排期概览 */}
              <div className="grid grid-cols-2 gap-2 rounded-xl bg-muted/30 p-3 text-xs tabular-nums">
                <div>
                  <span className="text-muted-foreground block text-[10px]">
                    {t("concepts.drawer.mastery")}
                  </span>
                  <span className="font-semibold">
                    {selectedConcept.mastery
                      ? `${Math.round(selectedConcept.mastery.mastery_score * 100)}%`
                      : "—"}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground block text-[10px]">
                    {t("concepts.drawer.stability")}
                  </span>
                  <span className="font-semibold">
                    {selectedConcept.mastery ? `${selectedConcept.mastery.stability_days}d` : "—"}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground block text-[10px]">
                    {t("concepts.drawer.dueDate")}
                  </span>
                  <span className="font-semibold">
                    {selectedConcept.mastery?.due_date ?? "—"}
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground block text-[10px]">
                    {t("concepts.drawer.problems")}
                  </span>
                  <span className="font-semibold">{selectedConcept.problem_count}</span>
                </div>
                <div>
                  <span className="text-muted-foreground block text-[10px]">
                    {t("concepts.drawer.flashcards")}
                  </span>
                  <span className="font-semibold">{selectedConcept.flashcard_count ?? 0}</span>
                </div>
              </div>

              {canEditCourse && (selectedConcept.flashcard_count ?? 0) === 0 && (
                <button
                  type="button"
                  disabled={syncingConceptCards}
                  onClick={() => void handleSyncSingleConceptFlashcards(selectedConcept.id)}
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-brand/40 bg-brand/10 px-3 py-1.5 text-xs font-medium text-brand hover:bg-brand/15 disabled:opacity-50"
                >
                  <Sparkles className="size-3.5" />
                  {syncingConceptCards
                    ? t("concepts.drawer.generatingFlashcards")
                    : t("concepts.drawer.generateFlashcards")}
                </button>
              )}

              {/* 原文锚点 */}
              {selectedConcept.anchors.length > 0 && (
                <div className="space-y-1.5">
                  <h4 className="text-[11px] font-medium text-muted-foreground">
                    {t("concepts.drawer.anchors")}
                  </h4>
                  <ul className="space-y-1.5 max-h-28 overflow-y-auto">
                    {selectedConcept.anchors.map((a) => (
                      <li
                        key={a.id}
                        className="rounded-lg bg-muted/20 px-2.5 py-1.5 text-[11px] text-muted-foreground"
                      >
                        <span className="font-medium text-foreground block">
                          {a.chapter_title ?? t("concepts.noChapter")}
                        </span>
                        {a.source_anchor && (
                          <span className="line-clamp-2">{a.source_anchor}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {/* 快捷 SRS 操作与手动调期（访客隐藏） */}
              {!isGuest && (
                <>
                  <div className="space-y-2 border-t border-border/60 pt-3">
                <h4 className="text-[11px] font-medium text-muted-foreground">
                  {t("concepts.drawer.scheduleActions")}
                </h4>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    disabled={acting}
                    onClick={() => void handleSrsAction("easy")}
                    className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs hover:bg-muted"
                  >
                    <Zap className="size-3" />
                    {t("concepts.srs.easy")}
                  </button>
                  {selectedConcept.mastery?.review_suspended ? (
                    <button
                      type="button"
                      disabled={acting}
                      onClick={() => void handleSrsAction("resume")}
                      className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs hover:bg-muted"
                    >
                      <Play className="size-3" />
                      {t("concepts.srs.resume")}
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={acting}
                      onClick={() => void handleSrsAction("suspend")}
                      className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs hover:bg-muted"
                    >
                      <Pause className="size-3" />
                      {t("concepts.srs.suspend")}
                    </button>
                  )}
                  {[1, 3, 7].map((d) => (
                    <button
                      key={d}
                      type="button"
                      disabled={acting}
                      onClick={() => void handleSrsAction("reschedule", { offset_days: d })}
                      className="rounded-lg border border-border px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
                    >
                      +{d}d
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-2">
                  <Calendar className="size-3.5 text-muted-foreground shrink-0" />
                  <input
                    type="date"
                    value={rescheduleDate}
                    onChange={(e) => setRescheduleDate(e.target.value)}
                    className="flex-1 rounded-lg border border-border bg-background px-2 py-1 text-xs"
                  />
                  <button
                    type="button"
                    disabled={acting || !rescheduleDate}
                    onClick={() =>
                      void handleSrsAction("reschedule", { due_date: rescheduleDate })
                    }
                    className="rounded-lg bg-brand px-2.5 py-1 text-xs font-medium text-brand-foreground disabled:opacity-40"
                  >
                    {t("concepts.srs.applyDate")}
                  </button>
                </div>
              </div>

              {/* 改名 / 合并 / 删除（仅课程所有者） */}
              {canEditCourse && (
              <div className="space-y-2 border-t border-border/60 pt-3">
                <h4 className="text-[11px] font-medium text-muted-foreground">
                  {t("concepts.drawer.manage")}
                </h4>
                <input
                  type="text"
                  value={renameDraft}
                  onChange={(e) => setRenameDraft(e.target.value)}
                  className="w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs"
                  placeholder={t("concepts.drawer.namePlaceholder")}
                />
                <input
                  type="text"
                  value={descDraft}
                  onChange={(e) => setDescDraft(e.target.value)}
                  className="w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs"
                  placeholder={t("concepts.drawer.descPlaceholder")}
                />
                <button
                  type="button"
                  disabled={acting || !renameDraft.trim()}
                  onClick={() => void handleRename()}
                  className="w-full rounded-lg border border-border py-1.5 text-xs font-medium hover:bg-muted disabled:opacity-40"
                >
                  {t("concepts.drawer.saveEdit")}
                </button>

                <div className="flex items-center gap-1.5 pt-1">
                  <select
                    value={mergeTargetId}
                    onChange={(e) => setMergeTargetId(e.target.value)}
                    className="flex-1 rounded-lg border border-border bg-background px-2 py-1 text-xs min-w-0"
                  >
                    <option value="">{t("concepts.drawer.mergePlaceholder")}</option>
                    {concepts
                      .filter((c) => c.id !== selectedConcept.id)
                      .map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                        </option>
                      ))}
                  </select>
                  <button
                    type="button"
                    disabled={acting || !mergeTargetId}
                    onClick={() => void handleMerge()}
                    className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs hover:bg-muted disabled:opacity-40 shrink-0"
                  >
                    <GitMerge className="size-3" />
                    {t("concepts.drawer.merge")}
                  </button>
                </div>

                <button
                  type="button"
                  disabled={acting}
                  onClick={() => void handleDelete()}
                  className="inline-flex items-center gap-1 text-xs text-destructive hover:underline pt-1"
                >
                  <Trash2 className="size-3" />
                  {t("concepts.drawer.delete")}
                </button>
              </div>
              )}
                </>
              )}
            </>
          )}
        </aside>
      </div>
    </div>
  );
}

export default function GraphPage() {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  return (
    <CourseSubpageShell fallbackTitle={t("course.knowledgeGraph")} logTag="Graph">
      {({ courseId, isGuest, canEditCourse }) => (
        <CourseConceptWorkspace
          courseId={courseId}
          isGuest={isGuest}
          canEditCourse={canEditCourse}
        />
      )}
    </CourseSubpageShell>
  );
}
