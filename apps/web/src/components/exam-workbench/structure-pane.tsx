"use client";

import {
  ArrowDown,
  ArrowUp,
  LayoutTemplate,
  Plus,
  Sparkles,
  Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import type { ExamTemplate, SourceLabelItem } from "@/lib/api";
import {
  computeWorkbenchTotals,
  type WorkbenchMode,
  type WorkbenchSectionDraft,
} from "./types";

const QUESTION_TYPE_OPTIONS = [
  "mc",
  "select_all",
  "tf",
  "fill_blank",
  "short_answer",
  "coding",
] as const;

export interface StructurePaneProps {
  mode: WorkbenchMode;
  courseId?: string;
  title: string;
  durationMinutes: string;
  year: string;
  sourceLabel: string;
  sourceLabels?: SourceLabelItem[];
  templates?: ExamTemplate[];
  selectedTemplateId: string;
  autofilling: boolean;
  sections: WorkbenchSectionDraft[];
  activeSectionId: string;
  onTitleChange: (value: string) => void;
  onDurationChange: (value: string) => void;
  onYearChange: (value: string) => void;
  onSourceLabelChange: (value: string) => void;
  onSourceLabelsUpdated?: (labels: SourceLabelItem[]) => void;
  onSelectActiveSection: (sectionId: string) => void;
  onAddSection: () => void;
  onDeleteSection: (sectionId: string) => void;
  onMoveSection: (sectionId: string, direction: -1 | 1) => void;
  onUpdateSection: (
    sectionId: string,
    patch: Partial<Pick<WorkbenchSectionDraft, "title" | "question_type" | "points_per_question" | "target_count">>,
  ) => void;
  onMoveProblemInSection: (sectionId: string, problemId: string, direction: -1 | 1) => void;
  onTransferProblem: (fromSectionId: string, toSectionId: string, problemId: string) => void;
  onRemoveProblem: (problemId: string) => void;
  onApplyTemplate?: (templateId: string) => void;
  onAutofillAllGaps?: () => void;
  onAutofillSectionGap?: (sectionId: string) => void;
}

export function StructurePane({
  mode,
  courseId,
  title,
  durationMinutes,
  year,
  sourceLabel,
  sourceLabels = [],
  templates = [],
  selectedTemplateId,
  autofilling,
  sections,
  activeSectionId,
  onTitleChange,
  onDurationChange,
  onYearChange,
  onSourceLabelChange,
  onSourceLabelsUpdated,
  onSelectActiveSection,
  onAddSection,
  onDeleteSection,
  onMoveSection,
  onUpdateSection,
  onMoveProblemInSection,
  onTransferProblem,
  onRemoveProblem,
  onApplyTemplate,
  onAutofillAllGaps,
  onAutofillSectionGap,
}: StructurePaneProps) {
  const t = useT();
  const tf = useTF();
  const totals = computeWorkbenchTotals(sections);

  let runningIndex = 0;

  return (
    <section
      data-testid="workbench-structure-pane"
      className="flex flex-col rounded-2xl border border-border/70 bg-card overflow-hidden"
    >
      {/* 卷头元数据 */}
      <div className="border-b border-border/60 bg-muted/20 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-foreground">
            {t("exam.workbench.structureTitle")}
          </h3>
          <div
            data-testid="workbench-totals"
            className="flex flex-wrap items-center gap-2 text-xs"
          >
            <span className="rounded-full bg-muted px-2.5 py-0.5 font-medium text-foreground">
              {tf("exam.workbench.totalQuestionsBadge", { count: totals.totalQuestions })}
            </span>
            <span className="rounded-full bg-brand/15 px-2.5 py-0.5 font-semibold text-brand">
              {tf("exam.workbench.totalPointsBadge", { points: totals.totalPoints })}
            </span>
            {totals.totalGaps > 0 && (
              <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                {tf("exam.workbench.gapBadge", { count: totals.totalGaps })}
              </span>
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <label className="space-y-1 text-xs sm:col-span-2">
            <span className="text-muted-foreground">{t("exam.paperTitleLabel")}</span>
            <input
              type="text"
              value={title}
              onChange={(e) => onTitleChange(e.target.value)}
              placeholder={t("exam.paperTitlePlaceholder")}
              className="h-9 w-full rounded-xl border border-border bg-background px-3 text-sm text-foreground"
            />
          </label>

          <label className="space-y-1 text-xs">
            <span className="text-muted-foreground">{t("exam.durationLabel")}</span>
            <input
              type="number"
              min={5}
              max={600}
              value={durationMinutes}
              onChange={(e) => onDurationChange(e.target.value)}
              placeholder="120"
              className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
            />
          </label>

          {mode === "problem_set" ? (
            <label className="space-y-1 text-xs">
              <span className="text-muted-foreground">{t("workshop.paperYearLabel")}</span>
              <input
                type="number"
                min={1990}
                max={2100}
                value={year}
                onChange={(e) => onYearChange(e.target.value)}
                placeholder="2025"
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>
          ) : (
            <div className="space-y-1 text-xs">
              <span className="block text-muted-foreground">{t("bank.sourceLabelTitle")}</span>
              {courseId && onSourceLabelsUpdated ? (
                <SourceLabelCombobox
                  courseId={courseId}
                  labels={sourceLabels}
                  value={sourceLabel}
                  onChange={onSourceLabelChange}
                  onLabelsUpdated={onSourceLabelsUpdated}
                  placeholder={t("exam.importSourceLabelHint")}
                />
              ) : (
                <input
                  type="text"
                  value={sourceLabel}
                  onChange={(e) => onSourceLabelChange(e.target.value)}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                />
              )}
            </div>
          )}

          {mode === "problem_set" && (
            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="text-muted-foreground">{t("bank.sourceLabelTitle")}</span>
              <input
                type="text"
                value={sourceLabel}
                onChange={(e) => onSourceLabelChange(e.target.value)}
                placeholder={t("exam.importSourceLabelHint")}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>
          )}
        </div>

        {/* 课程模式模板辅助与智能补齐 */}
        {mode === "course" && (templates.length > 0 || onAutofillAllGaps) && (
          <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-border/50">
            {templates.length > 0 && onApplyTemplate && (
              <div className="flex items-center gap-1.5 flex-1 min-w-[200px]">
                <LayoutTemplate className="size-3.5 shrink-0 text-muted-foreground" />
                <select
                  aria-label={t("exam.workbench.applyTemplateLabel")}
                  value={selectedTemplateId}
                  onChange={(e) => {
                    if (e.target.value) {
                      onApplyTemplate(e.target.value);
                    }
                  }}
                  className="h-8 flex-1 rounded-lg border border-border bg-background px-2 text-xs text-foreground"
                >
                  <option value="">{t("exam.workbench.applyTemplatePlaceholder")}</option>
                  {templates.map((tpl) => (
                    <option key={tpl.id} value={tpl.id}>
                      {tpl.title} ({tpl.total_questions} / {tpl.total_points})
                    </option>
                  ))}
                </select>
              </div>
            )}
            {onAutofillAllGaps && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={autofilling || totals.totalGaps === 0}
                onClick={onAutofillAllGaps}
                className="h-8 gap-1 text-xs border-brand/40 text-brand hover:bg-brand/10"
              >
                <Sparkles className="size-3.5" />
                {autofilling
                  ? t("exam.workbench.autofilling")
                  : t("exam.workbench.autofillAllBtn")}
              </Button>
            )}
          </div>
        )}
      </div>

      {/* 大题列表 */}
      <div className="flex-1 overflow-y-auto max-h-[68vh] p-4 space-y-3">
        {sections.map((sec, secIdx) => {
          const isActive = sec.id === activeSectionId;
          const secSubtotal = Math.round(sec.problems.length * (Number(sec.points_per_question) || 0) * 100) / 100;
          const gap =
            sec.target_count != null ? Math.max(0, sec.target_count - sec.problems.length) : 0;

          return (
            <div
              key={sec.id}
              data-testid={`structure-section-${sec.id}`}
              onClick={() => onSelectActiveSection(sec.id)}
              className={`rounded-xl border p-3.5 space-y-3 transition-colors cursor-pointer ${
                isActive
                  ? "border-brand bg-brand/[0.03] ring-1 ring-brand/30"
                  : "border-border/70 bg-background hover:border-border"
              }`}
            >
              {/* 大题控制头 */}
              <div className="space-y-2">
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    value={sec.title}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => onUpdateSection(sec.id, { title: e.target.value })}
                    className="h-8 flex-1 rounded-lg border border-border bg-background px-2.5 text-xs font-semibold text-foreground"
                  />
                  {isActive && (
                    <span className="shrink-0 rounded-full bg-brand px-2 py-0.5 text-[10px] font-medium text-brand-foreground">
                      {t("exam.workbench.activeSectionTag")}
                    </span>
                  )}
                  <div className="flex items-center gap-0.5" onClick={(e) => e.stopPropagation()}>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={secIdx === 0}
                      onClick={() => onMoveSection(sec.id, -1)}
                      className="h-7 w-7 p-0"
                      title={t("exam.workbench.moveUp")}
                    >
                      <ArrowUp className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={secIdx === sections.length - 1}
                      onClick={() => onMoveSection(sec.id, 1)}
                      className="h-7 w-7 p-0"
                      title={t("exam.workbench.moveDown")}
                    >
                      <ArrowDown className="size-3.5" />
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={sections.length <= 1}
                      onClick={() => onDeleteSection(sec.id)}
                      className="h-7 w-7 p-0 text-destructive hover:text-destructive"
                      title={t("common.delete")}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </div>

                <div
                  className="grid grid-cols-3 gap-2 text-[11px]"
                  onClick={(e) => e.stopPropagation()}
                >
                  <label className="space-y-0.5">
                    <span className="text-muted-foreground">{t("bank.questionType")}</span>
                    <select
                      value={sec.question_type}
                      onChange={(e) => onUpdateSection(sec.id, { question_type: e.target.value })}
                      className="h-7 w-full rounded-md border border-border bg-background px-1.5 text-xs text-foreground"
                    >
                      {QUESTION_TYPE_OPTIONS.map((qt) => (
                        <option key={qt} value={qt}>
                          {getQuestionTypeLabel(qt, t)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="space-y-0.5">
                    <span className="text-muted-foreground">
                      {t("exam.workbench.pointsPerQuestionLabel")}
                    </span>
                    <input
                      type="number"
                      step="0.5"
                      min={0.5}
                      max={200}
                      value={sec.points_per_question}
                      onChange={(e) =>
                        onUpdateSection(sec.id, {
                          points_per_question: Math.max(0.5, Math.min(200, Number(e.target.value) || 1)),
                        })
                      }
                      className="h-7 w-full rounded-md border border-border bg-background px-2 text-xs text-foreground"
                    />
                  </label>
                  <label className="space-y-0.5">
                    <span className="text-muted-foreground">
                      {t("exam.workbench.targetCountLabel")}
                    </span>
                    <input
                      type="number"
                      min={1}
                      max={200}
                      value={sec.target_count ?? ""}
                      placeholder={String(Math.max(1, sec.problems.length))}
                      onChange={(e) => {
                        const raw = e.target.value.trim();
                        onUpdateSection(sec.id, {
                          target_count: raw ? Math.max(1, Math.min(200, Number(raw) || 1)) : null,
                        });
                      }}
                      className="h-7 w-full rounded-md border border-border bg-background px-2 text-xs text-foreground"
                    />
                  </label>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span>
                    {tf("exam.workbench.sectionStats", {
                      count: sec.problems.length,
                      points: secSubtotal,
                    })}
                    {gap > 0 && (
                      <span className="ml-2 text-amber-600 dark:text-amber-400">
                        ({tf("exam.workbench.gapBadge", { count: gap })})
                      </span>
                    )}
                  </span>
                  {mode === "course" && gap > 0 && onAutofillSectionGap && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={autofilling}
                      onClick={(e) => {
                        e.stopPropagation();
                        onAutofillSectionGap(sec.id);
                      }}
                      className="h-6 px-2 text-[11px] text-brand hover:bg-brand/10 gap-1"
                    >
                      <Sparkles className="size-3" />
                      {t("exam.workbench.autofillSectionBtn")}
                    </Button>
                  )}
                </div>
              </div>

              {/* 大题内题目 */}
              {sec.problems.length === 0 ? (
                <div className="rounded-lg border border-dashed border-border/70 px-3 py-4 text-center text-[11px] text-muted-foreground">
                  {t("exam.workbench.sectionEmptyHint")}
                </div>
              ) : (
                <div className="space-y-1.5" onClick={(e) => e.stopPropagation()}>
                  {sec.problems.map((prob, pIdx) => {
                    runningIndex += 1;
                    return (
                      <div
                        key={prob.problem_id}
                        data-testid={`structure-problem-${prob.problem_id}`}
                        className="flex items-start gap-2 rounded-lg border border-border/60 bg-card/80 px-2.5 py-2 text-xs"
                      >
                        <span className="mt-0.5 shrink-0 font-mono text-[11px] text-muted-foreground">
                          {runningIndex}.
                        </span>
                        <div className="min-w-0 flex-1 space-y-1">
                          <MarkdownRenderer
                            content={prob.question}
                            inline
                            className="line-clamp-2 text-xs text-foreground"
                          />
                          <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-muted-foreground">
                            <span>{getQuestionTypeLabel(prob.question_type, t)}</span>
                            <span>· {sec.points_per_question} pts</span>
                            {prob.source_label && <span>· {prob.source_label}</span>}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-0.5">
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={pIdx === 0}
                            onClick={() => onMoveProblemInSection(sec.id, prob.problem_id, -1)}
                            className="h-6 w-6 p-0"
                            title={t("exam.workbench.moveUp")}
                          >
                            <ArrowUp className="size-3" />
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={pIdx === sec.problems.length - 1}
                            onClick={() => onMoveProblemInSection(sec.id, prob.problem_id, 1)}
                            className="h-6 w-6 p-0"
                            title={t("exam.workbench.moveDown")}
                          >
                            <ArrowDown className="size-3" />
                          </Button>
                          {sections.length > 1 && (
                            <select
                              aria-label={t("exam.workbench.moveToSectionLabel")}
                              value={sec.id}
                              onChange={(e) => {
                                if (e.target.value !== sec.id) {
                                  onTransferProblem(sec.id, e.target.value, prob.problem_id);
                                }
                              }}
                              className="h-6 max-w-[92px] rounded border border-border bg-background px-1 text-[10px] text-foreground"
                            >
                              {sections.map((targetSec) => (
                                <option key={targetSec.id} value={targetSec.id}>
                                  {targetSec.title}
                                </option>
                              ))}
                            </select>
                          )}
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={() => onRemoveProblem(prob.problem_id)}
                            className="h-6 w-6 p-0 text-destructive hover:text-destructive"
                            title={t("exam.workbench.removeFromPaperBtn")}
                          >
                            <Trash2 className="size-3" />
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}

        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={onAddSection}
          className="w-full gap-1.5 border-dashed"
        >
          <Plus className="size-3.5" />
          {t("exam.workbench.addSectionBtn")}
        </Button>
      </div>
    </section>
  );
}
