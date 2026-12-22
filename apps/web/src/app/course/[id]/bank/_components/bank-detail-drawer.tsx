"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Eye, EyeOff, GitFork, Pause, Pencil, Play, Plus, Save, Trash2, X } from "lucide-react";
import {
  applyProblemSrsAction,
  archiveProblem,
  getProblemDetail,
  updateCourseProblemBinding,
  updateProblem,
  type ContentNode,
  type QuestionBankItem,
  type QuizProblemDetail,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT } from "@/lib/i18n-context";
import { normalizeQuestionType } from "@/lib/question-types";

interface FlatChapterOption {
  id: string;
  label: string;
}

function flattenChapters(nodes: ContentNode[], depth = 0): FlatChapterOption[] {
  const out: FlatChapterOption[] = [];
  for (const n of nodes) {
    out.push({ id: n.id, label: `${"— ".repeat(depth)}${n.title}` });
    if (n.children && n.children.length > 0) {
      out.push(...flattenChapters(n.children, depth + 1));
    }
  }
  return out;
}

const PRIORITY_OPTIONS: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

interface BankDetailDrawerProps {
  courseId: string;
  problemId: string | null;
  bankItem?: QuestionBankItem | null;
  chapters: ContentNode[];
  sourceLabels: SourceLabelItem[];
  readOnly?: boolean;
  onOpenMountedSets?: () => void;
  onSourceLabelsUpdated: (labels: SourceLabelItem[]) => void;
  onClose: () => void;
  onUpdated: () => void;
}

export function BankDetailDrawer({
  courseId,
  problemId,
  bankItem = null,
  chapters,
  sourceLabels,
  readOnly = false,
  onOpenMountedSets,
  onSourceLabelsUpdated,
  onClose,
  onUpdated,
}: BankDetailDrawerProps) {
  const t = useT();
  const [detail, setDetail] = useState<QuizProblemDetail | null>(null);
  const [loading, setLoading] = useState(false);
  // D23 铁律：答案与解析默认隐藏，点击才显示
  const [revealAnswer, setRevealAnswer] = useState(false);
  // 默认预览渲染态（确保公式正常显示），课程拥有者可一键切换编辑态
  const [isEditing, setIsEditing] = useState(false);
  const [saving, setSaving] = useState(false);

  // 编辑表单草稿
  const [question, setQuestion] = useState("");
  const [optionEntries, setOptionEntries] = useState<Array<{ key: string; value: string }>>([]);
  const [correctAnswer, setCorrectAnswer] = useState("");
  const [explanation, setExplanation] = useState("");
  const [difficultyLayer, setDifficultyLayer] = useState<number>(2);
  const [sourcePriority, setSourcePriority] = useState<SourcePriority>("exercise");
  const [sourceLabel, setSourceLabel] = useState<string>("");
  const [contentNodeId, setContentNodeId] = useState<string>("");
  const [initialContentNodeId, setInitialContentNodeId] = useState<string>("");
  const [localHidden, setLocalHidden] = useState<boolean>(false);
  const [kpInput, setKpInput] = useState("");

  const isExternal = Boolean(bankItem?.is_external);
  const canEditOriginal = !readOnly && (bankItem ? bankItem.can_edit !== false : true);
  const canEditCourseBinding = !readOnly;

  useEffect(() => {
    setLocalHidden(Boolean(bankItem?.is_hidden));
  }, [bankItem?.id, bankItem?.is_hidden]);

  useEffect(() => {
    if (!problemId) return;
    let cancelled = false;
    setLoading(true);
    setRevealAnswer(false);
    setIsEditing(false);
    getProblemDetail(problemId)
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        setQuestion(res.question ?? "");
        const entries = Object.entries(res.options ?? {})
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([key, value]) => ({ key, value: String(value ?? "") }));
        setOptionEntries(entries);
        setCorrectAnswer(res.correct_answer ?? "");
        setExplanation(res.explanation ?? "");
        setDifficultyLayer(res.difficulty_layer ?? 2);
        setSourcePriority(res.source_priority ?? "exercise");
        setSourceLabel(res.source_label ?? "");
        const resolvedChapter = bankItem?.content_node_id ?? res.content_node_id ?? "";
        setContentNodeId(resolvedChapter);
        setInitialContentNodeId(resolvedChapter);
        setKpInput((res.knowledge_points ?? []).join("、"));
      })
      .catch((err) => {
        if (!cancelled) {
          toast.error(err instanceof Error ? err.message : t("bank.loadFailed"));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [problemId, bankItem?.content_node_id, t]);

  if (!problemId) return null;

  const flatChapters = flattenChapters(chapters);
  const supportsOptions =
    optionEntries.length > 0 ||
    Boolean(detail && ["mc", "select_all"].includes(normalizeQuestionType(detail.question_type)));

  const handleAddOption = () => {
    const used = new Set(optionEntries.map((o) => o.key.toUpperCase()));
    let nextKey = "";
    for (let code = 65; code <= 90; code += 1) {
      const ch = String.fromCharCode(code);
      if (!used.has(ch)) {
        nextKey = ch;
        break;
      }
    }
    if (!nextKey) nextKey = String(optionEntries.length + 1);
    setOptionEntries((prev) => [...prev, { key: nextKey, value: "" }]);
  };

  const handleUpdateOption = (index: number, nextVal: string) => {
    setOptionEntries((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, value: nextVal } : item)),
    );
  };

  const handleRemoveOption = (index: number) => {
    setOptionEntries((prev) => prev.filter((_, idx) => idx !== index));
  };

  const handleSave = async () => {
    if (!detail) return;
    setSaving(true);
    try {
      const chapterChanged = contentNodeId !== initialContentNodeId;
      if (canEditOriginal) {
        const kps = kpInput
          .split(/[,，;；、]+/)
          .map((s) => s.trim())
          .filter(Boolean);
        const optionsPayload: Record<string, string> | undefined = supportsOptions
          ? Object.fromEntries(
              optionEntries
                .map((o) => [o.key.trim(), o.value.trim()] as const)
                .filter(([k]) => Boolean(k)),
            )
          : undefined;
        const updated = await updateProblem(detail.id, {
          question: question.trim(),
          ...(optionsPayload !== undefined ? { options: optionsPayload } : {}),
          ...(revealAnswer
            ? {
                correct_answer: correctAnswer,
                explanation: explanation,
              }
            : {}),
          difficulty_layer: difficultyLayer,
          source_priority: sourcePriority,
          source_label: sourceLabel.trim() || null,
          ...(!isExternal ? { content_node_id: contentNodeId || null } : {}),
          knowledge_points: kps,
        });
        setDetail(updated);
        setOptionEntries(
          Object.entries(updated.options ?? {})
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([key, value]) => ({ key, value: String(value ?? "") })),
        );
      }
      if (canEditCourseBinding && (chapterChanged || !canEditOriginal)) {
        await updateCourseProblemBinding(courseId, detail.id, {
          content_node_id: contentNodeId || null,
          clear_content_node: !contentNodeId,
        });
        setInitialContentNodeId(contentNodeId);
      }
      setIsEditing(false);
      toast.success(t("bank.detail.saved"));
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.detail.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleHideInCourse = async () => {
    if (!detail || !canEditCourseBinding) return;
    setSaving(true);
    try {
      const nextHidden = !localHidden;
      await updateCourseProblemBinding(courseId, detail.id, {
        is_hidden: nextHidden,
      });
      setLocalHidden(nextHidden);
      toast.success(
        nextHidden ? t("bank.detail.hiddenInCourseToast") : t("bank.detail.unhiddenInCourseToast"),
      );
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.detail.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleSuspend = async () => {
    if (!detail) return;
    setSaving(true);
    try {
      const nextAction = detail.review_suspended ? "resume" : "suspend";
      await applyProblemSrsAction(detail.id, nextAction, {
        context: "course",
        courseId,
      });
      setDetail({ ...detail, review_suspended: !detail.review_suspended });
      toast.success(
        detail.review_suspended ? t("quiz.srs.resumeSuccess") : t("today.runner.suspendSuccess"),
      );
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("today.runner.srsActionFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleArchive = async () => {
    if (!detail) return;
    setSaving(true);
    try {
      await archiveProblem(detail.id);
      toast.success(t("bank.detail.archived"));
      onClose();
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("bank.detail.archiveFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      data-testid="bank-detail-drawer"
      className="fixed inset-y-0 right-0 z-40 w-full max-w-[500px] border-l border-border bg-card shadow-2xl flex flex-col"
    >
      <div className="flex items-center justify-between border-b border-border px-5 py-3.5 shrink-0 gap-2">
        <h3 className="text-sm font-semibold text-foreground">{t("bank.detail.title")}</h3>
        <div className="flex items-center gap-1.5">
          {canEditOriginal && detail && !loading && (
            <button
              type="button"
              data-testid="bank-detail-toggle-edit"
              onClick={() => setIsEditing((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-background px-2.5 py-1 text-[11px] font-medium text-foreground hover:bg-muted"
            >
              {isEditing ? <Eye className="size-3.5" /> : <Pencil className="size-3.5" />}
              {isEditing ? t("bank.detail.previewMode") : t("bank.detail.editMode")}
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            aria-label={t("bank.detail.close")}
            className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
        {loading || !detail ? (
          <div className="py-12 text-center text-muted-foreground">{t("today.loading")}</div>
        ) : (
          <>
            {isExternal && !canEditOriginal && (
              <div
                data-testid="bank-detail-external-readonly-banner"
                className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 space-y-2 text-[11px] text-amber-800 dark:text-amber-200"
              >
                <p>
                  {t("bank.detail.externalReadOnlyBanner").replace(
                    "{title}",
                    bankItem?.problem_set_title || t("courseMount.untitledSet"),
                  )}
                </p>
                {onOpenMountedSets && (
                  <button
                    type="button"
                    onClick={onOpenMountedSets}
                    className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-background/80 px-2.5 py-1 text-[11px] font-medium text-foreground hover:bg-background"
                  >
                    <GitFork className="size-3" />
                    {t("bank.detail.manageMountedSetsBtn")}
                  </button>
                )}
              </div>
            )}
            <div className="space-y-1.5">
              <label className="font-medium text-foreground block">{t("bank.detail.question")}</label>
              {isEditing && canEditOriginal ? (
                <textarea
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  rows={4}
                  className="w-full rounded-xl border border-border bg-background p-2.5 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
                />
              ) : (
                <div className="rounded-xl border border-border/60 bg-muted/20 p-3 text-xs text-foreground">
                  <MarkdownRenderer content={question} compact />
                </div>
              )}
            </div>

            {supportsOptions && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-foreground block">{t("bank.detail.options")}</span>
                  {isEditing && canEditOriginal && (
                    <button
                      type="button"
                      data-testid="bank-detail-add-option"
                      onClick={handleAddOption}
                      className="inline-flex items-center gap-1 rounded-lg border border-border bg-background px-2 py-0.5 text-[11px] text-foreground hover:bg-muted"
                    >
                      <Plus className="size-3" />
                      {t("bank.detail.addOption")}
                    </button>
                  )}
                </div>
                {isEditing && canEditOriginal ? (
                  <div className="space-y-2 rounded-xl border border-border/70 bg-muted/20 p-3">
                    {optionEntries.map((opt, idx) => (
                      <div key={`${opt.key}-${idx}`} className="flex items-center gap-2">
                        <span className="w-6 shrink-0 text-center font-semibold text-foreground">
                          {opt.key}.
                        </span>
                        <input
                          type="text"
                          value={opt.value}
                          onChange={(e) => handleUpdateOption(idx, e.target.value)}
                          aria-label={`${t("bank.detail.options")} ${opt.key}`}
                          className="min-w-0 flex-1 rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
                        />
                        <button
                          type="button"
                          onClick={() => handleRemoveOption(idx)}
                          aria-label={t("bank.detail.removeOption")}
                          className="rounded-md p-1 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                ) : optionEntries.length > 0 ? (
                  <ul className="space-y-1.5 rounded-xl bg-muted/30 p-3">
                    {optionEntries.map((opt) => (
                      <li key={opt.key} className="flex items-baseline gap-1.5 text-xs text-foreground">
                        <span className="font-semibold shrink-0">{opt.key}.</span>
                        <MarkdownRenderer content={opt.value} inline className="min-w-0 flex-1" />
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            )}

            {/* D23: 答案与解析默认隐藏，点击按钮后才显示与编辑 */}
            <div className="rounded-xl border border-border/80 bg-muted/20 p-3.5 space-y-3">
              <div className="flex items-center justify-between">
                <span className="font-medium text-foreground">
                  {t("bank.detail.answerSection")}
                </span>
                <button
                  type="button"
                  data-testid="bank-toggle-reveal"
                  onClick={() => setRevealAnswer((v) => !v)}
                  className="inline-flex items-center gap-1 rounded-lg border border-border bg-background px-2.5 py-1 text-[11px] font-medium text-foreground hover:bg-muted"
                >
                  {revealAnswer ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                  {revealAnswer ? t("bank.detail.hideAnswer") : t("bank.detail.showAnswer")}
                </button>
              </div>

              {!revealAnswer ? (
                <p className="text-[11px] text-muted-foreground">
                  {t("bank.detail.hiddenHint")}
                </p>
              ) : isEditing && canEditOriginal ? (
                <div className="space-y-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted-foreground block">
                      {t("bank.detail.correctAnswer")}
                    </label>
                    <textarea
                      value={correctAnswer}
                      onChange={(e) => setCorrectAnswer(e.target.value)}
                      rows={2}
                      className="w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted-foreground block">
                      {t("bank.detail.explanation")}
                    </label>
                    <textarea
                      value={explanation}
                      onChange={(e) => setExplanation(e.target.value)}
                      rows={5}
                      className="w-full rounded-lg border border-border bg-background p-2.5 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
                    />
                  </div>
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="space-y-1">
                    <div className="text-[11px] font-medium text-muted-foreground">
                      {t("bank.detail.correctAnswer")}
                    </div>
                    <div className="rounded-lg border border-border/60 bg-background/80 px-3 py-2 text-xs text-foreground">
                      {correctAnswer.trim() ? (
                        <MarkdownRenderer content={correctAnswer} compact />
                      ) : (
                        <span className="text-muted-foreground">{t("bank.detail.noAnswer")}</span>
                      )}
                    </div>
                  </div>
                  <div className="space-y-1">
                    <div className="text-[11px] font-medium text-muted-foreground">
                      {t("bank.detail.explanation")}
                    </div>
                    <div className="rounded-lg border border-border/60 bg-background/80 px-3 py-2 text-xs text-foreground">
                      {explanation.trim() ? (
                        <MarkdownRenderer content={explanation} compact />
                      ) : (
                        <span className="text-muted-foreground">{t("bank.detail.noExplanation")}</span>
                      )}
                    </div>
                  </div>
                </div>
              )}
            </div>

            {/* 难度 + 五级来源优先级 */}
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="font-medium text-foreground block">{t("bank.filter.difficulty")}</label>
                <select
                  value={difficultyLayer}
                  disabled={!canEditOriginal}
                  onChange={(e) => setDifficultyLayer(Number(e.target.value))}
                  className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs disabled:opacity-60"
                >
                  <option value={1}>{t("bank.difficulty.1")}</option>
                  <option value={2}>{t("bank.difficulty.2")}</option>
                  <option value={3}>{t("bank.difficulty.3")}</option>
                </select>
              </div>
              <div className="space-y-1">
                <label className="font-medium text-foreground block">{t("bank.filter.priority")}</label>
                <select
                  value={sourcePriority}
                  disabled={!canEditOriginal}
                  onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                  className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs disabled:opacity-60"
                >
                  {PRIORITY_OPTIONS.map((p) => (
                    <option key={p} value={p}>
                      {t(`bank.priority.${p}`)}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* 具体出处标签（下拉选择 + 允许新建） */}
            <div className="space-y-1">
              <label className="font-medium text-foreground block">{t("bank.sourceLabelTitle")}</label>
              <SourceLabelCombobox
                courseId={courseId}
                labels={sourceLabels}
                value={sourceLabel}
                onChange={setSourceLabel}
                onLabelsUpdated={onSourceLabelsUpdated}
                allowCreate={canEditOriginal}
                disabled={!canEditOriginal}
              />
            </div>

            {/* 归属章节（课程内绑定，对外部挂载题同样生效） */}
            <div className="space-y-1">
              <label className="font-medium text-foreground block">{t("bank.filter.chapter")}</label>
              <select
                value={contentNodeId}
                disabled={!canEditCourseBinding}
                onChange={(e) => setContentNodeId(e.target.value)}
                data-testid="bank-detail-chapter-select"
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs disabled:opacity-60"
              >
                <option value="">{t("concepts.noChapter")}</option>
                {flatChapters.map((ch) => (
                  <option key={ch.id} value={ch.id}>
                    {ch.label}
                  </option>
                ))}
              </select>
            </div>

            {/* 关联知识点 */}
            <div className="space-y-1">
              <label className="font-medium text-foreground block">{t("bank.detail.concepts")}</label>
              <input
                type="text"
                value={kpInput}
                disabled={!canEditOriginal}
                onChange={(e) => setKpInput(e.target.value)}
                placeholder={t("bank.detail.conceptsPlaceholder")}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs disabled:opacity-60"
              />
            </div>

            {/* 状态操作 */}
            {canEditCourseBinding && (
              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/60">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleToggleSuspend()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs hover:bg-muted"
                  >
                    {detail.review_suspended ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
                    {detail.review_suspended ? t("quiz.srs.resumeAction") : t("today.runner.suspendAction")}
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleToggleHideInCourse()}
                    data-testid="bank-detail-toggle-hide"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-border px-3 py-1.5 text-xs hover:bg-muted"
                  >
                    {localHidden ? <Eye className="size-3.5" /> : <EyeOff className="size-3.5" />}
                    {localHidden ? t("bank.detail.unhideInCourse") : t("bank.detail.hideInCourse")}
                  </button>
                </div>
                {canEditOriginal && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleArchive()}
                    className="inline-flex items-center gap-1 text-xs text-destructive hover:underline"
                  >
                    <Trash2 className="size-3.5" />
                    {t("bank.detail.archive")}
                  </button>
                )}
              </div>
            )}
          </>
        )}
      </div>

      <div className="border-t border-border px-5 py-3 flex justify-end gap-2 shrink-0">
        <button
          type="button"
          onClick={onClose}
          className="h-9 rounded-full border border-border px-4 text-xs text-muted-foreground hover:bg-muted"
        >
          {t("bank.detail.close")}
        </button>
        {canEditCourseBinding && (
          <button
            type="button"
            disabled={
              saving ||
              loading ||
              !detail ||
              (!canEditOriginal && contentNodeId === initialContentNodeId)
            }
            onClick={() => void handleSave()}
            className="inline-flex items-center gap-1.5 h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
          >
            <Save className="size-3.5" />
            {canEditOriginal ? t("bank.detail.save") : t("bank.detail.saveChapterBinding")}
          </button>
        )}
      </div>
    </div>
  );
}
