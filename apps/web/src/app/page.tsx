"use client";

import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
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
  const {
    router, t, tf, isAdmin, isGuest, roleReady, exitGuestMode, courses, loading, error, health,
    reviewSummaries, notifications, pendingTasks, actingTasks,
    modeRecommendations, actingModeCourses, upcomingDeadlines,
    dailyDigest, knowledgeDensity, weeklyReport, masteryOverview,
    totalActiveGoals, totalPendingApprovals, totalRunningTasks, totalUrgentReviews,
    actOnTask, applyModeRecommendation, dismissModeRecommendation,
  } = useDashboardData();

  const [showAnalytics, setShowAnalytics] = useState(false);

  // P9: 访客访问首页直达题库工坊，且提前返回轻量占位避免闪现旧版课程首页
  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  if (roleReady && isGuest) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center text-sm text-muted-foreground">
        {t("workshop.redirectingGuest")}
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
    <div className="min-h-screen bg-background">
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
            {isAdmin && !isGuest && <RuntimeAlert health={health} />}

            {isGuest && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
                <span>{t("guest.homeBanner")}</span>
                <button
                  type="button"
                  onClick={exitGuestMode}
                  className="rounded-full border border-amber-500/40 px-3 py-1 text-xs font-medium hover:bg-amber-500/20 transition-colors"
                >
                  {t("guest.exitMode")}
                </button>
              </div>
            )}

            {error && (
              <div className="rounded-2xl bg-destructive/5 px-5 py-4 text-sm text-destructive card-shadow">
                {t("dashboard.loadErrorPrefix")}: {error}
              </div>
            )}

            {/* Title + New Space */}
            <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
              <div className="flex flex-col gap-1.5">
                <h1 className="text-2xl font-bold tracking-tight text-foreground">
                  {isGuest ? t("guest.homeTitle") : t("today.pageTitle")}
                </h1>
                <p className="text-sm text-muted-foreground">
                  {isGuest ? t("guest.homeSubtitle") : t("today.pageSubtitle")}
                </p>
              </div>
              {!isGuest && (
                <button
                  type="button"
                  onClick={() => router.push("/new")}
                  className="h-10 px-6 bg-brand text-brand-foreground rounded-full text-sm font-medium hover:opacity-90 transition-all hover:shadow-md shrink-0 self-start sm:self-auto"
                >
                  + {t("dashboard.create")}
                </button>
              )}
            </div>

            {/* Landing surface (D6): what is due right now, before any dashboard data. */}
            {roleReady && !isGuest && <TodayQueueSection />}

            {/* Course Spaces brought directly into the first viewport */}
            {loading && <CourseCardsSkeleton />}
            {courses.length > 0 && (
              <CourseSpacesSection
                courses={courses}
                locale={locale}
                isGuest={isGuest}
                onNavigate={navigate}
                t={t}
              />
            )}
            {!loading && courses.length === 0 && (
              isGuest ? (
                <div className="rounded-2xl border border-border/60 bg-card p-8 text-center text-sm text-muted-foreground">
                  {t("guest.noPublicCourses")}
                </div>
              ) : (
                <DashboardEmptyState onNavigate={navigate} t={t} />
              )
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
    </div>
  );
}
