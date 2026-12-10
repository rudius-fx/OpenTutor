"use client";

import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { WrongAnswersView } from "@/components/sections/practice/wrong-answers-view";

export default function WrongAnswersPage() {
  return (
    <CourseSubpageShell fallbackTitle="Wrong Answers" logTag="WrongAnswers">
      {({ courseId }) => <WrongAnswersView courseId={courseId} />}
    </CourseSubpageShell>
  );
}
