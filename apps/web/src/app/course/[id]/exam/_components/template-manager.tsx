"use client";

import { useState } from "react";
import { ArrowDown, ArrowUp, CopyPlus, Pencil, Plus, Trash2, Wand2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  createExamTemplate,
  deleteExamTemplate,
  generatePapersFromTemplate,
  updateExamTemplate,
  type ConceptMode,
  type CourseConceptItem,
  type ExamTemplate,
  type ExamTemplateSectionSpec,
  type ShortageStrategy,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";

const QUESTION_TYPES = [
  "mc",
  "select_all",
  "tf",
  "fill_blank",
  "short_answer",
  "coding",
  "free_response",
] as const;

const ALL_PRIORITIES: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

function createEmptySection(idx: number): ExamTemplateSectionSpec {
  return {
    title: `${idx}. 单选题`,
    question_type: "mc",
    count: 5,
    points_per_question: 2,
    source_priorities: null,
    source_labels: null,
    difficulty_layers: null,
    concept_mode: "any",
    concept_ids: [],
    concept_quotas: [],
  };
}

interface TemplateManagerProps {
  courseId: string;
  templates: ExamTemplate[];
  concepts: CourseConceptItem[];
  sourceLabels: SourceLabelItem[];
  onSourceLabelsUpdated: (labels: SourceLabelItem[]) => void;
  onTemplatesChanged: () => void;
  onPapersGenerated: () => void;
}

export function TemplateManager({
  courseId,
  templates,
  concepts,
  sourceLabels,
  onSourceLabelsUpdated,
  onTemplatesChanged,
  onPapersGenerated,
}: TemplateManagerProps) {
  const t = useT();
  const tf = useTF();

  // 新建/编辑模板抽屉状态
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [durationMinutes, setDurationMinutes] = useState<number | null>(120);
  const [sections, setSections] = useState<ExamTemplateSectionSpec[]>([createEmptySection(1)]);
  const [saving, setSaving] = useState(false);

  // 批量生成平行卷状态
  const [genTemplate, setGenTemplate] = useState<ExamTemplate | null>(null);
  const [genCount, setGenCount] = useState(2);
  const [genPrefix, setGenPrefix] = useState("");
  const [genStrategy, setGenStrategy] = useState<ShortageStrategy>("mark_gap");
  const [genUnanswered, setGenUnanswered] = useState(false);
  const [generating, setGenerating] = useState(false);

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const openCreate = () => {
    setEditingId(null);
    setTitle("");
    setDescription("");
    setDurationMinutes(120);
    setSections([createEmptySection(1)]);
    setError(null);
    setEditorOpen(true);
  };

  const openEdit = (tpl: ExamTemplate) => {
    setEditingId(tpl.id);
    setTitle(tpl.title);
    setDescription(tpl.description ?? "");
    setDurationMinutes(tpl.duration_minutes);
    setSections(
      tpl.sections.length > 0
        ? tpl.sections.map((s) => ({
            ...s,
            concept_ids: [...(s.concept_ids ?? [])],
            concept_quotas: [...(s.concept_quotas ?? [])],
          }))
        : [createEmptySection(1)],
    );
    setError(null);
    setEditorOpen(true);
  };

  const updateSection = (idx: number, patch: Partial<ExamTemplateSectionSpec>) => {
    setSections((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)));
  };

  const moveSection = (idx: number, dir: -1 | 1) => {
    setSections((prev) => {
      const target = idx + dir;
      if (target < 0 || target >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return copy;
    });
  };

  const handleSaveTemplate = async () => {
    if (!title.trim() || sections.length === 0) return;
    setSaving(true);
    setError(null);
    try {
      if (editingId) {
        await updateExamTemplate(editingId, {
          title: title.trim(),
          description: description.trim() || null,
          duration_minutes: durationMinutes,
          sections,
        });
      } else {
        await createExamTemplate(courseId, {
          title: title.trim(),
          description: description.trim() || null,
          duration_minutes: durationMinutes,
          sections,
        });
      }
      setEditorOpen(false);
      setNotice(t("exam.templateSaved"));
      onTemplatesChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.templateSaveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteTemplate = async (tplId: string) => {
    try {
      await deleteExamTemplate(tplId);
      onTemplatesChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.templateDeleteFailed"));
    }
  };

  const handleGeneratePapers = async () => {
    if (!genTemplate) return;
    setGenerating(true);
    setError(null);
    setNotice(null);
    try {
      const res = await generatePapersFromTemplate(courseId, {
        template_id: genTemplate.id,
        count: genCount,
        title_prefix: genPrefix.trim() || genTemplate.title,
        shortage_strategy: genStrategy,
        unanswered_only: genUnanswered,
      });
      setGenTemplate(null);
      setNotice(
        tf("exam.generateSuccess", {
          count: res.papers.length,
          aiCount: res.generated_ai_problems,
        }),
      );
      onPapersGenerated();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.generateFailed"));
    } finally {
      setGenerating(false);
    }
  };

  const editorTotalQuestions = sections.reduce((sum, s) => sum + (Number(s.count) || 0), 0);
  const editorTotalPoints = sections.reduce(
    (sum, s) => sum + (Number(s.count) || 0) * (Number(s.points_per_question) || 0),
    0,
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold">{t("exam.templatesTitle")}</h2>
          <p className="text-xs text-muted-foreground">{t("exam.templatesSubtitle")}</p>
        </div>
        <Button size="sm" onClick={openCreate} className="gap-1.5">
          <Plus className="size-4" />
          {t("exam.newTemplateBtn")}
        </Button>
      </div>

      {notice && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
          {notice}
        </div>
      )}
      {error && (
        <div className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      )}

      {/* 模板编辑器 */}
      {editorOpen && (
        <div className="rounded-2xl border border-brand/40 bg-card p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">
              {editingId ? t("exam.editTemplateTitle") : t("exam.createTemplateTitle")}
            </h3>
            <span className="text-xs font-medium text-brand">
              {tf("exam.templateLiveTotals", {
                questions: editorTotalQuestions,
                points: Math.round(editorTotalPoints * 10) / 10,
              })}
            </span>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="text-muted-foreground">{t("exam.templateNameLabel")}</span>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={t("exam.templateNamePlaceholder")}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-muted-foreground">{t("exam.durationLabel")}</span>
              <select
                value={durationMinutes === null ? "unlimited" : String(durationMinutes)}
                onChange={(e) =>
                  setDurationMinutes(e.target.value === "unlimited" ? null : Number(e.target.value))
                }
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              >
                <option value="unlimited">{t("exam.durationUnlimited")}</option>
                <option value="45">{t("exam.minutesShort").replace("{count}", "45")}</option>
                <option value="60">{t("exam.minutesShort").replace("{count}", "60")}</option>
                <option value="90">{t("exam.minutesShort").replace("{count}", "90")}</option>
                <option value="120">{t("exam.minutesShort").replace("{count}", "120")}</option>
                <option value="150">{t("exam.minutesShort").replace("{count}", "150")}</option>
                <option value="180">{t("exam.minutesShort").replace("{count}", "180")}</option>
              </select>
            </label>
          </div>

          {/* 大题列表 */}
          <div className="space-y-3">
            {sections.map((sec, idx) => (
              <div
                key={idx}
                className="rounded-xl border border-border/70 bg-muted/20 p-3.5 space-y-3"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={sec.title}
                    onChange={(e) => updateSection(idx, { title: e.target.value })}
                    className="h-8 flex-1 min-w-[140px] rounded-lg border border-border bg-background px-2.5 text-xs font-medium"
                  />
                  <select
                    value={sec.question_type}
                    onChange={(e) => updateSection(idx, { question_type: e.target.value })}
                    className="h-8 rounded-lg border border-border bg-background px-2 text-xs"
                  >
                    {QUESTION_TYPES.map((qt) => (
                      <option key={qt} value={qt}>
                        {getQuestionTypeLabel(qt, t)}
                      </option>
                    ))}
                  </select>
                  <label className="inline-flex items-center gap-1 text-xs">
                    <span className="text-muted-foreground">{t("exam.sectionCountShort")}</span>
                    <input
                      type="number"
                      min={1}
                      max={100}
                      value={sec.count}
                      onChange={(e) =>
                        updateSection(idx, { count: Math.max(1, Math.min(100, Number(e.target.value) || 1)) })
                      }
                      className="h-8 w-16 rounded-lg border border-border bg-background px-2 text-xs"
                    />
                  </label>
                  <label className="inline-flex items-center gap-1 text-xs">
                    <span className="text-muted-foreground">{t("exam.sectionPointsShort")}</span>
                    <input
                      type="number"
                      step="0.5"
                      min={0.5}
                      max={100}
                      value={sec.points_per_question}
                      onChange={(e) =>
                        updateSection(idx, {
                          points_per_question: Math.max(0.5, Number(e.target.value) || 1),
                        })
                      }
                      className="h-8 w-16 rounded-lg border border-border bg-background px-2 text-xs"
                    />
                  </label>
                  <div className="flex items-center gap-1 ml-auto">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      disabled={idx === 0}
                      onClick={() => moveSection(idx, -1)}
                    >
                      <ArrowUp className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      disabled={idx === sections.length - 1}
                      onClick={() => moveSection(idx, 1)}
                    >
                      <ArrowDown className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      disabled={sections.length <= 1}
                      onClick={() => setSections((prev) => prev.filter((_, i) => i !== idx))}
                      className="text-destructive"
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </div>

                {/* 来源优先级、出处标签与知识点模式 */}
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 text-xs">
                  <div className="space-y-1">
                    <span className="text-[11px] text-muted-foreground">{t("exam.sourcePriorityFilter")}</span>
                    <div className="flex flex-wrap gap-1">
                      {ALL_PRIORITIES.map((p) => {
                        const active = (sec.source_priorities ?? []).includes(p);
                        return (
                          <button
                            key={p}
                            type="button"
                            onClick={() => {
                              const cur = sec.source_priorities ?? [];
                              const next = active ? cur.filter((x) => x !== p) : [...cur, p];
                              updateSection(idx, { source_priorities: next.length > 0 ? next : null });
                            }}
                            className={`rounded border px-1.5 py-0.5 text-[11px] ${
                              active
                                ? "border-brand bg-brand/10 text-brand"
                                : "border-border bg-background text-muted-foreground"
                            }`}
                          >
                            {t(`bank.priority.${p}`)}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div className="space-y-1">
                    <span className="text-[11px] text-muted-foreground">{t("bank.sourceLabelTitle")}</span>
                    <SourceLabelCombobox
                      courseId={courseId}
                      labels={sourceLabels}
                      value={(sec.source_labels ?? [])[0] ?? ""}
                      onChange={(val) =>
                        updateSection(idx, { source_labels: val ? [val] : null })
                      }
                      onLabelsUpdated={onSourceLabelsUpdated}
                      emptyOptionLabel={t("bank.filter.allSourceLabels")}
                    />
                  </div>

                  <div className="space-y-1">
                    <span className="text-[11px] text-muted-foreground">{t("exam.conceptModeLabel")}</span>
                    <select
                      value={sec.concept_mode}
                      onChange={(e) =>
                        updateSection(idx, { concept_mode: e.target.value as ConceptMode })
                      }
                      className="block h-9 w-full rounded-lg border border-border bg-background px-2 text-xs"
                    >
                      <option value="any">{t("exam.conceptModeAny")}</option>
                      <option value="pool">{t("exam.conceptModePool")}</option>
                      <option value="quotas">{t("exam.conceptModeQuotas")}</option>
                    </select>
                  </div>
                </div>

                {/* 知识点范围池 / 必考子配额 */}
                {sec.concept_mode === "pool" && concepts.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {concepts.map((c) => {
                      const active = sec.concept_ids.includes(c.id);
                      return (
                        <button
                          key={c.id}
                          type="button"
                          onClick={() => {
                            const next = active
                              ? sec.concept_ids.filter((id) => id !== c.id)
                              : [...sec.concept_ids, c.id];
                            updateSection(idx, { concept_ids: next });
                          }}
                          className={`rounded-md border px-2 py-0.5 text-[11px] ${
                            active
                              ? "border-brand bg-brand/10 text-brand"
                              : "border-border bg-background text-muted-foreground"
                          }`}
                        >
                          {c.name}
                        </button>
                      );
                    })}
                  </div>
                )}

                {sec.concept_mode === "quotas" && (
                  <div className="space-y-1.5 pt-1">
                    {sec.concept_quotas.map((q, qIdx) => (
                      <div key={qIdx} className="flex items-center gap-2 text-xs">
                        <select
                          value={q.concept_id}
                          onChange={(e) => {
                            const next = sec.concept_quotas.map((item, j) =>
                              j === qIdx ? { ...item, concept_id: e.target.value } : item,
                            );
                            updateSection(idx, { concept_quotas: next });
                          }}
                          className="h-8 flex-1 rounded-lg border border-border bg-background px-2 text-xs"
                        >
                          {concepts.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                        <input
                          type="number"
                          min={1}
                          max={sec.count}
                          value={q.count}
                          onChange={(e) => {
                            const next = sec.concept_quotas.map((item, j) =>
                              j === qIdx
                                ? { ...item, count: Math.max(1, Number(e.target.value) || 1) }
                                : item,
                            );
                            updateSection(idx, { concept_quotas: next });
                          }}
                          className="h-8 w-16 rounded-lg border border-border bg-background px-2 text-xs"
                        />
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-xs"
                          onClick={() =>
                            updateSection(idx, {
                              concept_quotas: sec.concept_quotas.filter((_, j) => j !== qIdx),
                            })
                          }
                        >
                          <Trash2 className="size-3.5 text-destructive" />
                        </Button>
                      </div>
                    ))}
                    {concepts.length > 0 && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() =>
                          updateSection(idx, {
                            concept_quotas: [
                              ...sec.concept_quotas,
                              { concept_id: concepts[0].id, count: 1 },
                            ],
                          })
                        }
                        className="h-7 text-[11px] gap-1"
                      >
                        <Plus className="size-3" />
                        {t("exam.addConceptQuotaBtn")}
                      </Button>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setSections((prev) => [...prev, createEmptySection(prev.length + 1)])}
              className="gap-1"
            >
              <Plus className="size-3.5" />
              {t("exam.addSectionBtn")}
            </Button>
            <div className="flex items-center gap-2">
              <Button variant="ghost" size="sm" onClick={() => setEditorOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button size="sm" onClick={() => void handleSaveTemplate()} disabled={saving}>
                {saving ? t("exam.saving") : t("exam.saveTemplateBtn")}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* 批量生成平行卷弹窗面板 */}
      {genTemplate && (
        <div className="rounded-2xl border border-brand/40 bg-brand/5 p-5 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold flex items-center gap-1.5">
              <Wand2 className="size-4 text-brand" />
              {tf("exam.generateFromTemplateTitle", { title: genTemplate.title })}
            </h3>
            <Button variant="ghost" size="sm" onClick={() => setGenTemplate(null)}>
              {t("common.cancel")}
            </Button>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-xs">
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.generateCountLabel")}</span>
              <input
                type="number"
                min={1}
                max={10}
                value={genCount}
                onChange={(e) => setGenCount(Math.max(1, Math.min(10, Number(e.target.value) || 1)))}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              />
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="text-muted-foreground">{t("exam.generatePrefixLabel")}</span>
              <input
                type="text"
                value={genPrefix}
                onChange={(e) => setGenPrefix(e.target.value)}
                placeholder={genTemplate.title}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              />
            </label>
          </div>
          <div className="space-y-1.5 text-xs">
            <div className="text-muted-foreground">{t("exam.shortageStrategyLabel")}</div>
            <div className="flex flex-wrap gap-3">
              {(["mark_gap", "ai_fill", "allow_reuse"] as ShortageStrategy[]).map((st) => (
                <label key={st} className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="radio"
                    name="shortageStrategy"
                    checked={genStrategy === st}
                    onChange={() => setGenStrategy(st)}
                  />
                  <span>{t(`exam.shortage.${st}`)}</span>
                </label>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="inline-flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
              <input
                type="checkbox"
                checked={genUnanswered}
                onChange={(e) => setGenUnanswered(e.target.checked)}
              />
              {t("exam.unansweredOnly")}
            </label>
            <Button size="sm" onClick={() => void handleGeneratePapers()} disabled={generating}>
              {generating ? t("exam.generating") : t("exam.confirmGenerateBtn")}
            </Button>
          </div>
        </div>
      )}

      {/* 模板列表 */}
      {templates.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-border p-8 text-center text-xs text-muted-foreground">
          {t("exam.templatesEmpty")}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {templates.map((tpl) => (
            <div
              key={tpl.id}
              className="rounded-2xl border border-border/60 bg-card/60 p-4 space-y-3"
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold">{tpl.title}</h3>
                  <div className="text-xs text-muted-foreground mt-0.5">
                    {tf("exam.templateCardMeta", {
                      questions: tpl.total_questions,
                      points: tpl.total_points,
                      duration: tpl.duration_minutes ? `${tpl.duration_minutes} min` : t("exam.durationUnlimited"),
                    })}
                  </div>
                </div>
                <div className="flex items-center gap-1">
                  <Button variant="ghost" size="icon-xs" onClick={() => openEdit(tpl)}>
                    <Pencil className="size-3.5" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    onClick={() => void handleDeleteTemplate(tpl.id)}
                    className="text-destructive"
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {tpl.sections.map((s, i) => (
                  <span
                    key={s.id ?? i}
                    className="rounded-md bg-muted px-2 py-0.5 text-[11px] text-muted-foreground"
                  >
                    {s.title} · {s.count}×{s.points_per_question}
                  </span>
                ))}
              </div>
              <Button
                size="sm"
                variant="outline"
                className="w-full gap-1.5"
                onClick={() => {
                  setGenTemplate(tpl);
                  setGenPrefix(tpl.title);
                  setGenCount(2);
                }}
              >
                <CopyPlus className="size-3.5" />
                {t("exam.batchGenerateBtn")}
              </Button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
