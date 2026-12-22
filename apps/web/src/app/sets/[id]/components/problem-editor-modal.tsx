"use client";

import { useState } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT } from "@/lib/i18n-context";
import type {
  ProblemSetProblemCreatePayload,
  ProblemSetProblemUpdatePayload,
  ProblemSetSection,
} from "@/lib/api";

interface ProblemEditorModalProps {
  mode: "create" | "edit";
  sections: ProblemSetSection[];
  initial?: {
    question_type: string;
    question: string;
    options?: Record<string, string> | null;
    correct_answer?: string | null;
    explanation?: string | null;
    difficulty_layer?: number | null;
    knowledge_points?: string[];
    section_id?: string | null;
  } | null;
  onClose: () => void;
  onSubmit: (
    payload: ProblemSetProblemCreatePayload | ProblemSetProblemUpdatePayload,
  ) => Promise<void>;
}

const QUESTION_TYPES = ["mc", "select_all", "tf", "fill_blank", "short_answer", "free_response"] as const;

export function ProblemEditorModal({
  mode,
  sections,
  initial,
  onClose,
  onSubmit,
}: ProblemEditorModalProps) {
  const t = useT();
  const [questionType, setQuestionType] = useState(initial?.question_type || "mc");
  const [question, setQuestion] = useState(initial?.question || "");
  const [optA, setOptA] = useState(initial?.options?.A || "");
  const [optB, setOptB] = useState(initial?.options?.B || "");
  const [optC, setOptC] = useState(initial?.options?.C || "");
  const [optD, setOptD] = useState(initial?.options?.D || "");
  const [correctAnswer, setCorrectAnswer] = useState(initial?.correct_answer || "");
  const [explanation, setExplanation] = useState(initial?.explanation || "");
  const [difficultyLayer, setDifficultyLayer] = useState<number>(initial?.difficulty_layer || 2);
  const [kpText, setKpText] = useState((initial?.knowledge_points ?? []).join(", "));
  const [sectionId, setSectionId] = useState<string>(initial?.section_id || "");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isChoice = questionType === "mc" || questionType === "select_all";

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!question.trim() || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      let options: Record<string, string> | null = null;
      if (isChoice) {
        const built: Record<string, string> = {};
        if (optA.trim()) built.A = optA.trim();
        if (optB.trim()) built.B = optB.trim();
        if (optC.trim()) built.C = optC.trim();
        if (optD.trim()) built.D = optD.trim();
        options = Object.keys(built).length > 0 ? built : null;
      }
      const kps = kpText
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);

      const base = {
        question_type: questionType,
        question: question.trim(),
        options,
        correct_answer: correctAnswer.trim() || null,
        explanation: explanation.trim() || null,
        difficulty_layer: difficultyLayer,
        knowledge_points: kps,
        section_id: sectionId || null,
        ...(mode === "edit" && !sectionId ? { clear_section: true } : {}),
      };
      await onSubmit(base);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs">
      <div className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-2xl border border-border bg-card p-6 shadow-xl">
        <div className="flex items-center justify-between gap-2 pb-4 border-b border-border/60">
          <h2 className="text-base font-semibold text-foreground">
            {mode === "create" ? t("workshop.addProblemBtn") : t("common.edit")}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="rounded-lg p-1 text-muted-foreground hover:bg-muted/60 hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3.5">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="space-y-1">
              <label className="text-xs font-medium text-foreground">{t("bank.questionType")}</label>
              <select
                value={questionType}
                onChange={(e) => setQuestionType(e.target.value)}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs text-foreground"
              >
                {QUESTION_TYPES.map((qt) => (
                  <option key={qt} value={qt}>
                    {t(`questionType.${qt}`)}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-foreground">{t("bank.difficulty")}</label>
              <select
                value={difficultyLayer}
                onChange={(e) => setDifficultyLayer(Number(e.target.value))}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs text-foreground"
              >
                <option value={1}>L1</option>
                <option value={2}>L2</option>
                <option value={3}>L3</option>
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-foreground">
                {t("workshop.problemSectionLabel")}
              </label>
              <select
                value={sectionId}
                onChange={(e) => setSectionId(e.target.value)}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs text-foreground"
              >
                <option value="">{t("workshop.problemNoSection")}</option>
                {sections.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.problemQuestionLabel")}
            </label>
            <textarea
              required
              rows={3}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground"
            />
          </div>

          {isChoice && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {[
                { key: "A", val: optA, set: setOptA },
                { key: "B", val: optB, set: setOptB },
                { key: "C", val: optC, set: setOptC },
                { key: "D", val: optD, set: setOptD },
              ].map((o) => (
                <div key={o.key} className="flex items-center gap-2">
                  <span className="w-5 text-xs font-semibold text-muted-foreground">{o.key}.</span>
                  <input
                    type="text"
                    value={o.val}
                    onChange={(e) => o.set(e.target.value)}
                    className="flex-1 rounded-xl border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
                  />
                </div>
              ))}
            </div>
          )}

          <div className="space-y-1">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.problemAnswerLabel")}
            </label>
            <input
              type="text"
              value={correctAnswer}
              onChange={(e) => setCorrectAnswer(e.target.value)}
              placeholder={questionType === "mc" ? "A" : questionType === "tf" ? "true / false" : ""}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground"
            />
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.problemExplanationLabel")}
            </label>
            <textarea
              rows={2}
              value={explanation}
              onChange={(e) => setExplanation(e.target.value)}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground"
            />
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.fieldTags")}
            </label>
            <input
              type="text"
              value={kpText}
              onChange={(e) => setKpText(e.target.value)}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs text-foreground"
            />
          </div>

          {error && (
            <div className="rounded-xl bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" size="sm" disabled={submitting || !question.trim()}>
              {submitting ? t("common.saving") : t("common.save")}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
