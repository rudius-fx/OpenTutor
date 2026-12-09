"use client";

import { useEffect, useState } from "react";
import { useT } from "@/lib/i18n-context";
import {
  updateProblem,
  type QuizProblemDetail,
  type UpdateProblemPayload,
} from "@/lib/api";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { toast } from "sonner";

interface QuizEditDialogProps {
  open: boolean;
  detail: QuizProblemDetail | null;
  loading?: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (updated: QuizProblemDetail) => void;
}

export function QuizEditDialog({
  open,
  detail,
  loading = false,
  onOpenChange,
  onSaved,
}: QuizEditDialogProps) {
  const t = useT();
  const [question, setQuestion] = useState("");
  const [options, setOptions] = useState<Record<string, string>>({});
  const [correctAnswer, setCorrectAnswer] = useState("");
  const [explanation, setExplanation] = useState("");
  const [difficultyLayer, setDifficultyLayer] = useState<number>(1);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!detail) return;
    setQuestion(detail.question ?? "");
    setOptions(detail.options ? { ...detail.options } : {});
    setCorrectAnswer(detail.correct_answer ?? "");
    setExplanation(detail.explanation ?? "");
    setDifficultyLayer(detail.difficulty_layer ?? 1);
  }, [detail]);

  const qtype = detail?.question_type ?? "";
  const isTrueFalse = qtype === "tf" || qtype === "true_false";
  const hasOptions = (qtype === "mc" || qtype === "select_all") && Object.keys(options).length > 0;
  const optionKeys = Object.keys(options).sort();

  const handleSave = async () => {
    if (!detail || saving) return;
    const trimmedQuestion = question.trim();
    if (!trimmedQuestion) {
      toast.error(t("quiz.edit.questionRequired"));
      return;
    }

    const payload: UpdateProblemPayload = {
      question: trimmedQuestion,
      explanation: explanation.trim(),
      difficulty_layer: difficultyLayer,
    };

    if (hasOptions) {
      payload.options = options;
    }
    if (correctAnswer.trim() !== (detail.correct_answer ?? "").trim() || hasOptions) {
      payload.correct_answer = correctAnswer.trim();
    }

    setSaving(true);
    try {
      const updated = await updateProblem(detail.id, payload);
      toast.success(t("quiz.edit.saved"));
      onSaved(updated);
      onOpenChange(false);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.edit.failed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl max-h-[85vh] overflow-y-auto" data-testid="quiz-edit-dialog">
        <DialogHeader>
          <DialogTitle>{t("quiz.edit.title")}</DialogTitle>
          <DialogDescription>{t("quiz.edit.description")}</DialogDescription>
        </DialogHeader>

        {loading || !detail ? (
          <div className="py-8 text-center text-sm text-muted-foreground animate-pulse">
            {t("general.loading")}
          </div>
        ) : (
          <div className="space-y-4">
            <label className="block space-y-1.5 text-sm">
              <span className="font-medium text-foreground">{t("quiz.edit.questionLabel")}</span>
              <textarea
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                rows={3}
                className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
              />
            </label>

            {hasOptions ? (
              <div className="space-y-2">
                <span className="text-sm font-medium text-foreground">{t("quiz.edit.optionsLabel")}</span>
                <div className="space-y-2">
                  {optionKeys.map((key) => (
                    <div key={key} className="flex items-center gap-2">
                      <span className="w-7 text-xs font-semibold text-muted-foreground text-center shrink-0">
                        {key}
                      </span>
                      <Input
                        value={options[key] ?? ""}
                        onChange={(e) =>
                          setOptions((prev) => ({ ...prev, [key]: e.target.value }))
                        }
                      />
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label className="block space-y-1.5 text-sm">
                <span className="font-medium text-foreground">{t("quiz.edit.answerLabel")}</span>
                {isTrueFalse ? (
                  <select
                    value={correctAnswer.toLowerCase() === "false" ? "False" : "True"}
                    onChange={(e) => setCorrectAnswer(e.target.value)}
                    className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm"
                  >
                    <option value="True">{t("quiz.trueOption")}</option>
                    <option value="False">{t("quiz.falseOption")}</option>
                  </select>
                ) : qtype === "mc" && optionKeys.length > 0 ? (
                  <select
                    value={correctAnswer}
                    onChange={(e) => setCorrectAnswer(e.target.value)}
                    className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm"
                  >
                    {optionKeys.map((key) => (
                      <option key={key} value={key}>
                        {key}
                      </option>
                    ))}
                  </select>
                ) : (
                  <Input
                    value={correctAnswer}
                    onChange={(e) => setCorrectAnswer(e.target.value)}
                    placeholder={qtype === "select_all" ? "A,B" : ""}
                  />
                )}
              </label>

              <label className="block space-y-1.5 text-sm">
                <span className="font-medium text-foreground">{t("quiz.edit.difficultyLabel")}</span>
                <select
                  value={difficultyLayer}
                  onChange={(e) => setDifficultyLayer(Number(e.target.value))}
                  className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm"
                >
                  <option value={1}>L1 · {t("quiz.difficulty.easy")}</option>
                  <option value={2}>L2 · {t("quiz.difficulty.medium")}</option>
                  <option value={3}>L3 · {t("quiz.difficulty.hard")}</option>
                </select>
              </label>
            </div>

            <label className="block space-y-1.5 text-sm">
              <span className="font-medium text-foreground">{t("quiz.edit.explanationLabel")}</span>
              <textarea
                value={explanation}
                onChange={(e) => setExplanation(e.target.value)}
                rows={3}
                className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
              />
            </label>
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            {t("general.cancel")}
          </Button>
          <Button type="button" onClick={() => void handleSave()} disabled={saving || loading || !detail}>
            {saving ? t("settings.saving") : t("quiz.edit.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
