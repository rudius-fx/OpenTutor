"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search, X } from "lucide-react";
import { useLocale } from "@/lib/i18n-context";
import { RuntimeAlert } from "@/components/shared/runtime-alert";
import { useDashboardData } from "./_hooks/use-dashboard-data";
import { CourseCardsSkeleton } from "./_components/dash-section";
import { LearningRhythm } from "./_components/digest-fallback";
import { DashboardSidebar } from "./_components/dashboard-sidebar";
import {
  OverviewStats,
  TodayDigestSection,
  UpcomingDeadlinesSection,
  UrgentReviewsSection,
  KnowledgeDensitySection,
  AgentInsightsSection,
  PendingApprovalsSection,
  ModeRecommendationsSection,
  WeeklyStatsSection,
  MasteryOverviewSection,
} from "./_components/dashboard-sections";
import { CourseSpacesSection, DashboardEmptyState } from "./_components/dashboard-spaces";
import { TodayQueueSection } from "@/components/sections/today-queue-section";

export default function DashboardPage() {
  const { locale } = useLocale();
  const [showAnalytics, setShowAnalytics] = useState(false);
  const [quickSearchOpen, setQuickSearchOpen] = useState(false);
  const [quickSearchQuery, setQuickSearchQuery] = useState("");
  const {
    router, t, tf, isAdmin, isGuest, roleReady, exitGuestMode, courses, loading, error, health,
    featuredSets, featuredSetsLoading,
    reviewSummaries, notifications, pendingTasks, actingTasks,
    modeRecommendations, actingModeCourses, upcomingDeadlines,
    dailyDigest, knowledgeDensity, weeklyReport, masteryOverview,
    totalActiveGoals, totalPendingApprovals, totalRunningTasks, totalUrgentReviews,
    actOnTask, applyModeRecommendation, dismissModeRecommendation,
  } = useDashboardData({ showAnalytics });

  // P9: 访客访问首页直达题库工坊；角色未就绪前首帧短路，避免闪现课程首页外壳
  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setQuickSearchOpen((v) => !v);
      } else if (e.key === "Escape") {
        setQuickSearchOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isGuest, roleReady]);

  const filteredQuickCourses = useMemo(() => {
    const q = quickSearchQuery.trim().toLowerCase();
    if (!q) return courses.slice(0, 12);
    return courses
      .filter((c) => c.name.toLowerCase().includes(q) || (c.description ?? "").toLowerCase().includes(q))
      .slice(0, 12);
  }, [courses, quickSearchQuery]);

  if (!roleReady || isGuest) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center text-sm text-muted-foreground">
        {isGuest ? t("workshop.redirectingGuest") : t("common.loading")}
      </div>
    );
  }

  const navigate = (path: string) => router.push(path);

  const getDeadlineLabel = (daysUntil: number): string => {
    if (daysUntil <= 0) return t("home.deadline.overdue");
    if (daysUntil === 1) return t("home.deadline.tomorrow");
    return tf("home.deadline.inDays", { days: daysUntil });
  };

  const hasOverviewActivity =
    totalActiveGoals + totalPendingApprovals + totalRunningTasks > 0;

  return (
    <div className="min-h-screen max-w-full overflow-x-hidden bg-background">
      <div className="flex min-h-screen flex-col md:flex-row">
        <DashboardSidebar
          health={health}
          courses={courses}
          isGuest={isGuest}
          onExitGuest={exitGuestMode}
          t={t}
          onNavigate={navigate}
        />

        <main className="flex-1 overflow-y-auto scrollbar-thin">
          <div className="mx-auto flex max-w-5xl flex-col gap-6 px-4 py-6 sm:px-6 md:px-10 md:py-8">
            {isAdmin && <RuntimeAlert health={health} />}

            {error && (
              <div className="rounded-2xl bg-destructive/5 px-5 py-4 text-sm text-destructive card-shadow">
                {t("dashboard.loadErrorPrefix")}: {error}
              </div>
            )}

            {/* Title + New Space */}
            <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
              <div className="flex flex-col gap-1.5">
                <h1 className="text-2xl font-bold tracking-tight text-foreground">
                  {t("today.pageTitle")}
                </h1>
                <p className="text-sm text-muted-foreground">
                  {t("today.pageSubtitle")}
                </p>
              </div>
              <button
                type="button"
                onClick={() => router.push("/new")}
                className="h-10 px-6 bg-brand text-brand-foreground rounded-full text-sm font-medium hover:opacity-90 transition-all hover:shadow-md shrink-0 self-start sm:self-auto"
              >
                + {t("dashboard.create")}
              </button>
            </div>

            {/* Landing surface (D6): what is due right now, before any dashboard data. */}
            <TodayQueueSection />

            {/* Course Spaces or P9 Light-User Workshop Discovery */}
            {loading && <CourseCardsSkeleton />}
            {courses.length > 0 && (
              <CourseSpacesSection
                courses={courses}
                locale={locale}
                onNavigate={navigate}
                t={t}
              />
            )}
            {!loading && courses.length === 0 && (
              <DashboardEmptyState
                featuredSets={featuredSets}
                featuredLoading={featuredSetsLoading}
                onNavigate={navigate}
                t={t}
                tf={tf}
              />
            )}

            {/* Actionable alerts — only render when non-empty */}
            {courses.length > 0 && upcomingDeadlines.length > 0 && (
              <UpcomingDeadlinesSection
                upcomingDeadlines={upcomingDeadlines}
                getDeadlineLabel={getDeadlineLabel}
                onNavigate={navigate} t={t}
              />
            )}

            {courses.length > 0 && totalUrgentReviews > 0 && (
              <UrgentReviewsSection
                reviewSummaries={reviewSummaries}
                totalUrgentReviews={totalUrgentReviews}
                onNavigate={navigate} t={t} tf={tf}
              />
            )}

            {courses.length > 0 && pendingTasks.length > 0 && (
              <PendingApprovalsSection
                pendingTasks={pendingTasks} actingTasks={actingTasks}
                onActOnTask={(id, action) => void actOnTask(id, action)}
                t={t} tf={tf}
              />
            )}

            {courses.length > 0 && modeRecommendations.length > 0 && (
              <ModeRecommendationsSection
                modeRecommendations={modeRecommendations} actingModeCourses={actingModeCourses}
                onApply={(item) => void applyModeRecommendation(item)}
                onDismiss={dismissModeRecommendation}
                onNavigate={navigate} t={t}
              />
            )}

            {courses.length > 0 && notifications.length > 0 && (
              <AgentInsightsSection notifications={notifications} onNavigate={navigate} t={t} />
            )}

            {/* Secondary analytics & insights collapsed by default to keep Home focused */}
            {!isGuest && courses.length > 0 && (
              <section className="rounded-2xl border border-border/60 bg-card/60">
                <button
                  type="button"
                  onClick={() => setShowAnalytics((v) => !v)}
                  aria-expanded={showAnalytics}
                  className="flex w-full items-center justify-between px-4 py-3 text-left text-sm font-medium text-muted-foreground hover:text-foreground transition-colors"
                >
                  <span>{t("home.analyticsInsights")}</span>
                  {showAnalytics ? (
                    <ChevronDown className="size-4 shrink-0" />
                  ) : (
                    <ChevronRight className="size-4 shrink-0" />
                  )}
                </button>
                {showAnalytics && (
                  <div className="flex flex-col gap-6 px-4 pb-5 pt-1">
                    {hasOverviewActivity && (
                      <OverviewStats
                        totalActiveGoals={totalActiveGoals}
                        totalPendingApprovals={totalPendingApprovals}
                        totalRunningTasks={totalRunningTasks}
                        t={t}
                      />
                    )}
                    <WeeklyStatsSection weeklyReport={weeklyReport} />
                    {courses.length > 1 && (
                      <MasteryOverviewSection masteryOverview={masteryOverview} onNavigate={navigate} />
                    )}
                    <TodayDigestSection
                      courses={courses} dailyDigest={dailyDigest}
                      reviewSummaries={reviewSummaries} upcomingDeadlines={upcomingDeadlines}
                      t={t} tf={tf}
                    />
                    {courses.length > 1 && (
                      <KnowledgeDensitySection knowledgeDensity={knowledgeDensity} t={t} />
                    )}
                    <LearningRhythm t={t} />
                  </div>
                )}
              </section>
            )}
          </div>
        </main>
      </div>

      {quickSearchOpen && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/50 p-4 pt-20 backdrop-blur-xs"
          onClick={() => setQuickSearchOpen(false)}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label={t("a11y.search")}
            className="w-full max-w-lg rounded-2xl border border-border bg-card shadow-2xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
              <Search className="size-4 text-muted-foreground shrink-0" />
              <input
                autoFocus
                type="search"
                value={quickSearchQuery}
                onChange={(e) => setQuickSearchQuery(e.target.value)}
                placeholder={t("dashboard.quickSearchPlaceholder")}
                className="flex-1 bg-transparent text-sm text-foreground outline-none placeholder:text-muted-foreground"
              />
              <button
                type="button"
                onClick={() => setQuickSearchOpen(false)}
                aria-label={t("common.close")}
                className="rounded-lg p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            </div>
            <div className="max-h-72 overflow-y-auto p-2 space-y-1">
              {filteredQuickCourses.length === 0 ? (
                <p className="py-6 text-center text-xs text-muted-foreground">
                  {t("dashboard.quickSearchEmpty")}
                </p>
              ) : (
                filteredQuickCourses.map((course) => (
                  <button
                    key={course.id}
                    type="button"
                    onClick={() => {
                      setQuickSearchOpen(false);
                      setQuickSearchQuery("");
                      navigate(`/course/${course.id}`);
                    }}
                    className="flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-sm hover:bg-muted/60 transition-colors"
                  >
                    <span className="truncate font-medium text-foreground">{course.name}</span>
                    <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />
                  </button>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
