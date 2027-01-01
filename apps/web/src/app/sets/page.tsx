"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  ArrowRight,
  BookOpen,
  CalendarCheck2,
  ChevronLeft,
  ChevronRight,
  FileText,
  Globe,
  Layers,
  Lock,
  Plus,
  Search,
  Sparkles,
  Star,
  Upload,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import {
  createProblemSet,
  getHealthStatus,
  listProblemSets,
  updateProblemSet,
  type HealthStatus,
  type ProblemSetCreatePayload,
  type ProblemSetSummary,
} from "@/lib/api";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useCourseStore } from "@/store/course";
import { useT, useTF } from "@/lib/i18n-context";
import { DashboardSidebar } from "@/app/_components/dashboard-sidebar";
import { Button } from "@/components/ui/button";
import {
  OPEN_IMPORT_JOB_EVENT,
  type OpenImportJobEventDetail,
} from "@/components/shell/task-center-drawer";
const UnifiedImportDialog = dynamic(
  () =>
    import("@/components/import-center/unified-import-dialog").then(
      (m) => m.UnifiedImportDialog,
    ),
  { ssr: false },
);
const SetFormModal = dynamic(
  () => import("./_components/set-form-modal").then((m) => m.SetFormModal),
  { ssr: false },
);

const MODE_FILTERS = ["all", "flat", "workbook", "past_papers"] as const;

function WorkshopSearchParamsSync({ onDetectJobId }: { onDetectJobId: (jobId: string) => void }) {
  const searchParams = useSearchParams();
  const jobParam = searchParams.get("importJob");
  useEffect(() => {
    if (jobParam) {
      onDetectJobId(jobParam);
    }
  }, [jobParam, onDetectJobId]);
  return null;
}

export default function ProblemSetsWorkshopPage() {
  const router = useRouter();
  const pathname = usePathname();
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const { isAdmin, isGuest, roleReady, exitGuestMode } = useAuthRole();
  const courses = useCourseStore((s) => s.courses);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [scope, setScope] = useState<"discover" | "mine">("discover");
  const [modeFilter, setModeFilter] = useState<(typeof MODE_FILTERS)[number]>("all");
  const [featuredOnly, setFeaturedOnly] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [sortBy, setSortBy] = useState<"updated" | "popular" | "problems">("updated");
  const [pageIndex, setPageIndex] = useState(0);
  const pageSize = 24;
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<ProblemSetSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importJobId, setImportJobId] = useState<string | null>(null);
  const [actingId, setActingId] = useState<string | null>(null);

  const handleDetectImportJob = useCallback(
    (jobId: string) => {
      if (isGuest) return;
      setImportJobId(jobId);
      setImportOpen(true);
    },
    [isGuest],
  );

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
      if (detail?.jobId && !detail.courseId && !detail.problemSetId) {
        setImportJobId(detail.jobId);
        setImportOpen(true);
      }
    };
    window.addEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
    return () => window.removeEventListener(OPEN_IMPORT_JOB_EVENT, onOpenImportJob);
  }, [isGuest]);

  useEffect(() => {
    void getHealthStatus().then(setHealth).catch(() => {});
  }, []);

  useEffect(() => {
    if (roleReady && !isGuest && courses.length === 0) {
      void fetchCourses().catch(() => {});
    }
  }, [courses.length, fetchCourses, isGuest, roleReady]);

  const effectiveScope = isGuest ? "discover" : scope;

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchQuery.trim());
      setPageIndex(0);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  useEffect(() => {
    setPageIndex(0);
  }, [effectiveScope, modeFilter, featuredOnly, sortBy]);

  const loadSets = useCallback(async () => {
    if (!roleReady) return;
    setLoading(true);
    setError(null);
    try {
      const res = await listProblemSets({
        scope: effectiveScope,
        mode: modeFilter === "all" ? undefined : modeFilter,
        featured: effectiveScope === "discover" && featuredOnly ? true : undefined,
        q: debouncedQuery || undefined,
        sort_by: sortBy,
        limit: pageSize,
        offset: pageIndex * pageSize,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : tRef.current("workshop.actionFailed"));
    } finally {
      setLoading(false);
    }
  }, [debouncedQuery, effectiveScope, featuredOnly, modeFilter, pageIndex, roleReady, sortBy]);

  useEffect(() => {
    void loadSets();
  }, [loadSets]);

  const handleCreate = async (payload: ProblemSetCreatePayload) => {
    const created = await createProblemSet(payload);
    toast.success(t("workshop.createdToast"));
    router.push(`/sets/${created.id}`);
  };

  const handleQuickModeration = async (
    ps: ProblemSetSummary,
    patch: { visibility?: "private" | "internal_public" | "guest_public"; is_featured?: boolean },
  ) => {
    setActingId(ps.id);
    try {
      await updateProblemSet(ps.id, patch);
      toast.success(t("workshop.savedToast"));
      await loadSets();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setActingId(null);
    }
  };

  const renderModeIcon = (mode: string) => {
    if (mode === "workbook") return <BookOpen className="size-3.5" />;
    if (mode === "past_papers") return <FileText className="size-3.5" />;
    return <Layers className="size-3.5" />;
  };

  const renderVisibilityBadge = (vis: string) => {
    if (vis === "guest_public") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
          <Globe className="size-2.5" />
          {t("visibility.guestPublicShort")}
        </span>
      );
    }
    if (vis === "internal_public") {
      return (
        <span className="inline-flex items-center gap-1 rounded-full bg-sky-500/15 px-2 py-0.5 text-[10px] font-medium text-sky-700 dark:text-sky-300">
          <Users className="size-2.5" />
          {t("visibility.internalPublicShort")}
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
        <Lock className="size-2.5" />
        {t("visibility.private")}
      </span>
    );
  };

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
          <div className="mx-auto flex max-w-5xl flex-col gap-6 px-4 py-6 sm:px-6 md:px-10 md:py-8">
            {isGuest && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
                <span>{t("workshop.guestBanner")}</span>
                <button
                  type="button"
                  onClick={exitGuestMode}
                  className="rounded-full border border-amber-500/40 px-3 py-1 text-xs font-medium hover:bg-amber-500/20 transition-colors"
                >
                  {t("workshop.guestSignInBtn")}
                </button>
              </div>
            )}

            <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
              <div className="flex flex-col gap-1.5">
                <h1 className="text-2xl font-bold tracking-tight text-foreground">
                  {t("workshop.title")}
                </h1>
                <p className="text-sm text-muted-foreground">{t("workshop.subtitle")}</p>
              </div>
              {!isGuest && (
                <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto">
                  <Button
                    type="button"
                    variant="outline"
                    data-testid="workshop-import-new-set-btn"
                    onClick={() => {
                      setImportJobId(null);
                      setImportOpen(true);
                    }}
                    className="rounded-full gap-1.5"
                  >
                    <Upload className="size-4" />
                    {t("workshop.importNewSetBtn")}
                  </Button>
                  <Button
                    type="button"
                    onClick={() => setCreateOpen(true)}
                    className="rounded-full gap-1.5"
                  >
                    <Plus className="size-4" />
                    {t("workshop.createBtn")}
                  </Button>
                </div>
              )}
            </div>

            {/* 筛选与搜索栏 */}
            <div className="flex flex-col gap-3 rounded-2xl border border-border/60 bg-card p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="inline-flex rounded-xl bg-muted/60 p-1">
                  <button
                    type="button"
                    onClick={() => setScope("discover")}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                      effectiveScope === "discover"
                        ? "bg-card text-foreground shadow-xs"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {t("workshop.tabDiscover")}
                  </button>
                  {!isGuest && (
                    <button
                      type="button"
                      onClick={() => setScope("mine")}
                      className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                        effectiveScope === "mine"
                          ? "bg-card text-foreground shadow-xs"
                          : "text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {t("workshop.tabMine")}
                    </button>
                  )}
                </div>

                <div className="relative flex-1 min-w-[200px] max-w-xs">
                  <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                  <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder={t("workshop.searchPlaceholder")}
                    className="w-full rounded-xl border border-border bg-background pl-8 pr-3 py-1.5 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
                  />
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {MODE_FILTERS.map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setModeFilter(m)}
                    className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                      modeFilter === m
                        ? "bg-brand text-brand-foreground"
                        : "bg-muted/60 text-muted-foreground hover:bg-muted hover:text-foreground"
                    }`}
                  >
                    {t(`workshop.mode.${m}`)}
                  </button>
                ))}
                <select
                  value={sortBy}
                  onChange={(e) =>
                    setSortBy(e.target.value as "updated" | "popular" | "problems")
                  }
                  data-testid="workshop-sort-select"
                  className="rounded-full border border-border bg-background px-3 py-1 text-xs text-foreground"
                >
                  <option value="updated">{t("workshop.sortUpdated")}</option>
                  <option value="popular">{t("workshop.sortPopular")}</option>
                  <option value="problems">{t("workshop.sortProblems")}</option>
                </select>
                {effectiveScope === "discover" && (
                  <button
                    type="button"
                    onClick={() => setFeaturedOnly((v) => !v)}
                    className={`ml-auto inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                      featuredOnly
                        ? "bg-amber-500/20 text-amber-700 dark:text-amber-300"
                        : "bg-muted/60 text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    <Star className="size-3" />
                    {t("workshop.featuredOnly")}
                  </button>
                )}
              </div>
            </div>

            {error && (
              <div className="rounded-2xl bg-destructive/10 px-4 py-3 text-sm text-destructive">
                {error}
              </div>
            )}

            {loading ? (
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                {[1, 2, 3, 4].map((i) => (
                  <div
                    key={i}
                    className="h-44 animate-pulse rounded-2xl border border-border/60 bg-card/60"
                  />
                ))}
              </div>
            ) : items.length === 0 ? (
              <div className="rounded-2xl border border-border/60 bg-card p-10 text-center text-sm text-muted-foreground">
                {effectiveScope === "mine"
                  ? t("workshop.emptyMine")
                  : t("workshop.emptyDiscover")}
              </div>
            ) : effectiveScope === "mine" &&
              items.some((ps) => ps.is_course_default) &&
              items.some((ps) => !ps.is_course_default) ? (
              <div className="space-y-6">
                {[
                  {
                    key: "independent",
                    title: t("workshop.groupIndependentSets"),
                    list: items.filter((ps) => !ps.is_course_default),
                  },
                  {
                    key: "course_default",
                    title: t("workshop.groupCourseDefaultSets"),
                    list: items.filter((ps) => ps.is_course_default),
                  },
                ].map((grp) => (
                  <div key={grp.key} className="space-y-3">
                    <div className="flex items-center gap-2 text-xs font-semibold text-muted-foreground">
                      <span>{grp.title}</span>
                      <span className="rounded-full bg-muted px-2 py-0.5 text-[10px]">
                        {grp.list.length}
                      </span>
                    </div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      {grp.list.map((ps) => (
                        <article
                          key={ps.id}
                          data-testid={`problem-set-card-${ps.id}`}
                          className="group flex flex-col justify-between gap-4 rounded-2xl border border-border/60 bg-card p-5 transition-all hover:border-brand/40 card-shadow"
                        >
                          <div className="space-y-2.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="inline-flex items-center gap-1 rounded-full bg-brand/10 px-2 py-0.5 text-[10px] font-medium text-brand">
                                {renderModeIcon(ps.organization_mode)}
                                {t(`workshop.mode.${ps.organization_mode}`)}
                              </span>
                              {renderVisibilityBadge(ps.visibility)}
                              {ps.is_course_default && ps.can_edit && (
                                <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
                                  {t("workshop.defaultCourseBadge")}
                                </span>
                              )}
                              {!isGuest && ps.include_in_today_queue && (
                                <span className="inline-flex items-center gap-1 rounded-full bg-success-muted px-2 py-0.5 text-[10px] font-medium text-success">
                                  <CalendarCheck2 className="size-2.5" />
                                  {t("workshop.inTodayBadge")}
                                </span>
                              )}
                            </div>
                            <div>
                              <button
                                type="button"
                                onClick={() => router.push(`/sets/${ps.id}`)}
                                className="text-left text-base font-semibold text-foreground group-hover:text-brand transition-colors"
                              >
                                {ps.title}
                              </button>
                              {ps.description && (
                                <p className="mt-1 line-clamp-2 text-xs text-muted-foreground leading-relaxed">
                                  {ps.description}
                                </p>
                              )}
                            </div>
                            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                              <span>{tf("workshop.cardProblems", { count: ps.problem_count })}</span>
                              {(ps.total_mount_count ?? 0) > 0 && (
                                <span className="rounded-full bg-muted px-2 py-0.5 text-[10px]">
                                  {tf("workshop.cardMounts", { count: ps.total_mount_count ?? 0 })}
                                </span>
                              )}
                              {!isGuest && ps.user_wrong_count > 0 && (
                                <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-700 dark:text-amber-300">
                                  {tf("workshop.cardWrongs", { count: ps.user_wrong_count })}
                                </span>
                              )}
                              {ps.chapter_count > 0 && (
                                <span>{tf("workshop.cardChapters", { count: ps.chapter_count })}</span>
                              )}
                              {ps.paper_count > 0 && (
                                <span>{tf("workshop.cardPapers", { count: ps.paper_count })}</span>
                              )}
                            </div>
                          </div>
                          <div className="flex items-center justify-end gap-2 pt-2 border-t border-border/50">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              onClick={() => router.push(`/sets/${ps.id}`)}
                              className="h-7 text-xs"
                            >
                              {t("workshop.openSet")}
                            </Button>
                          </div>
                        </article>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                {items.map((ps) => (
                  <article
                    key={ps.id}
                    data-testid={`problem-set-card-${ps.id}`}
                    className="group flex flex-col justify-between gap-4 rounded-2xl border border-border/60 bg-card p-5 transition-all hover:border-brand/40 card-shadow"
                  >
                    <div className="space-y-2.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-flex items-center gap-1 rounded-full bg-brand/10 px-2 py-0.5 text-[10px] font-medium text-brand">
                          {renderModeIcon(ps.organization_mode)}
                          {t(`workshop.mode.${ps.organization_mode}`)}
                        </span>
                        {renderVisibilityBadge(ps.visibility)}
                        {ps.is_featured && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300">
                            <Sparkles className="size-2.5" />
                            {t("workshop.featuredBadge")}
                          </span>
                        )}
                        {ps.is_course_default && ps.can_edit && (
                          <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
                            {t("workshop.defaultCourseBadge")}
                          </span>
                        )}
                        {!isGuest && ps.include_in_today_queue && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-success-muted px-2 py-0.5 text-[10px] font-medium text-success">
                            <CalendarCheck2 className="size-2.5" />
                            {t("workshop.inTodayBadge")}
                          </span>
                        )}
                      </div>

                      <div>
                        <button
                          type="button"
                          onClick={() => router.push(`/sets/${ps.id}`)}
                          className="text-left text-base font-semibold text-foreground group-hover:text-brand transition-colors"
                        >
                          {ps.title}
                        </button>
                        {ps.description && (
                          <p className="mt-1 line-clamp-2 text-xs text-muted-foreground leading-relaxed">
                            {ps.description}
                          </p>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                        <span>{tf("workshop.cardProblems", { count: ps.problem_count })}</span>
                        {ps.chapter_count > 0 && (
                          <span>{tf("workshop.cardChapters", { count: ps.chapter_count })}</span>
                        )}
                        {ps.paper_count > 0 && (
                          <span>{tf("workshop.cardPapers", { count: ps.paper_count })}</span>
                        )}
                        {!isGuest && ps.user_answered_count > 0 && (
                          <span>{tf("workshop.cardAnswered", { count: ps.user_answered_count })}</span>
                        )}
                        {ps.owner_name && <span className="ml-auto">by {ps.owner_name}</span>}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/50 pt-3">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {ps.can_edit && ps.visibility === "private" && (
                          <button
                            type="button"
                            disabled={actingId === ps.id}
                            onClick={() =>
                              void handleQuickModeration(ps, { visibility: "internal_public" })
                            }
                            className="rounded-lg border border-border px-2 py-1 text-[11px] text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                          >
                            {t("workshop.publishInternal")}
                          </button>
                        )}
                        {isAdmin && ps.can_moderate && ps.visibility !== "guest_public" && (
                          <button
                            type="button"
                            disabled={actingId === ps.id}
                            onClick={() =>
                              void handleQuickModeration(ps, { visibility: "guest_public" })
                            }
                            className="rounded-lg border border-emerald-500/40 px-2 py-1 text-[11px] text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10"
                          >
                            {t("workshop.moderateGuestPublic")}
                          </button>
                        )}
                        {isAdmin && ps.can_moderate && ps.visibility !== "private" && (
                          <button
                            type="button"
                            disabled={actingId === ps.id}
                            onClick={() =>
                              void handleQuickModeration(ps, { is_featured: !ps.is_featured })
                            }
                            className="rounded-lg border border-border px-2 py-1 text-[11px] text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                          >
                            {ps.is_featured
                              ? t("workshop.moderateUnfeature")
                              : t("workshop.moderateFeature")}
                          </button>
                        )}
                        {isAdmin && ps.can_moderate && !ps.can_edit && ps.visibility !== "private" && (
                          <button
                            type="button"
                            disabled={actingId === ps.id}
                            onClick={() =>
                              void handleQuickModeration(ps, { visibility: "private" })
                            }
                            className="rounded-lg border border-destructive/30 px-2 py-1 text-[11px] text-destructive hover:bg-destructive/10"
                          >
                            {t("workshop.moderateUnpublish")}
                          </button>
                        )}
                      </div>

                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        onClick={() => router.push(`/sets/${ps.id}`)}
                        className="rounded-full gap-1 ml-auto"
                      >
                        {t("workshop.enterBtn")}
                        <ArrowRight className="size-3.5" />
                      </Button>
                    </div>
                  </article>
                ))}
              </div>
            )}

            {total > pageSize && (
              <div className="flex items-center justify-between rounded-2xl border border-border/60 bg-card px-4 py-2.5 text-xs">
                <span className="text-muted-foreground tabular-nums">
                  {pageIndex + 1} / {Math.max(1, Math.ceil(total / pageSize))} ({total})
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={pageIndex <= 0 || loading}
                    onClick={() => setPageIndex((p) => Math.max(0, p - 1))}
                    className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border hover:bg-muted disabled:opacity-40"
                    aria-label="Prev"
                  >
                    <ChevronLeft className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={(pageIndex + 1) * pageSize >= total || loading}
                    onClick={() => setPageIndex((p) => p + 1)}
                    className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-border hover:bg-muted disabled:opacity-40"
                    aria-label="Next"
                  >
                    <ChevronRight className="size-3.5" />
                  </button>
                </div>
              </div>
            )}
          </div>
        </main>
      </div>

      {createOpen && (
        <SetFormModal
          mode="create"
          isAdmin={isAdmin}
          onClose={() => setCreateOpen(false)}
          onSubmit={(payload) => handleCreate(payload as ProblemSetCreatePayload)}
        />
      )}

      {!isGuest && (
        <>
          <Suspense fallback={null}>
            <WorkshopSearchParamsSync onDetectJobId={handleDetectImportJob} />
          </Suspense>
          {importOpen && (
            <UnifiedImportDialog
              open={importOpen}
              courseId={null}
              defaultTargetMode="new_set"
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
                setScope("mine");
                await loadSets();
              }}
            />
          )}
        </>
      )}
    </div>
  );
}
