"use client";

import type { Step } from "./types";
import { STEP_LABELS } from "./types";

interface StepIndicatorProps {
  currentStep: Step;
  simplified?: boolean;
  t: (key: string) => string;
}

export function StepIndicator({ currentStep, simplified = false, t }: StepIndicatorProps) {
  const steps = simplified ? STEP_LABELS.filter((s) => s.key !== "mode") : STEP_LABELS;
  const currentIndex = steps.findIndex((s) => s.key === currentStep);
  return (
    <div className="flex items-center gap-2 text-xs">
      {steps.map((s, i) => {
        let colorClass = "text-muted-foreground";
        if (i < currentIndex) {
          colorClass = "text-brand font-medium";
        } else if (i === currentIndex) {
          colorClass = "text-foreground font-semibold";
        }

        return (
          <span key={s.key} className="flex items-center gap-2">
            {i > 0 && <span className="text-muted-foreground">/</span>}
            <span className={colorClass}>
              {i + 1}. {t(s.labelKey)}
            </span>
          </span>
        );
      })}
    </div>
  );
}
