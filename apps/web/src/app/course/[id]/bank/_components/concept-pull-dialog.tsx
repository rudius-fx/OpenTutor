"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { Play, Sparkles, X } from "lucide-react";
import {
  pullProblemsForConcept,
  updateCourse,
  type CourseConceptItem,
  type PullForConceptResponse,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";

interface ConceptPullDialogProps {
  open: boolean;
  courseId: string;
  concepts: CourseConceptItem[];
  difficultyStructure: Record<string, number>;
  onClose: () => void;
  onStructureSaved: (next: Record<string, number>) => void;
  onPulled: () => void;
}

export function ConceptPullDialog({
  open,
  courseId,
  concepts,
  difficultyStructure,
  onClose,
  onStructureSaved,
  onPulled,
}: ConceptPullDialogProps) {
  const t = useT();
  const router = useRouter();
  const [conceptId, setConceptId] = useState<string>(concepts[0]?.id ?? "");
  const [l1, setL1] = useState<number>(difficultyStructure["1"] ?? 5);
  const [l2, setL2] = useState<number>(difficultyStructure["2"] ?? 3);
  const [l3, setL3] = useState<number>(difficultyStructure["3"] ?? 2);
  const [autoGenerate, setAutoGenerate] = useState(false);
  const [replaceRound, setReplaceRound] = useState(false);
  const [savingStruct, setSavingStruct] = useState(false);
  const [running, setRunning] = useState(false);
  const [preview, setPreview] = useState<PullForConceptResponse | null>(null);

  if (!open) return null;

  const activeConceptId = conceptId || concepts[0]?.id || "";

  const handleSaveStructure = async () => {
    setSavingStruct(true);
    try {
      const next = { "1": l1, "2": l2, "3": l3 };
      await updateCourse(courseId, { metadata: { difficulty_structure: next } });
      onStructureSaved(next);
      toast.success(t("bank.pull.structureSaved"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.pull.failed"));
    } finally {
      setSavingStruct(false);
    }
  };

  const handleRun = async (startRound: boolean) => {
    if (!activeConceptId) return;
    setRunning(true);
    try {
      const res = await pullProblemsForConcept(courseId, {
        concept_id: activeConceptId,
        auto_generate_missing: autoGenerate,
        start_round: startRound,
        replace_active_round: replaceRound,
      });
      setPreview(res);
      onPulled();
      if (startRound && res.round) {
        toast.success(
          t("bank.pull.startedRound").replace("{count}", String(res.selected_count)),
        );
        onClose();
        router.push(`/course/${courseId}/practice?tab=quiz`);
      } else {
        toast.success(
          t("bank.pull.previewDone")
            .replace("{selected}", String(res.selected_count))
            .replace("{generated}", String(res.generated_count)),
        );
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.pull.failed"));
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div
        data-testid="concept-pull-dialog"
        className="w-full max-w-lg rounded-2xl border border-border bg-card p-5 shadow-2xl space-y-4 text-xs"
      >
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-foreground">{t("bank.pull.title")}</h3>
            <p className="text-[11px] text-muted-foreground mt-0.5">{t("bank.pull.subtitle")}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("bank.detail.close")}
            className="rounded-lg p-1 text-muted-foreground hover:bg-muted"
          >
            <X className="size-4" />
          </button>
        </div>

        {/* 课程难度结构配置 */}
        <div className="rounded-xl border border-border/70 bg-muted/20 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-medium text-foreground">{t("bank.pull.structureLabel")}</span>
            <button
              type="button"
              disabled={savingStruct}
              onClick={() => void handleSaveStructure()}
              className="rounded-lg border border-border bg-background px-2.5 py-1 text-[11px] hover:bg-muted"
            >
              {t("bank.pull.saveStructure")}
            </button>
          </div>
          <div className="grid grid-cols-3 gap-2">
            {[
              { label: t("bank.difficulty.1"), value: l1, setter: setL1 },
              { label: t("bank.difficulty.2"), value: l2, setter: setL2 },
              { label: t("bank.difficulty.3"), value: l3, setter: setL3 },
            ].map((item) => (
              <label key={item.label} className="space-y-1 block">
                <span className="text-[11px] text-muted-foreground block">{item.label}</span>
                <input
                  type="number"
                  min={0}
                  max={20}
                  value={item.value}
                  onChange={(e) => item.setter(Math.max(0, Math.min(20, Number(e.target.value) || 0)))}
                  className="w-full rounded-lg border border-border bg-background px-2 py-1 text-xs tabular-nums"
                />
              </label>
            ))}
          </div>
        </div>

        {/* 目标概念选择 */}
        <div className="space-y-1.5">
          <label className="font-medium text-foreground block">{t("bank.pull.selectConcept")}</label>
          <select
            value={activeConceptId}
            onChange={(e) => {
              setConceptId(e.target.value);
              setPreview(null);
            }}
            className="w-full rounded-xl border border-border bg-background px-3 py-2 text-xs"
          >
            {concepts.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.problem_count})
              </option>
            ))}
          </select>
        </div>

        {/* 选项 */}
        <div className="space-y-2">
          <label className="inline-flex items-center gap-2 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={autoGenerate}
              onChange={(e) => setAutoGenerate(e.target.checked)}
            />
            <span>{t("bank.pull.autoGenerate")}</span>
          </label>
          <br />
          <label className="inline-flex items-center gap-2 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={replaceRound}
              onChange={(e) => setReplaceRound(e.target.checked)}
            />
            <span>{t("bank.pull.replaceActiveRound")}</span>
          </label>
        </div>

        {preview && (
          <div className="rounded-xl bg-muted/30 p-3 space-y-1 text-[11px] tabular-nums">
            <p className="font-medium text-foreground">
              {preview.concept_name} · {t("bank.pull.selectedCount").replace("{count}", String(preview.selected_count))}
              {preview.generated_count > 0
                ? ` (${t("bank.pull.generatedCount").replace("{count}", String(preview.generated_count))})`
                : ""}
            </p>
            <p className="text-muted-foreground">
              {t("bank.pull.missingSummary")
                .replace("{l1}", String(preview.missing_by_difficulty["1"] ?? 0))
                .replace("{l2}", String(preview.missing_by_difficulty["2"] ?? 0))
                .replace("{l3}", String(preview.missing_by_difficulty["3"] ?? 0))}
            </p>
          </div>
        )}

        <div className="flex justify-end gap-2 pt-2 border-t border-border/60">
          <button
            type="button"
            disabled={running || !activeConceptId}
            onClick={() => void handleRun(false)}
            className="inline-flex items-center gap-1.5 h-9 rounded-full border border-border px-4 text-xs hover:bg-muted disabled:opacity-40"
          >
            <Sparkles className="size-3.5" />
            {t("bank.pull.previewAction")}
          </button>
          <button
            type="button"
            disabled={running || !activeConceptId}
            onClick={() => void handleRun(true)}
            className="inline-flex items-center gap-1.5 h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
          >
            <Play className="size-3.5" />
            {t("bank.pull.startRoundAction")}
          </button>
        </div>
      </div>
    </div>
  );
}
