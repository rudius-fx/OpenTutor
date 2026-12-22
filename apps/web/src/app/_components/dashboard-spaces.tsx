"use client";

import { ArrowRight, BookOpen, Globe, Users } from "lucide-react";
import type { Course, CourseVisibility } from "@/lib/api";
import { ModeBadge } from "@/components/course/mode-selector";
import { DashSection } from "./dash-section";
import {
  CARD_COLORS,
  formatDate,
  getInitials,
  getCourseMode,
} from "./dashboard-utils";

function resolveVisibility(course: Course): CourseVisibility {
  if (course.visibility === "internal_public" || course.visibility === "guest_public") {
    return course.visibility;
  }
  if (course.metadata?.guest_accessible) return "guest_public";
  return "private";
}

function CourseCardGrid({
  courses,
  locale,
  onNavigate,
  t,
  showOwnerMeta,
}: {
  courses: Course[];
  locale: string;
  onNavigate: (path: string) => void;
  t: (key: string) => string;
  showOwnerMeta: boolean;
}) {
  return (
    <div data-testid="course-spaces" className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      {courses.map((course, idx) => {
        const color = CARD_COLORS[idx % CARD_COLORS.length];
        const initials = getInitials(course.name);
        const hasPending = course.is_owner !== false && (course.pending_approval_count ?? 0) > 0;
        const visibility = resolveVisibility(course);
        const isPublic = visibility !== "private";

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
                  {showOwnerMeta && course.owner_name
                    ? `${course.owner_name} · ${formatDate(course.updated_at ?? course.created_at)}`
                    : formatDate(course.updated_at ?? course.created_at)}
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
              {course.is_owner !== false && <ModeBadge mode={getCourseMode(course)} />}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {isPublic && (
                <span
                  className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium ${
                    visibility === "guest_public"
                      ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                      : "bg-sky-500/15 text-sky-700 dark:text-sky-300"
                  }`}
                >
                  {visibility === "guest_public" ? (
                    <Globe className="size-2.5" />
                  ) : (
                    <Users className="size-2.5" />
                  )}
                  {visibility === "guest_public"
                    ? t("visibility.guestPublicShort")
                    : t("visibility.internalPublicShort")}
                </span>
              )}
              {hasPending && (
                <span className="inline-flex w-fit rounded-full px-2.5 py-0.5 text-[11px] font-medium bg-warning-muted text-warning">
                  {locale === "zh"
                    ? `${course.pending_approval_count}${t("dashboard.pendingApprovalsBadge")}`
                    : `${course.pending_approval_count} ${t("dashboard.pendingApprovalsBadge")}`}
                </span>
              )}
            </div>
          </button>
        );
      })}
    </div>
  );
}

export function CourseSpacesSection({
  courses,
  locale,
  isGuest = false,
  onNavigate,
  t,
}: {
  courses: Course[];
  locale: string;
  isGuest?: boolean;
  onNavigate: (path: string) => void;
  t: (key: string) => string;
}) {
  if (isGuest) {
    return (
      <DashSection title={t("home.publicCourses")} icon={Globe}>
        <CourseCardGrid
          courses={courses}
          locale={locale}
          onNavigate={onNavigate}
          t={t}
          showOwnerMeta
        />
      </DashSection>
    );
  }

  const ownCourses = courses.filter((c) => c.is_owner !== false);
  const publicCourses = courses.filter((c) => c.is_owner === false);

  return (
    <div className="flex flex-col gap-6">
      {ownCourses.length > 0 && (
        <DashSection title={t("home.myCourses")} icon={BookOpen}>
          <CourseCardGrid
            courses={ownCourses}
            locale={locale}
            onNavigate={onNavigate}
            t={t}
            showOwnerMeta={false}
          />
        </DashSection>
      )}
      {publicCourses.length > 0 && (
        <DashSection title={t("home.publicCourses")} icon={Globe}>
          <CourseCardGrid
            courses={publicCourses}
            locale={locale}
            onNavigate={onNavigate}
            t={t}
            showOwnerMeta
          />
        </DashSection>
      )}
    </div>
  );
}

export function DashboardEmptyState({
  onNavigate,
  t,
}: {
  onNavigate: (path: string) => void;
  t: (key: string) => string;
}) {
  return (
    <div className="text-center py-24 flex flex-col items-center gap-5 animate-fade-in">
      <div className="size-16 rounded-2xl bg-brand-muted flex items-center justify-center">
        <BookOpen className="size-7 text-brand" />
      </div>
      <h2 className="text-lg font-bold text-foreground">{t("dashboard.empty")}</h2>
      <p className="text-sm text-muted-foreground max-w-sm leading-relaxed">{t("dashboard.emptyDescription")}</p>
      <div className="flex flex-wrap items-center justify-center gap-3">
        <button
          type="button"
          onClick={() => onNavigate("/sets")}
          className="h-11 px-7 bg-brand text-brand-foreground rounded-full text-sm font-medium hover:opacity-90 transition-all hover:shadow-md"
        >
          {t("workshop.emptyCta")}
        </button>
        <button
          type="button"
          onClick={() => onNavigate("/new")}
          className="h-11 px-7 border border-border bg-card text-foreground rounded-full text-sm font-medium hover:bg-muted/60 transition-all"
        >
          {t("dashboard.create")}
        </button>
      </div>
    </div>
  );
}
