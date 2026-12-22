"use client";

import { Suspense, lazy, useState } from "react";
import { Button } from "@/components/ui/button";
import type { PracticeTab } from "@/components/sections/practice-section";
import type { QuizDifficulty } from "./unit-utils";

const PracticeSection = lazy(() =>
  import("@/components/sections/practice-section").then((m) => ({ default: m.PracticeSection })),
);

type TranslateFn = (key: string) => string;

export type PracticeScope = "chapter" | "course";
export type DifficultyChoice = "auto" | QuizDifficulty;

interface PracticePanelProps {
  courseId: string;
  nodeId: string;
  scope: PracticeScope;
  onScopeChange: (scope: PracticeScope) => void;
  difficultyChoice: DifficultyChoice;
  onDifficultyChoiceChange: (choice: DifficultyChoice) => void;
  effectiveDifficulty: QuizDifficulty;
  quizModeHint: "course_following" | "self_paced" | "exam_prep";
  aiActionsEnabled: boolean;
  canEditCourse?: boolean;
  generatingQuiz: boolean;
  focusNewestTrigger: number;
  onGenerateQuiz: () => Promise<void>;
  t: TranslateFn;
}

export function PracticePanel({
  courseId,
  nodeId,
  scope,
  onScopeChange,
  difficultyChoice,
  onDifficultyChoiceChange,
  effectiveDifficulty,
  quizModeHint,
  aiActionsEnabled,
  canEditCourse = true,
  generatingQuiz,
  focusNewestTrigger,
  onGenerateQuiz,
  t,
}: PracticePanelProps) {
  const [activeTab, setActiveTab] = useState<PracticeTab>("quiz");

  return (
    <section
      data-testid="unit-practice-panel"
      className="rounded-2xl bg-card card-shadow border border-border/60 flex flex-col min-h-[420px] lg:min-h-0 lg:h-full overflow-hidden"
    >
      <div className="flex flex-wrap items-center gap-2 px-3.5 py-2.5 border-b border-border/60 bg-muted/20 shrink-0">
        <div
          role="group"
          aria-label={t("unit.practice.scopeLabel")}
          className="inline-flex items-center rounded-lg bg-muted p-0.5 text-xs"
        >
          <button
            type="button"
            aria-pressed={scope === "chapter"}
            data-testid="unit-scope-chapter"
            onClick={() => onScopeChange("chapter")}
            className={`px-2 py-1 rounded-md transition-colors ${
              scope === "chapter"
                ? "bg-background text-foreground font-medium shadow-xs"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            {t("unit.practice.scopeChapter")}
          </button>
          <button
            type="button"
            aria-pressed={scope === "course"}
            data-testid="unit-scope-course"
            onClick={() => onScopeChange("course")}
            className={`px-2 py-1 rounded-md transition-colors ${
              scope === "course"
                ? "bg-background text-foreground font-medium shadow-xs"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            {t("unit.practice.scopeCourse")}
          </button>
        </div>

        {canEditCourse && activeTab === "quiz" ? (
          <div className="ml-auto flex items-center gap-1.5">
            <select
              value={difficultyChoice}
              onChange={(e) => onDifficultyChoiceChange(e.target.value as DifficultyChoice)}
              aria-label={t("unit.practice.difficultyLabel")}
              className="h-7 rounded-md border border-border bg-background px-2 text-xs text-foreground"
            >
              <option value="auto">{t("unit.difficulty.auto")}</option>
              <option value="easy">{t("unit.difficulty.easy")}</option>
              <option value="medium">{t("unit.difficulty.medium")}</option>
              <option value="hard">{t("unit.difficulty.hard")}</option>
            </select>

            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid="unit-generate-quiz-btn"
              className="h-7 px-2.5 text-xs"
              disabled={!aiActionsEnabled || generatingQuiz}
              onClick={() => void onGenerateQuiz()}
            >
              {generatingQuiz
                ? t("unit.generating")
                : scope === "chapter"
                  ? `+ ${t("unit.practice.generateChapter")}`
                  : `+ ${t("unit.practice.generateCourse")}`}
            </Button>
          </div>
        ) : null}
      </div>

      <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
        <Suspense fallback={<div className="p-4 text-sm text-muted-foreground animate-pulse">{t("unit.loading.practice")}</div>}>
          <PracticeSection
            courseId={courseId}
            showReview={false}
            aiActionsEnabled={aiActionsEnabled}
            canEditCourse={canEditCourse}
            defaultTab="quiz"
            contentNodeId={scope === "chapter" ? nodeId : undefined}
            includeDescendants={true}
            hideInlineGenerate={true}
            onExtractOverride={onGenerateQuiz}
            focusNewestTrigger={focusNewestTrigger}
            quizDifficultyHint={effectiveDifficulty}
            quizModeHint={quizModeHint}
            onActiveTabChange={setActiveTab}
          />
        </Suspense>
      </div>
    </section>
  );
}
