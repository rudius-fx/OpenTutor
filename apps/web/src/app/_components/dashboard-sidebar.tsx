"use client";

import { BarChart3, BookOpen, Layers, LogOut, Plus, Sparkles, Settings } from "lucide-react";
import type { Course, HealthStatus } from "@/lib/api";
import { TaskCenterButton } from "@/components/shell/task-center-button";

export function DashboardSidebar({
  health,
  courses = [],
  isGuest = false,
  activeNav = "dashboard",
  onExitGuest,
  t,
  onNavigate,
}: {
  health: HealthStatus | null;
  courses?: Course[];
  isGuest?: boolean;
  activeNav?: "dashboard" | "sets" | "analytics" | "settings";
  onExitGuest?: () => void;
  t: (key: string) => string;
  onNavigate: (path: string) => void;
}) {
  const navCls = (active: boolean) =>
    active
      ? "px-3 py-2.5 rounded-xl text-sm font-medium bg-brand-muted text-brand flex items-center gap-2 text-left"
      : "px-3 py-2.5 rounded-xl text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors text-left flex items-center gap-2";

  return (
    <aside className="w-full shrink-0 border-b border-border/60 bg-card p-4 md:w-[220px] md:border-b-0 md:border-r md:flex md:flex-col md:gap-5 md:p-5">
      <div className="flex items-center gap-2.5 px-1 py-1">
        <div className="size-8 rounded-xl bg-brand flex items-center justify-center">
          <BookOpen className="size-4 text-brand-foreground" />
        </div>
        <span className="text-base font-bold text-foreground tracking-tight">OpenTutor</span>
      </div>
      <nav className="mt-3 flex flex-wrap gap-1 md:mt-0 md:flex-col">
        {!isGuest && (
          <button
            type="button"
            onClick={() => onNavigate("/")}
            className={navCls(activeNav === "dashboard")}
          >
            <Sparkles className="size-3.5" />
            {t("nav.dashboard")}
          </button>
        )}
        <button
          type="button"
          onClick={() => onNavigate("/sets")}
          className={navCls(activeNav === "sets")}
        >
          <Layers className="size-3.5" />
          {t("nav.workshop")}
        </button>
        {!isGuest && (
          <>
            <button
              type="button"
              onClick={() => onNavigate("/analytics")}
              className={navCls(activeNav === "analytics")}
            >
              <BarChart3 className="size-3.5" />
              {t("nav.analytics")}
            </button>
            <TaskCenterButton variant="sidebar" />
            <button
              type="button"
              onClick={() => onNavigate("/settings")}
              className={navCls(activeNav === "settings")}
            >
              <Settings className="size-3.5" />
              {t("nav.settings")}
            </button>
          </>
        )}
      </nav>

      {/* Desktop quick access to courses */}
      {!isGuest && (
      <div className="hidden md:flex md:flex-col md:gap-1.5 min-h-0">
        <div className="flex items-center justify-between px-2">
          <span className="text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
            {t("dashboard.spaces")}
          </span>
          {!isGuest && (
            <button
              type="button"
              onClick={() => onNavigate("/new")}
              title={t("dashboard.create")}
              aria-label={t("dashboard.create")}
              className="rounded-md p-1 text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors"
            >
              <Plus className="size-3.5" />
            </button>
          )}
        </div>
        {courses.length === 0 ? (
          <p className="px-2 py-1.5 text-xs text-muted-foreground/80">
            {isGuest ? t("guest.noPublicCourses") : t("dashboard.sidebarNoSpaces")}
          </p>
        ) : (
          <div className="flex flex-col gap-0.5 max-h-[42vh] overflow-y-auto scrollbar-thin pr-0.5">
            {courses.map((course) => (
              <button
                key={course.id}
                type="button"
                onClick={() => onNavigate(`/course/${course.id}`)}
                title={course.owner_name && course.is_owner === false ? `${course.name} (${course.owner_name})` : course.name}
                className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors"
              >
                <span
                  className={`size-1.5 rounded-full shrink-0 ${
                    course.is_owner === false ? "bg-sky-500/80" : "bg-brand/70"
                  }`}
                />
                <span className="truncate">{course.name}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      )}

      {isGuest ? (
        <div className="mt-3 flex flex-col gap-2 md:mt-auto">
          <span className="inline-flex w-fit rounded-full bg-amber-500/15 px-3 py-1 text-[11px] font-medium text-amber-700 dark:text-amber-300">
            {t("guest.badge")}
          </span>
          {onExitGuest && (
            <button
              type="button"
              onClick={onExitGuest}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors w-fit"
            >
              <LogOut className="size-3.5" />
              {t("guest.exitMode")}
            </button>
          )}
        </div>
      ) : (
        health?.deployment_mode === "single_user" && !health?.auth_enabled && (
          <span className="mt-3 inline-flex w-fit rounded-full bg-muted px-3 py-1.5 text-center text-[11px] font-medium text-muted-foreground md:mt-auto">
            {t("dashboard.singleUser")}
          </span>
        )
      )}
    </aside>
  );
}
