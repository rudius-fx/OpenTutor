"use client";

import { BookOpen, Plus, Sparkles, Settings } from "lucide-react";
import type { Course, HealthStatus } from "@/lib/api";

export function DashboardSidebar({
  health,
  courses = [],
  t,
  onNavigate,
}: {
  health: HealthStatus | null;
  courses?: Course[];
  t: (key: string) => string;
  onNavigate: (path: string) => void;
}) {
  return (
    <aside className="w-full shrink-0 border-b border-border/60 bg-card p-4 md:w-[220px] md:border-b-0 md:border-r md:flex md:flex-col md:gap-5 md:p-5">
      <div className="flex items-center gap-2.5 px-1 py-1">
        <div className="size-8 rounded-xl bg-brand flex items-center justify-center">
          <BookOpen className="size-4 text-brand-foreground" />
        </div>
        <span className="text-base font-bold text-foreground tracking-tight">OpenTutor</span>
      </div>
      <nav className="mt-3 flex flex-wrap gap-1 md:mt-0 md:flex-col">
        <span className="px-3 py-2.5 rounded-xl text-sm font-medium bg-brand-muted text-brand flex items-center gap-2">
          <Sparkles className="size-3.5" />
          {t("nav.dashboard")}
        </span>
        <button
          type="button"
          onClick={() => onNavigate("/settings")}
          className="px-3 py-2.5 rounded-xl text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors text-left flex items-center gap-2"
        >
          <Settings className="size-3.5" />
          {t("nav.settings")}
        </button>
      </nav>

      {/* Desktop quick access to courses */}
      <div className="hidden md:flex md:flex-col md:gap-1.5 min-h-0">
        <div className="flex items-center justify-between px-2">
          <span className="text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
            {t("dashboard.spaces")}
          </span>
          <button
            type="button"
            onClick={() => onNavigate("/new")}
            title={t("dashboard.create")}
            aria-label={t("dashboard.create")}
            className="rounded-md p-1 text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors"
          >
            <Plus className="size-3.5" />
          </button>
        </div>
        {courses.length === 0 ? (
          <p className="px-2 py-1.5 text-xs text-muted-foreground/80">
            {t("dashboard.sidebarNoSpaces")}
          </p>
        ) : (
          <div className="flex flex-col gap-0.5 max-h-[42vh] overflow-y-auto scrollbar-thin pr-0.5">
            {courses.map((course) => (
              <button
                key={course.id}
                type="button"
                onClick={() => onNavigate(`/course/${course.id}`)}
                title={course.name}
                className="flex items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors"
              >
                <span className="size-1.5 rounded-full bg-brand/70 shrink-0" />
                <span className="truncate">{course.name}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {health?.deployment_mode === "single_user" && (
        <span className="mt-3 inline-flex w-fit rounded-full bg-muted px-3 py-1.5 text-center text-[11px] font-medium text-muted-foreground md:mt-auto">
          {t("dashboard.singleUser")}
        </span>
      )}
    </aside>
  );
}
