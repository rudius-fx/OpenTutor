"use client";

import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { NotesSection } from "@/components/sections/notes-section";

export default function NotesPage() {
  return (
    <CourseSubpageShell fallbackTitle="Notes" logTag="Notes">
      {({ courseId, aiActionsEnabled }) => (
        <NotesSection courseId={courseId} aiActionsEnabled={aiActionsEnabled} />
      )}
    </CourseSubpageShell>
  );
}
