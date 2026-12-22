"use client";

import { ArrowRight, BookOpen, Layers, Sparkles } from "lucide-react";
import type { Course, ProblemSetSummary } from "@/lib/api";
import { ModeBadge } from "@/components/course/mode-selector";
import { DashSection } from "./dash-section";
import {
  CARD_COLORS,
  formatDate,
  getInitials,
  getCourseMode,
} from "./dashboard-utils";

function CourseCardGrid({
  courses,
  locale,
  onNavigate,
  t,
}: {
  courses: Course[];
  locale: string;
  onNavigate: (path: string) => void;
  t: (key: string) => string;
}) {
  return (
    <div data-testid="course-spaces" className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      {courses.map((course, idx) => {
        const color = CARD_COLORS[idx % CARD_COLORS.length];
        const initials = getInitials(course.name);
        const hasPending = (course.pending_approval_count ?? 0) > 0;

        return (
          <button
            type="button"
            key={course.id}
            onClick={() => onNavigate(`/course/${course.id}`)}
            className="p-5 rounded-2xl flex flex-col gap-3 text-left card-lift bg-card group"
          >
            <div className="flex items-center gap-3 w-full">
              <div className={`w-10 h-10 ${color.bg} rounded-xl flex items-center justify-center shrink-0`}>
                <span className={`font-bold text-xs ${color.text}`}>{initials}</span>
              </div>
              <div className="flex flex-col gap-0.5 flex-1 min-w-0">
                <span className="font-semibold text-sm text-foreground truncate group-hover:text-brand transition-colors">
                  {course.name}
                </span>
                <span className="text-[11px] text-muted-foreground truncate">
                  {formatDate(course.updated_at ?? course.created_at)}
                </span>
              </div>
              <ArrowRight className="size-4 text-muted-foreground/0 group-hover:text-muted-foreground transition-all shrink-0" />
            </div>

            <div className="flex items-center gap-1.5">
              <span className="text-xs text-muted-foreground line-clamp-1 flex-1">
                {course.description ||
                  `${t("dashboard.scenePrefix")}: ${
                    course.last_scene_id && course.last_scene_id !== "study_session"
                      ? course.last_scene_id
                      : t("dashboard.scene.studySession")
                  }`}
              </span>
              <ModeBadge mode={getCourseMode(course)} />
            </div>

            {hasPending && (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="inline-flex w-fit rounded-full px-2.5 py-0.5 text-[11px] font-medium bg-warning-muted text-warning">
                  {locale === "zh"
                    ? `${course.pending_approval_count}${t("dashboard.pendingApprovalsBadge")}`
                    : `${course.pending_approval_count} ${t("dashboard.pendingApprovalsBadge")}`}
                </span>
              </div>
            )}
          </button>
        );
      })}
    </div>
  );
}

export function CourseSpacesSection({
  courses,
  locale,
  onNavigate,
  t,
}: {
  courses: Course[];
  locale: string;
  isGuest?: boolean;
  onNavigate: (path: string) => void;
  t: (key: string) => string;
}) {
  if (courses.length === 0) return null;

  return (
    <DashSection
      title={t("home.myCourses")}
      icon={BookOpen}
      action={
        <button
          type="button"
          onClick={() => onNavigate("/sets")}
          className="inline-flex items-center gap-1 text-xs font-medium text-brand hover:underline"
        >
          <Layers className="size-3.5" />
          {t("home.goToWorkshop")}
        </button>
      }
    >
      <CourseCardGrid
        courses={courses}
        locale={locale}
        onNavigate={onNavigate}
        t={t}
      />
    </DashSection>
  );
}

const MODE_LABEL_KEYS: Record<string, string> = {
  flat: "workshop.mode.flat",
  workbook: "workshop.mode.workbook",
  past_papers: "workshop.mode.past_papers",
};

export function DashboardEmptyState({
  featuredSets = [],
  featuredLoading = false,
  onNavigate,
  t,
  tf,
}: {
  featuredSets?: ProblemSetSummary[];
  featuredLoading?: boolean;
  onNavigate: (path: string) => void;
  t: (key: string) => string;
  tf?: (key: string, vars: Record<string, string | number>) => string;
}) {
  return (
    <div className="flex flex-col gap-6 animate-fade-in">
      {/* P9: 轻度登录用户（未建课）双引导横幅 */}
      <div
        data-testid="home-light-user-hero"
        className="rounded-2xl border border-border/70 bg-card p-6 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between"
      >
        <div className="space-y-1.5 max-w-xl">
          <div className="inline-flex items-center gap-1.5 rounded-full bg-brand-muted px-2.5 py-0.5 text-[11px] font-medium text-brand">
            <Sparkles className="size-3" />
            {t("home.lightModeBadge")}
          </div>
          <h2 className="text-lg font-bold text-foreground">{t("dashboard.empty")}</h2>
          <p className="text-sm text-muted-foreground leading-relaxed">
            {t("dashboard.emptyDescription")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => onNavigate("/sets")}
            className="h-10 px-5 bg-brand text-brand-foreground rounded-full text-sm font-medium hover:opacity-90 transition-all hover:shadow-md inline-flex items-center gap-1.5"
          >
            <Layers className="size-4" />
            {t("workshop.emptyCta")}
          </button>
          <button
            type="button"
            onClick={() => onNavigate("/new")}
            className="h-10 px-5 border border-border bg-background text-foreground rounded-full text-sm font-medium hover:bg-muted/60 transition-all"
          >
            {t("home.createFirstCourse")}
          </button>
        </div>
      </div>

      {/* P9: 工坊精选热门题集（免建课立即开刷） */}
      {featuredLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-32 rounded-2xl bg-muted/50 animate-pulse" />
          ))}
        </div>
      ) : featuredSets.length > 0 ? (
        <DashSection
          title={t("home.featuredSetsTitle")}
          icon={Layers}
          action={
            <button
              type="button"
              onClick={() => onNavigate("/sets")}
              className="text-xs font-medium text-brand hover:underline"
            >
              {t("home.browseAllWorkshop")}
            </button>
          }
        >
          <div
            data-testid="home-featured-sets"
            className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4"
          >
            {featuredSets.map((ps) => (
              <button
                key={ps.id}
                type="button"
                onClick={() => onNavigate(`/sets/${ps.id}`)}
                className="p-5 rounded-2xl border border-border/60 bg-card flex flex-col gap-3 text-left card-lift group"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold text-sm text-foreground truncate group-hover:text-brand transition-colors">
                      {ps.title}
                    </div>
                    {ps.owner_name && (
                      <div className="text-[11px] text-muted-foreground truncate mt-0.5">
                        {ps.owner_name}
                      </div>
                    )}
                  </div>
                  <ArrowRight className="size-4 text-muted-foreground/40 group-hover:text-brand shrink-0 transition-colors" />
                </div>
                {ps.description && (
                  <p className="text-xs text-muted-foreground line-clamp-2">{ps.description}</p>
                )}
                <div className="mt-auto flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
                    {t(MODE_LABEL_KEYS[ps.organization_mode] ?? "workshop.mode.flat")}
                  </span>
                  <span className="rounded-full bg-brand-muted/70 text-brand px-2 py-0.5 font-medium">
                    {tf
                      ? tf("workshop.problemCount", { count: ps.problem_count })
                      : `${ps.problem_count}`}
                  </span>
                  {ps.is_featured && (
                    <span className="rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 px-2 py-0.5 font-medium">
                      {t("workshop.featuredBadge")}
                    </span>
                  )}
                </div>
              </button>
            ))}
          </div>
        </DashSection>
      ) : null}
    </div>
  );
}
