"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Eye, EyeOff, Pause, Play, Save, Trash2, X } from "lucide-react";
import {
  applyProblemSrsAction,
  archiveProblem,
  getProblemDetail,
  updateProblem,
  type ContentNode,
  type QuizProblemDetail,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT } from "@/lib/i18n-context";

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
  chapters: ContentNode[];
  sourceLabels: SourceLabelItem[];
  readOnly?: boolean;
  onSourceLabelsUpdated: (labels: SourceLabelItem[]) => void;
  onClose: () => void;
  onUpdated: () => void;
}

export function BankDetailDrawer({
  courseId,
  problemId,
  chapters,
  sourceLabels,
  readOnly = false,
  onSourceLabelsUpdated,
  onClose,
  onUpdated,
}: BankDetailDrawerProps) {
  const t = useT();
  const [detail, setDetail] = useState<QuizProblemDetail | null>(null);
  const [loading, setLoading] = useState(false);
  // D23 铁律：答案与解析默认隐藏，点击才显示
  const [revealAnswer, setRevealAnswer] = useState(false);
  const [saving, setSaving] = useState(false);

  // 编辑表单草稿
  const [question, setQuestion] = useState("");
  const [correctAnswer, setCorrectAnswer] = useState("");
  const [explanation, setExplanation] = useState("");
  const [difficultyLayer, setDifficultyLayer] = useState<number>(2);
  const [sourcePriority, setSourcePriority] = useState<SourcePriority>("exercise");
  const [sourceLabel, setSourceLabel] = useState<string>("");
  const [contentNodeId, setContentNodeId] = useState<string>("");
  const [kpInput, setKpInput] = useState("");

  useEffect(() => {
    if (!problemId) return;
    let cancelled = false;
    setLoading(true);
    setRevealAnswer(false);
    getProblemDetail(problemId)
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        setQuestion(res.question ?? "");
        setCorrectAnswer(res.correct_answer ?? "");
        setExplanation(res.explanation ?? "");
        setDifficultyLayer(res.difficulty_layer ?? 2);
        setSourcePriority(res.source_priority ?? "exercise");
        setSourceLabel(res.source_label ?? "");
        setContentNodeId(res.content_node_id ?? "");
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
  }, [problemId, t]);

  if (!problemId) return null;

  const flatChapters = flattenChapters(chapters);

  const handleSave = async () => {
    if (!detail) return;
    setSaving(true);
    try {
      const kps = kpInput
        .split(/[,，;；、]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const updated = await updateProblem(detail.id, {
        question: question.trim(),
        ...(revealAnswer
          ? {
              correct_answer: correctAnswer,
              explanation: explanation,
            }
          : {}),
        difficulty_layer: difficultyLayer,
        source_priority: sourcePriority,
        source_label: sourceLabel.trim() || null,
        content_node_id: contentNodeId || null,
        knowledge_points: kps,
      });
      setDetail(updated);
      toast.success(t("bank.detail.saved"));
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
      await applyProblemSrsAction(detail.id, nextAction);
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
      <div className="flex items-center justify-between border-b border-border px-5 py-3.5 shrink-0">
        <h3 className="text-sm font-semibold text-foreground">{t("bank.detail.title")}</h3>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("bank.detail.close")}
          className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <X className="size-4" />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
        {loading || !detail ? (
          <div className="py-12 text-center text-muted-foreground">{t("today.loading")}</div>
        ) : (
          <>
            <div className="space-y-1.5">
              <label className="font-medium text-foreground block">{t("bank.detail.question")}</label>
              <textarea
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                rows={4}
                className="w-full rounded-xl border border-border bg-background p-2.5 text-xs focus:outline-none focus:ring-2 focus:ring-brand/40"
              />
            </div>

            {detail.options && Object.keys(detail.options).length > 0 && (
              <div className="space-y-1">
                <span className="font-medium text-foreground block">{t("bank.detail.options")}</span>
                <ul className="space-y-1 rounded-xl bg-muted/30 p-3">
                  {Object.entries(detail.options).map(([k, v]) => (
                    <li key={k} className="flex items-baseline gap-1.5 text-xs text-foreground">
                      <span className="font-semibold shrink-0">{k}.</span>
                      <MarkdownRenderer content={v} inline className="min-w-0 flex-1" />
                    </li>
                  ))}
                </ul>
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
              ) : (
                <div className="space-y-3">
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted-foreground block">
                      {t("bank.detail.correctAnswer")}
                    </label>
                    <input
                      type="text"
                      value={correctAnswer}
                      onChange={(e) => setCorrectAnswer(e.target.value)}
                      className="w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-muted-foreground block">
                      {t("bank.detail.explanation")}
                    </label>
                    <textarea
                      value={explanation}
                      onChange={(e) => setExplanation(e.target.value)}
                      rows={4}
                      className="w-full rounded-lg border border-border bg-background p-2.5 text-xs"
                    />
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
                  onChange={(e) => setDifficultyLayer(Number(e.target.value))}
                  className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs"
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
                  onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                  className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs"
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
                allowCreate
              />
            </div>

            {/* 归属章节 */}
            <div className="space-y-1">
              <label className="font-medium text-foreground block">{t("bank.filter.chapter")}</label>
              <select
                value={contentNodeId}
                onChange={(e) => setContentNodeId(e.target.value)}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs"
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
                onChange={(e) => setKpInput(e.target.value)}
                placeholder={t("bank.detail.conceptsPlaceholder")}
                className="w-full rounded-xl border border-border bg-background px-2.5 py-2 text-xs"
              />
            </div>

            {/* 状态操作 */}
            {!readOnly && (
              <div className="flex items-center justify-between pt-2 border-t border-border/60">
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
                  onClick={() => void handleArchive()}
                  className="inline-flex items-center gap-1 text-xs text-destructive hover:underline"
                >
                  <Trash2 className="size-3.5" />
                  {t("bank.detail.archive")}
                </button>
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
        {!readOnly && (
          <button
            type="button"
            disabled={saving || loading || !detail}
            onClick={() => void handleSave()}
            className="inline-flex items-center gap-1.5 h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground hover:opacity-90 disabled:opacity-40"
          >
            <Save className="size-3.5" />
            {t("bank.detail.save")}
          </button>
        )}
      </div>
    </div>
  );
}
