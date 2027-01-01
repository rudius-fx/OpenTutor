"use client";

import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import type { WrongAnswer } from "@/lib/api";

interface DiagnosticDraft {
  problemId: string;
  question: string;
  options: Record<string, string> | null;
  selectedAnswer?: string;
  diagnosis?: string;
  pending?: boolean;
}

interface WrongAnswerCardProps {
  item: WrongAnswer;
  index: number;
  draft?: DiagnosticDraft;
  markingId: string | null;
  derivingId: string | null;
  aiActionsEnabled: boolean;
  canDerive?: boolean;
  onMarkMastered: (item: WrongAnswer) => void;
  onDerive: (wrongAnswerId: string) => void;
  onDiagnosticAnswer: (wrongAnswerId: string, answer: string) => void;
}

const CATEGORY_KEYS: Record<string, string> = {
  conceptual: "errorCategory.conceptual",
  procedural: "errorCategory.procedural",
  computational: "errorCategory.computational",
  reading: "errorCategory.reading",
  careless: "errorCategory.careless",
};

const DIAGNOSIS_KEYS: Record<string, string> = {
  fundamental_gap: "diagnosis.fundamentalGap",
  transfer_gap: "diagnosis.transferGap",
  trap_vulnerability: "diagnosis.trapVulnerability",
  carelessness: "diagnosis.carelessness",
  mastered: "diagnosis.mastered",
};

export function WrongAnswerCard({
  item,
  index,
  draft,
  markingId,
  derivingId,
  aiActionsEnabled,
  canDerive = true,
  onMarkMastered,
  onDerive,
  onDiagnosticAnswer,
}: WrongAnswerCardProps) {
  const t = useT();
  const optionKeys = Object.keys(draft?.options ?? {}).sort();

  return (
    <div className="rounded-2xl card-shadow bg-card p-4 space-y-2" data-testid={`wrong-answer-${item.id}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex items-start gap-1 text-sm font-medium">
            <span className="shrink-0">{index + 1}.</span>
            <MarkdownRenderer
              content={item.question ?? t("wrongAnswers.untitled")}
              compact
              className="min-w-0 flex-1"
            />
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <Badge variant="outline">{getQuestionTypeLabel(item.question_type, t)}</Badge>
            {item.error_category ? (
              <Badge variant="secondary">
                {CATEGORY_KEYS[item.error_category]
                  ? t(CATEGORY_KEYS[item.error_category])
                  : item.error_category}
              </Badge>
            ) : null}
            {item.diagnosis ? (
              <Badge variant="secondary">
                {DIAGNOSIS_KEYS[item.diagnosis]
                  ? t(DIAGNOSIS_KEYS[item.diagnosis])
                  : item.diagnosis.replaceAll("_", " ")}
              </Badge>
            ) : null}
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <Button
            size="sm"
            variant="ghost"
            aria-label={t("a11y.markMastered")}
            onClick={() => void onMarkMastered(item)}
            disabled={markingId === item.id || !item.correct_answer}
          >
            {markingId === item.id ? "..." : "\u2713"}
          </Button>
          {canDerive ? (
          <Button
            data-testid={`derive-${item.id}`}
            size="sm"
            variant="outline"
            aria-label={t("a11y.deriveQuestion")}
            onClick={() => void onDerive(item.id)}
            disabled={!aiActionsEnabled || derivingId === item.id}
          >
            {derivingId === item.id ? "..." : t("wrongAnswers.deriveAction")}
          </Button>
          ) : null}
        </div>
      </div>

      {draft ? (
        <div className="rounded-xl bg-muted/30 p-3.5 space-y-2" data-testid={`diagnostic-${item.id}`}>
          <MarkdownRenderer
            content={draft.question}
            compact
            className="text-sm font-medium"
          />
          {optionKeys.map((key) => (
            <button
              key={key}
              type="button"
              data-testid={`diagnostic-${item.id}-${key}`}
              className="flex w-full items-start gap-2 rounded-xl border px-3.5 py-2.5 text-left text-sm hover:border-primary/50"
              onClick={() => void onDiagnosticAnswer(item.id, key)}
              disabled={!aiActionsEnabled || draft.pending}
            >
              <span className="shrink-0 font-medium">{key}.</span>
              <MarkdownRenderer
                content={draft.options?.[key] ?? ""}
                inline
                className="min-w-0 flex-1"
              />
            </button>
          ))}
          {draft.diagnosis ? (
            <p className="text-xs text-muted-foreground" data-testid={`diagnosis-${item.id}`}>
              {draft.diagnosis.replaceAll("_", " ")}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
