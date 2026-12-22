"use client";

import { useSearchParams } from "next/navigation";
import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { PracticeSection } from "@/components/sections/practice-section";
import { useT } from "@/lib/i18n-context";

export default function PracticePage() {
  const searchParams = useSearchParams();
  const t = useT();

  const tab = (searchParams.get("tab") ?? "quiz") as "quiz" | "flashcards" | "review";
  const initialProblemId = searchParams.get("problemId") ?? undefined;
  const difficultyParam = searchParams.get("difficulty");
  const modeParam = searchParams.get("mode");
  const quizDifficultyHint =
    difficultyParam === "easy" || difficultyParam === "medium" || difficultyParam === "hard"
      ? difficultyParam
      : undefined;
  const quizModeHint =
    modeParam === "course_following" ||
    modeParam === "self_paced" ||
    modeParam === "exam_prep" ||
    modeParam === "maintenance"
      ? modeParam
      : undefined;

  return (
    <CourseSubpageShell fallbackTitle={t("course.practice")} logTag="Practice">
      {({ courseId, aiActionsEnabled, canEditCourse }) => (
        <PracticeSection
          courseId={courseId}
          showReview
          aiActionsEnabled={aiActionsEnabled}
          canEditCourse={canEditCourse}
          defaultTab={tab}
          initialProblemId={initialProblemId}
          quizDifficultyHint={quizDifficultyHint}
          quizModeHint={quizModeHint}
        />
      )}
    </CourseSubpageShell>
  );
}
