"use client";

import { useState } from "react";
import dynamic from "next/dynamic";
import {
  BookUp2,
  Download,
  FileText,
  Pencil,
  Play,
  Plus,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { downloadMarkdownFile } from "@/components/exam-workbench/types";

const PublishToSetDialog = dynamic(
  () =>
    import("@/components/exam-workbench/publish-to-set-dialog").then(
      (m) => m.PublishToSetDialog,
    ),
  { ssr: false },
);
const UnifiedImportDialog = dynamic(
  () =>
    import("@/components/import-center/unified-import-dialog").then(
      (m) => m.UnifiedImportDialog,
    ),
  { ssr: false },
);
import { useT, useTF } from "@/lib/i18n-context";
import { getGuestActiveExam, saveGuestActiveExam } from "@/lib/guest-local-store";
import {
  deleteExamPaper,
  exportExamPaperMarkdown,
  fillExamPaperGaps,
  getExamPaper,
  listSourceLabels,
  startExamFromPaper,
  type ExamPaperDetail,
  type ExamPaperSummary,
  type ExamRoundActive,
  type SourceLabelItem,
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
  onOpenComposer: (paper?: ExamPaperDetail | null) => void;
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
  onOpenComposer,
}: PaperLibraryProps) {
  const t = useT();
  const tf = useTF();

  const [importOpen, setImportOpen] = useState(false);
  const [publishPaper, setPublishPaper] = useState<ExamPaperSummary | null>(null);
  const [busyPaperId, setBusyPaperId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const handleEditPaper = async (paperId: string) => {
    setBusyPaperId(paperId);
    setError(null);
    try {
      const detail = await getExamPaper(paperId);
      onOpenComposer(detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.loadFailed"));
    } finally {
      setBusyPaperId(null);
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
      downloadMarkdownFile(res.filename, res.markdown);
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
              data-testid="course-import-paper-btn"
              onClick={() => setImportOpen(true)}
              className="gap-1.5"
            >
              <Upload className="size-3.5" />
              {t("exam.importPaperBtn")}
            </Button>
            <Button
              size="sm"
              data-testid="course-open-workbench-btn"
              onClick={() => onOpenComposer(null)}
              className="gap-1.5"
            >
              <Plus className="size-3.5" />
              {t("exam.workbench.openWorkbenchBtn")}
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
                        ? tf("exam.minutesShort", { count: paper.duration_minutes })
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
                  {!readOnly && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void handleEditPaper(paper.id)}
                      disabled={busy}
                      className="gap-1"
                    >
                      <Pencil className="size-3.5" />
                      {t("exam.workbench.editStructureBtn")}
                    </Button>
                  )}
                  {!readOnly && paper.total_questions > 0 && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => setPublishPaper(paper)}
                      disabled={busy}
                      className="gap-1"
                    >
                      <BookUp2 className="size-3.5" />
                      {t("exam.workbench.publishToSetBtn")}
                    </Button>
                  )}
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
                      aria-label={t("common.delete")}
                      title={t("common.delete")}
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

      {/* 统一异步导入中心（R7：预设单卷导入，支持单卷/多卷/纯文本粘贴与课程/题目集双目标） */}
      {importOpen && (
        <UnifiedImportDialog
          open={importOpen}
          courseId={courseId}
          defaultTargetMode="course_default"
          defaultImportMode="single_paper"
          onOpenChange={setImportOpen}
          onApplied={async () => {
            try {
              const labelRes = await listSourceLabels(courseId);
              onSourceLabelsUpdated(labelRes.labels ?? []);
            } catch {
              // ignore
            }
            onPapersChanged();
          }}
        />
      )}

      {/* 已保存试卷一键发布到真题集弹窗 */}
      {publishPaper && (
        <PublishToSetDialog
          open={Boolean(publishPaper)}
          onOpenChange={(open) => {
            if (!open) setPublishPaper(null);
          }}
          courseId={courseId}
          savedPaperId={publishPaper.id}
          defaultPaperTitle={publishPaper.title}
          defaultDurationMinutes={publishPaper.duration_minutes}
          defaultSourceLabel={publishPaper.source_label}
          onPublished={() => {
            setPublishPaper(null);
            onPapersChanged();
          }}
        />
      )}
    </div>
  );
}
