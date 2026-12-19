"use client";

import { useSearchParams } from "next/navigation";
import { useWorkspaceStore } from "@/store/workspace";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { PlanSection } from "@/components/sections/plan-section";
import type { Course } from "@/lib/api";
import type { LearningMode } from "@/lib/block-system/types";
import { getStoredSpaceLayoutMode } from "@/lib/block-system/layout-storage";
import { useT } from "@/lib/i18n-context";

function asLearningMode(value: unknown): LearningMode | undefined {
  return value === "course_following" ||
    value === "self_paced" ||
    value === "exam_prep" ||
    value === "maintenance"
    ? value
    : undefined;
}

function resolvePlanLearningMode(
  courseId: string,
  course: Course | null,
  spaceMode: LearningMode | undefined,
): LearningMode | undefined {
  const metadata = (course?.metadata as Record<string, unknown> | undefined) ?? {};
  const layout = metadata.spaceLayout;
  const layoutMode =
    layout && typeof layout === "object"
      ? asLearningMode((layout as Record<string, unknown>).mode)
      : undefined;
  const metaMode = asLearningMode(metadata.learning_mode);
  const localMode = typeof window !== "undefined" ? getStoredSpaceLayoutMode(courseId) : undefined;
  return spaceMode ?? localMode ?? layoutMode ?? metaMode;
}

export default function PlanPage() {
  const searchParams = useSearchParams();
  const spaceMode = useWorkspaceStore((s) => s.spaceLayout.mode);

  const requestedTab = searchParams.get("tab");
  const defaultTab =
    requestedTab === "plan" ||
    requestedTab === "calendar" ||
    requestedTab === "tasks" ||
    requestedTab === "timeline"
      ? requestedTab
      : "plan";

  const t = useT();
  return (
    <CourseSubpageShell fallbackTitle={t("course.plan")} logTag="Plan">
      {({ courseId, course, aiActionsEnabled }) => (
        <PlanSection
          courseId={courseId}
          aiActionsEnabled={aiActionsEnabled}
          learningMode={resolvePlanLearningMode(courseId, course, spaceMode)}
          defaultTab={defaultTab}
        />
      )}
    </CourseSubpageShell>
  );
}
