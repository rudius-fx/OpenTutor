"use client";

import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { WrongAnswersView } from "@/components/sections/practice/wrong-answers-view";
import { useT } from "@/lib/i18n-context";

export default function WrongAnswersPage() {
  const t = useT();
  return (
    <CourseSubpageShell fallbackTitle={t("wrongAnswers.title")} logTag="WrongAnswers">
      {({ courseId }) => <WrongAnswersView courseId={courseId} />}
    </CourseSubpageShell>
  );
}
