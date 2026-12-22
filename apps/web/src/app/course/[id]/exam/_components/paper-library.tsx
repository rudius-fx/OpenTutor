"use client";

import { useState } from "react";
import {
  Download,
  FileText,
  Play,
  Plus,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { useT, useTF } from "@/lib/i18n-context";
import { getGuestActiveExam, saveGuestActiveExam } from "@/lib/guest-local-store";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  createManualExamPaper,
  deleteExamPaper,
  exportExamPaperMarkdown,
  fillExamPaperGaps,
  importExamPaperFile,
  importExamPaperText,
  listQuestionBank,
  startExamFromPaper,
  type ExamPaperSummary,
  type ExamRoundActive,
  type QuestionBankItem,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";

interface PaperLibraryProps {
  courseId: string;
  papers: ExamPaperSummary[];
  sourceLabels: SourceLabelItem[];
  isGuest?: boolean;
  readOnly?: boolean;
  onSourceLabelsUpdated: (labels: SourceLabelItem[]) => void;
  onPapersChanged: () => void;
  onExamStarted: (round: ExamRoundActive) => void;
}

function downloadMarkdown(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function PaperLibrary({
  courseId,
  papers,
  sourceLabels,
  isGuest = false,
  readOnly = false,
  onSourceLabelsUpdated,
  onPapersChanged,
  onExamStarted,
}: PaperLibraryProps) {
  const t = useT();
  const tf = useTF();

  // 整卷导入状态
  const [importOpen, setImportOpen] = useState(false);
  const [impTitle, setImpTitle] = useState("");
  const [impPriority, setImpPriority] = useState<SourcePriority>("past_exam");
  const [impSourceLabel, setImpSourceLabel] = useState("");
  const [impDuration, setImpDuration] = useState<number>(120);
  const [impText, setImpText] = useState("");
  const [impFile, setImpFile] = useState<File | null>(null);
  const [importing, setImporting] = useState(false);

  // 手动拼卷状态
  const [manualOpen, setManualOpen] = useState(false);
  const [manualTitle, setManualTitle] = useState("");
  const [manualDuration, setManualDuration] = useState<number>(90);
  const [manualPoints, setManualPoints] = useState<number>(2);
  const [bankPool, setBankPool] = useState<QuestionBankItem[]>([]);
  const [pickedIds, setPickedIds] = useState<string[]>([]);
  const [creatingManual, setCreatingManual] = useState(false);

  const [busyPaperId, setBusyPaperId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const openManualBuilder = async () => {
    setManualOpen(true);
    setImportOpen(false);
    setError(null);
    try {
      const res = await listQuestionBank(courseId, { limit: 100, offset: 0 });
      setBankPool(res.items);
    } catch {
      setBankPool([]);
    }
  };

  const handleImportPaper = async () => {
    if (!impTitle.trim() || (!impFile && !impText.trim())) return;
    setImporting(true);
    setError(null);
    setNotice(null);
    try {
      if (impFile) {
        await importExamPaperFile(courseId, {
          file: impFile,
          title: impTitle.trim(),
          duration_minutes: impDuration,
          source_priority: impPriority,
          source_label: impSourceLabel.trim() || impTitle.trim(),
        });
      } else {
        await importExamPaperText(courseId, {
          title: impTitle.trim(),
          raw_text: impText,
          duration_minutes: impDuration,
          source_priority: impPriority,
          source_label: impSourceLabel.trim() || impTitle.trim(),
        });
      }
      setImportOpen(false);
      setImpTitle("");
      setImpText("");
      setImpFile(null);
      setNotice(t("exam.paperImportSuccess"));
      onPapersChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.paperImportFailed"));
    } finally {
      setImporting(false);
    }
  };

  const handleCreateManualPaper = async () => {
    if (!manualTitle.trim() || pickedIds.length === 0) return;
    setCreatingManual(true);
    setError(null);
    try {
      await createManualExamPaper(courseId, {
        title: manualTitle.trim(),
        duration_minutes: manualDuration,
        sections: [
          {
            title: t("exam.manualDefaultSectionTitle"),
            question_type: "mc",
            points_per_question: manualPoints,
            problem_ids: pickedIds,
          },
        ],
      });
      setManualOpen(false);
      setManualTitle("");
      setPickedIds([]);
      setNotice(t("exam.manualPaperCreated"));
      onPapersChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.manualPaperFailed"));
    } finally {
      setCreatingManual(false);
    }
  };

  const handleStartPaper = async (paperId: string) => {
    setBusyPaperId(paperId);
    setError(null);
    try {
      if (isGuest) {
        const existing = getGuestActiveExam(courseId);
        if (existing) {
          setError(t("exam.guestActiveExamExists"));
          return;
        }
      }
      const round = await startExamFromPaper(paperId, { replace_active_exam: false });
      if (isGuest) {
        saveGuestActiveExam(courseId, round);
      }
      onExamStarted(round);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.startFailed"));
    } finally {
      setBusyPaperId(null);
    }
  };

  const handleFillGaps = async (paperId: string) => {
    setBusyPaperId(paperId);
    setError(null);
    try {
      await fillExamPaperGaps(paperId);
      setNotice(t("exam.fillGapsSuccess"));
      onPapersChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.fillGapsFailed"));
    } finally {
      setBusyPaperId(null);
    }
  };

  const handleExport = async (paperId: string, includeAnswers: boolean) => {
    setBusyPaperId(paperId);
    setError(null);
    try {
      if (isGuest && includeAnswers) {
        const active = getGuestActiveExam(courseId);
        if (active && (!active.paper_id || active.paper_id === paperId)) {
          setError(t("exam.guestExportBlockedInExam"));
          return;
        }
      }
      const res = await exportExamPaperMarkdown(paperId, includeAnswers);
      downloadMarkdown(res.filename, res.markdown);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.exportFailed"));
    } finally {
      setBusyPaperId(null);
    }
  };

  const handleDelete = async (paperId: string) => {
    setBusyPaperId(paperId);
    try {
      await deleteExamPaper(paperId);
      onPapersChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.deletePaperFailed"));
    } finally {
      setBusyPaperId(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold">{t("exam.papersTitle")}</h2>
          <p className="text-xs text-muted-foreground">{t("exam.papersSubtitle")}</p>
        </div>
        {!readOnly && (
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                setImportOpen((v) => !v);
                setManualOpen(false);
              }}
              className="gap-1.5"
            >
              <Upload className="size-3.5" />
              {t("exam.importPaperBtn")}
            </Button>
            <Button size="sm" variant="outline" onClick={() => void openManualBuilder()} className="gap-1.5">
              <Plus className="size-3.5" />
              {t("exam.manualPaperBtn")}
            </Button>
          </div>
        )}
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

      {/* 整卷导入面板 */}
      {importOpen && (
        <div className="rounded-2xl border border-brand/40 bg-card p-5 space-y-3 text-xs">
          <h3 className="text-sm font-semibold">{t("exam.importPaperTitle")}</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.paperTitleLabel")}</span>
              <input
                type="text"
                value={impTitle}
                onChange={(e) => setImpTitle(e.target.value)}
                placeholder={t("exam.paperTitlePlaceholder")}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              />
            </label>
            <div className="space-y-1">
              <span className="text-muted-foreground block">{t("bank.sourceLabelTitle")}</span>
              <SourceLabelCombobox
                courseId={courseId}
                labels={sourceLabels}
                value={impSourceLabel}
                onChange={setImpSourceLabel}
                onLabelsUpdated={onSourceLabelsUpdated}
                placeholder={t("exam.importSourceLabelHint")}
              />
            </div>
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.sourcePriorityFilter")}</span>
              <select
                value={impPriority}
                onChange={(e) => setImpPriority(e.target.value as SourcePriority)}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              >
                <option value="past_exam">{t("bank.priority.past_exam")}</option>
                <option value="predicted">{t("bank.priority.predicted")}</option>
                <option value="mock">{t("bank.priority.mock")}</option>
                <option value="exercise">{t("bank.priority.exercise")}</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.durationLabel")}</span>
              <input
                type="number"
                min={5}
                max={360}
                value={impDuration}
                onChange={(e) => setImpDuration(Math.max(5, Math.min(360, Number(e.target.value) || 120)))}
                className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
              />
            </label>
          </div>

          <div className="space-y-1">
            <span className="text-muted-foreground block">{t("exam.importFileOrTextLabel")}</span>
            <input
              type="file"
              accept=".pdf,.docx,.md,.markdown,.txt,.json,.csv"
              onChange={(e) => setImpFile(e.target.files?.[0] ?? null)}
              className="block w-full text-xs text-muted-foreground"
            />
            {!impFile && (
              <textarea
                rows={5}
                value={impText}
                onChange={(e) => setImpText(e.target.value)}
                placeholder={t("exam.importTextPlaceholder")}
                className="w-full rounded-xl border border-border bg-background p-3 text-xs"
              />
            )}
          </div>

          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setImportOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button size="sm" onClick={() => void handleImportPaper()} disabled={importing}>
              {importing ? t("exam.importing") : t("exam.confirmImportPaperBtn")}
            </Button>
          </div>
        </div>
      )}

      {/* 手动从题库拼卷面板 */}
      {manualOpen && (
        <div className="rounded-2xl border border-brand/40 bg-card p-5 space-y-3 text-xs">
          <h3 className="text-sm font-semibold">{t("exam.manualPaperTitle")}</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <input
              type="text"
              value={manualTitle}
              onChange={(e) => setManualTitle(e.target.value)}
              placeholder={t("exam.paperTitlePlaceholder")}
              className="h-9 rounded-lg border border-border bg-background px-3 text-sm"
            />
            <input
              type="number"
              min={5}
              max={360}
              value={manualDuration}
              onChange={(e) => setManualDuration(Number(e.target.value) || 90)}
              className="h-9 rounded-lg border border-border bg-background px-3 text-sm"
            />
            <input
              type="number"
              step="0.5"
              min={0.5}
              max={100}
              value={manualPoints}
              onChange={(e) => setManualPoints(Number(e.target.value) || 2)}
              className="h-9 rounded-lg border border-border bg-background px-3 text-sm"
            />
          </div>
          <div className="max-h-56 overflow-y-auto divide-y divide-border/50 rounded-xl border border-border">
            {bankPool.map((p) => {
              const checked = pickedIds.includes(p.id);
              return (
                <label
                  key={p.id}
                  className="flex items-start gap-2.5 p-2.5 cursor-pointer hover:bg-muted/40"
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() =>
                      setPickedIds((prev) =>
                        checked ? prev.filter((id) => id !== p.id) : [...prev, p.id],
                      )
                    }
                    className="mt-0.5"
                  />
                  <MarkdownRenderer
                    content={p.question}
                    inline
                    className="min-w-0 flex-1 line-clamp-2"
                  />
                  <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[10px]">
                    {getQuestionTypeLabel(p.question_type, t)}
                  </span>
                </label>
              );
            })}
          </div>
          <div className="flex items-center justify-between">
            <span className="text-muted-foreground">
              {tf("exam.manualSelectedCount", { count: pickedIds.length })}
            </span>
            <div className="flex gap-2">
              <Button variant="ghost" size="sm" onClick={() => setManualOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button
                size="sm"
                onClick={() => void handleCreateManualPaper()}
                disabled={creatingManual || pickedIds.length === 0 || !manualTitle.trim()}
              >
                {creatingManual ? t("exam.saving") : t("exam.confirmManualPaperBtn")}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* 试卷列表 */}
      {papers.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-border p-8 text-center text-xs text-muted-foreground">
          {t("exam.papersEmpty")}
        </div>
      ) : (
        <div className="space-y-3">
          {papers.map((paper) => {
            const busy = busyPaperId === paper.id;
            return (
              <div
                key={paper.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border/60 bg-card/60 p-4"
              >
                <div className="space-y-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <FileText className="size-4 text-brand shrink-0" />
                    <span className="text-sm font-semibold truncate">{paper.title}</span>
                    <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                      {t(`exam.origin.${paper.origin}`)}
                    </span>
                    {paper.source_label && (
                      <span className="rounded-full bg-brand/10 px-2 py-0.5 text-[11px] text-brand">
                        {paper.source_label}
                      </span>
                    )}
                    {paper.gap_total > 0 && (
                      <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] text-amber-600 dark:text-amber-400">
                        {tf("exam.paperGapBadge", { count: paper.gap_total })}
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {tf("exam.paperMeta", {
                      sections: paper.section_count,
                      questions: paper.total_questions,
                      points: paper.total_points,
                      duration: paper.duration_minutes
                        ? `${paper.duration_minutes} min`
                        : t("exam.durationUnlimited"),
                    })}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    size="sm"
                    onClick={() => void handleStartPaper(paper.id)}
                    disabled={busy || paper.total_questions === 0}
                    className="gap-1"
                  >
                    <Play className="size-3.5" />
                    {t("exam.startExamBtn")}
                  </Button>
                  {!readOnly && paper.gap_total > 0 && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void handleFillGaps(paper.id)}
                      disabled={busy}
                      className="gap-1"
                    >
                      <Sparkles className="size-3.5" />
                      {t("exam.fillGapsBtn")}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => void handleExport(paper.id, false)}
                    disabled={busy}
                    className="gap-1"
                  >
                    <Download className="size-3.5" />
                    {t("exam.exportPaperBtn")}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => void handleExport(paper.id, true)}
                    disabled={busy}
                    className="text-xs"
                  >
                    {t("exam.exportWithAnswersBtn")}
                  </Button>
                  {!readOnly && (
                    <Button
                      size="icon-xs"
                      variant="ghost"
                      onClick={() => void handleDelete(paper.id)}
                      disabled={busy}
                      className="text-destructive"
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
