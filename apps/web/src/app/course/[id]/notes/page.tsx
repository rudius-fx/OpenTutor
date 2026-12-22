"use client";

import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { NotesSection } from "@/components/sections/notes-section";
import { useT } from "@/lib/i18n-context";

export default function NotesPage() {
  const t = useT();
  return (
    <CourseSubpageShell fallbackTitle={t("course.notes")} logTag="Notes">
      {({ courseId, aiActionsEnabled, isGuest, canEditCourse }) => (
        <NotesSection
          courseId={courseId}
          aiActionsEnabled={aiActionsEnabled}
          isGuest={isGuest}
          canEditCourse={canEditCourse}
        />
      )}
    </CourseSubpageShell>
  );
}
