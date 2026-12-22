"use client";

import { useSearchParams } from "next/navigation";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { AnalyticsSection } from "@/components/sections/analytics-section";
import { ModeSelector } from "@/components/course/mode-selector";
import { DeleteCourseDialog } from "@/components/course/delete-course-dialog";
import { useT } from "@/lib/i18n-context";

export default function ProfilePage() {
  const searchParams = useSearchParams();
  const t = useT();

  const requestedTab = searchParams.get("tab");
  const tab = (
    requestedTab &&
    ["progress", "review", "blindspots", "forecast", "graph", "agent", "profile"].includes(requestedTab)
      ? requestedTab
      : "profile"
  ) as "progress" | "review" | "blindspots" | "forecast" | "graph" | "agent" | "profile";

  return (
    <CourseSubpageShell
      fallbackTitle={t("course.profile")}
      mainClassName="flex-1 max-w-5xl mx-auto w-full px-4 py-6 space-y-6"
      logTag="Profile"
    >
      {({ courseId, course, canEditCourse }) => (
        <>
          {canEditCourse && (
            <section className="rounded-2xl bg-card card-shadow p-5">
              <h2 className="text-sm font-semibold text-foreground mb-1">{t("mode.title")}</h2>
              <p className="text-xs text-muted-foreground mb-3">{t("mode.description")}</p>
              <ModeSelector />
            </section>
          )}

          <div className="rounded-2xl bg-card card-shadow overflow-hidden min-h-[380px]">
            <AnalyticsSection courseId={courseId} defaultTab={tab} />
          </div>

          {canEditCourse && course && (
            <section className="rounded-2xl border border-destructive/30 bg-card p-5 space-y-3">
              <h2 className="text-sm font-semibold text-destructive">{t("course.dangerZone")}</h2>
              <p className="text-xs text-muted-foreground">
                {t("course.dangerZoneDescription")}
              </p>
              <DeleteCourseDialog courseId={courseId} courseName={course.name} />
            </section>
          )}
        </>
      )}
    </CourseSubpageShell>
  );
}
