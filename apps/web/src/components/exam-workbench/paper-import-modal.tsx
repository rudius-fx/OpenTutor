"use client";

import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp, Upload } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  createProblemSet,
  importExamPaperFile,
  importExamPaperText,
  importProblemSetPaperFile,
  importProblemSetPaperText,
  listProblemSets,
  type ProblemSetSummary,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";

const CUSTOM_POINT_TYPES = [
  "mc",
  "select_all",
  "tf",
  "fill_blank",
  "short_answer",
  "coding",
] as const;

export interface PaperImportModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mode: "course" | "problem_set";
  courseId?: string;
  problemSetId?: string;
  sourceLabels?: SourceLabelItem[];
  onSourceLabelsUpdated?: (labels: SourceLabelItem[]) => void;
  onImported: () => void;
}

export function PaperImportModal({
  open,
  onOpenChange,
  mode,
  courseId,
  problemSetId,
  sourceLabels = [],
  onSourceLabelsUpdated,
  onImported,
}: PaperImportModalProps) {
  const t = useT();
  const tf = useTF();

  // 课程模式下可切换目标：「存入课程试卷库」vs「直接追加到真题集」
  const [courseTarget, setCourseTarget] = useState<"course_library" | "past_paper_set">(
    "course_library",
  );
  const [myPastPaperSets, setMyPastPaperSets] = useState<ProblemSetSummary[]>([]);
  const [setChoice, setSetChoice] = useState<"existing" | "new">("existing");
  const [targetSetId, setTargetSetId] = useState("");
  const [newSetTitle, setNewSetTitle] = useState("");
  // 容错缓存：两步建集->导入时若第2步失败，记住新建好的真题集ID避免重试重复建空集
  const [cachedCreatedSetId, setCachedCreatedSetId] = useState<string | null>(null);

  const [title, setTitle] = useState("");
  const [sourcePriority, setSourcePriority] = useState<SourcePriority>("past_exam");
  const [sourceLabel, setSourceLabel] = useState("");
  const [durationMinutes, setDurationMinutes] = useState("120");
  const [year, setYear] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [rawText, setRawText] = useState("");

  const [showAdvanced, setShowAdvanced] = useState(false);
  const [useLlmParser, setUseLlmParser] = useState(true);
  const [autoCompleteSolutions, setAutoCompleteSolutions] = useState(true);
  const [pointsByType, setPointsByType] = useState<Record<string, string>>({});

  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    if (mode === "course") {
      void listProblemSets({ scope: "mine", mode: "past_papers", limit: 100 })
        .then((res) => {
          const editable = res.items.filter((s) => s.can_edit);
          setMyPastPaperSets(editable);
          if (editable.length > 0) {
            setTargetSetId((prev) => prev || editable[0].id);
            setSetChoice("existing");
          } else {
            setSetChoice("new");
          }
        })
        .catch(() => {
          setMyPastPaperSets([]);
        });
    }
  }, [mode, open]);

  const isSetTarget = mode === "problem_set" || courseTarget === "past_paper_set";

  const parseCustomPoints = (): Record<string, number> | null => {
    const out: Record<string, number> = {};
    for (const [k, raw] of Object.entries(pointsByType)) {
      const trimmed = raw.trim();
      if (!trimmed) continue;
      const num = Number(trimmed);
      if (!Number.isFinite(num) || num <= 0 || num > 200) {
        throw new Error(t("exam.workbench.invalidPointsHint"));
      }
      out[k] = num;
    }
    return Object.keys(out).length > 0 ? out : null;
  };

  const resetForm = () => {
    setTitle("");
    setSourceLabel("");
    setYear("");
    setFile(null);
    setRawText("");
    setNewSetTitle("");
    setCachedCreatedSetId(null);
    setPointsByType({});
    setError(null);
  };

  const handleSubmit = async () => {
    if (!title.trim() || (!file && !rawText.trim())) return;

    setImporting(true);
    setError(null);
    try {
      const parsedDuration = durationMinutes.trim() ? Number(durationMinutes) : 120;
      const parsedYear = year.trim() ? Number(year) : null;
      const customPts = parseCustomPoints();
      const effectiveLabel = sourceLabel.trim() || title.trim();

      if (mode === "course" && courseTarget === "course_library" && courseId) {
        if (file) {
          await importExamPaperFile(courseId, {
            file,
            title: title.trim(),
            duration_minutes: parsedDuration,
            source_priority: sourcePriority,
            source_label: effectiveLabel,
            section_points_by_type: customPts,
            use_llm_parser: useLlmParser,
            auto_complete_solutions: autoCompleteSolutions,
          });
        } else {
          await importExamPaperText(courseId, {
            title: title.trim(),
            raw_text: rawText,
            duration_minutes: parsedDuration,
            source_priority: sourcePriority,
            source_label: effectiveLabel,
            section_points_by_type: customPts,
            use_llm_parser: useLlmParser,
            auto_complete_solutions: autoCompleteSolutions,
          });
        }
        toast.success(t("exam.paperImportSuccess"));
      } else {
        // 目标为真题集
        let resolvedSetId = mode === "problem_set" ? problemSetId ?? "" : targetSetId;
        if (mode === "course" && setChoice === "new") {
          if (cachedCreatedSetId) {
            resolvedSetId = cachedCreatedSetId;
          } else {
            if (!newSetTitle.trim()) {
              setError(t("exam.workbench.newSetTitleRequired"));
              setImporting(false);
              return;
            }
            const created = await createProblemSet({
              title: newSetTitle.trim(),
              organization_mode: "past_papers",
              visibility: "private",
            });
            resolvedSetId = created.id;
            setCachedCreatedSetId(created.id);
            setMyPastPaperSets((prev) => [created, ...prev]);
            setTargetSetId(created.id);
            setSetChoice("existing");
          }
        }
        if (!resolvedSetId) {
          setError(t("exam.workbench.selectPastPaperSet"));
          setImporting(false);
          return;
        }

        const res = file
          ? await importProblemSetPaperFile(resolvedSetId, {
              file,
              title: title.trim(),
              duration_minutes: parsedDuration,
              year: parsedYear && !Number.isNaN(parsedYear) ? parsedYear : null,
              source_priority: sourcePriority,
              source_label: effectiveLabel,
              section_points_by_type: customPts,
              use_llm_parser: useLlmParser,
              auto_complete_solutions: autoCompleteSolutions,
            })
          : await importProblemSetPaperText(resolvedSetId, {
              title: title.trim(),
              raw_text: rawText,
              duration_minutes: parsedDuration,
              year: parsedYear && !Number.isNaN(parsedYear) ? parsedYear : null,
              source_priority: sourcePriority,
              source_label: effectiveLabel,
              section_points_by_type: customPts,
              use_llm_parser: useLlmParser,
              auto_complete_solutions: autoCompleteSolutions,
            });
        toast.success(
          tf("exam.workbench.setPaperImportSuccessToast", {
            count: res.total_questions,
            points: res.total_points,
          }),
        );
      }

      resetForm();
      onOpenChange(false);
      onImported();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.paperImportFailed"));
    } finally {
      setImporting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl max-h-[88vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Upload className="size-4 text-brand" />
            {t("exam.importPaperTitle")}
          </DialogTitle>
          <DialogDescription>
            {mode === "problem_set"
              ? t("exam.workbench.setImportModalDesc")
              : t("exam.workbench.courseImportModalDesc")}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4 text-xs">
          {error && (
            <div className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-destructive">
              {error}
            </div>
          )}

          {/* 课程模式下支持切换导入目标 */}
          {mode === "course" && (
            <div className="space-y-2.5 rounded-xl border border-border/60 bg-muted/20 p-3">
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setCourseTarget("course_library")}
                  className={`flex-1 rounded-lg border px-3 py-2 font-medium transition-colors ${
                    courseTarget === "course_library"
                      ? "border-brand bg-brand/10 text-brand"
                      : "border-border text-muted-foreground"
                  }`}
                >
                  {t("exam.workbench.importTargetCourse")}
                </button>
                <button
                  type="button"
                  onClick={() => setCourseTarget("past_paper_set")}
                  className={`flex-1 rounded-lg border px-3 py-2 font-medium transition-colors ${
                    courseTarget === "past_paper_set"
                      ? "border-brand bg-brand/10 text-brand"
                      : "border-border text-muted-foreground"
                  }`}
                >
                  {t("exam.workbench.importTargetPastSet")}
                </button>
              </div>

              {courseTarget === "past_paper_set" && (
                <div className="space-y-2">
                  <div className="flex items-center gap-3">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="import-set-choice"
                        checked={setChoice === "existing"}
                        disabled={myPastPaperSets.length === 0}
                        onChange={() => setSetChoice("existing")}
                      />
                      {t("exam.workbench.publishTargetExisting")}
                    </label>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="import-set-choice"
                        checked={setChoice === "new"}
                        onChange={() => setSetChoice("new")}
                      />
                      {t("exam.workbench.publishTargetNew")}
                    </label>
                  </div>
                  {setChoice === "existing" ? (
                    <select
                      value={targetSetId}
                      onChange={(e) => setTargetSetId(e.target.value)}
                      className="h-9 w-full rounded-lg border border-border bg-background px-3 text-xs text-foreground"
                    >
                      {myPastPaperSets.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.title} ({s.paper_count})
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      value={newSetTitle}
                      onChange={(e) => setNewSetTitle(e.target.value)}
                      placeholder={t("exam.workbench.newSetTitlePlaceholder")}
                      className="h-9 w-full rounded-lg border border-border bg-background px-3 text-xs text-foreground"
                    />
                  )}
                </div>
              )}
            </div>
          )}

          {/* 基本信息 */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1 sm:col-span-2">
              <span className="text-muted-foreground">{t("exam.paperTitleLabel")}</span>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={t("exam.paperTitlePlaceholder")}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-sm text-foreground"
              />
            </label>

            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.durationLabel")}</span>
              <input
                type="number"
                min={5}
                max={600}
                value={durationMinutes}
                onChange={(e) => setDurationMinutes(e.target.value)}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>

            {isSetTarget ? (
              <label className="space-y-1">
                <span className="text-muted-foreground">{t("workshop.paperYearLabel")}</span>
                <input
                  type="number"
                  min={1990}
                  max={2100}
                  value={year}
                  onChange={(e) => setYear(e.target.value)}
                  placeholder="2025"
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                />
              </label>
            ) : (
              <label className="space-y-1">
                <span className="text-muted-foreground">{t("exam.sourcePriorityFilter")}</span>
                <select
                  value={sourcePriority}
                  onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                >
                  <option value="past_exam">{t("bank.priority.past_exam")}</option>
                  <option value="predicted">{t("bank.priority.predicted")}</option>
                  <option value="mock">{t("bank.priority.mock")}</option>
                  <option value="exercise">{t("bank.priority.exercise")}</option>
                </select>
              </label>
            )}

            {isSetTarget && (
              <label className="space-y-1">
                <span className="text-muted-foreground">{t("exam.sourcePriorityFilter")}</span>
                <select
                  value={sourcePriority}
                  onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                >
                  <option value="past_exam">{t("bank.priority.past_exam")}</option>
                  <option value="predicted">{t("bank.priority.predicted")}</option>
                  <option value="mock">{t("bank.priority.mock")}</option>
                  <option value="exercise">{t("bank.priority.exercise")}</option>
                </select>
              </label>
            )}

            <div className="space-y-1">
              <span className="block text-muted-foreground">{t("bank.sourceLabelTitle")}</span>
              {mode === "course" && courseId && onSourceLabelsUpdated ? (
                <SourceLabelCombobox
                  courseId={courseId}
                  labels={sourceLabels}
                  value={sourceLabel}
                  onChange={setSourceLabel}
                  onLabelsUpdated={onSourceLabelsUpdated}
                  placeholder={t("exam.importSourceLabelHint")}
                />
              ) : (
                <input
                  type="text"
                  value={sourceLabel}
                  onChange={(e) => setSourceLabel(e.target.value)}
                  placeholder={t("exam.importSourceLabelHint")}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                />
              )}
            </div>
          </div>

          {/* 文件上传或粘贴文本 */}
          <div className="space-y-2">
            <span className="block text-muted-foreground">{t("exam.importFileOrTextLabel")}</span>
            <input
              type="file"
              accept=".pdf,.docx,.md,.markdown,.txt,.json,.csv"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              className="block w-full text-xs text-muted-foreground"
            />
            {file ? (
              <div className="flex items-center justify-between rounded-lg border border-brand/30 bg-brand/5 px-3 py-2 text-xs">
                <span className="truncate font-medium text-foreground">{file.name}</span>
                <button
                  type="button"
                  onClick={() => setFile(null)}
                  className="text-muted-foreground hover:text-destructive"
                >
                  {t("common.cancel")}
                </button>
              </div>
            ) : (
              <textarea
                rows={6}
                value={rawText}
                onChange={(e) => setRawText(e.target.value)}
                placeholder={t("exam.importTextPlaceholder")}
                className="w-full rounded-xl border border-border bg-background p-3 text-xs text-foreground"
              />
            )}
          </div>

          {/* 高级选项折叠区 */}
          <div className="rounded-xl border border-border/60 bg-muted/20 p-3 space-y-3">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="flex w-full items-center justify-between text-xs font-medium text-foreground"
            >
              <span>{t("exam.workbench.importAdvancedOptions")}</span>
              {showAdvanced ? <ChevronUp className="size-4" /> : <ChevronDown className="size-4" />}
            </button>

            {showAdvanced && (
              <div className="space-y-3 pt-1">
                <div className="flex flex-wrap gap-4">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={useLlmParser}
                      onChange={(e) => setUseLlmParser(e.target.checked)}
                    />
                    {t("exam.workbench.useLlmParserOption")}
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={autoCompleteSolutions}
                      onChange={(e) => setAutoCompleteSolutions(e.target.checked)}
                    />
                    {t("exam.workbench.autoCompleteSolutionsOption")}
                  </label>
                </div>

                <div className="space-y-1.5">
                  <span className="block text-[11px] text-muted-foreground">
                    {t("exam.workbench.customPointsByTypeHint")}
                  </span>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {CUSTOM_POINT_TYPES.map((qt) => (
                      <label key={qt} className="space-y-0.5">
                        <span className="text-[11px] text-muted-foreground">
                          {getQuestionTypeLabel(qt, t)}
                        </span>
                        <input
                          type="number"
                          step="0.5"
                          min={0.5}
                          max={200}
                          value={pointsByType[qt] ?? ""}
                          placeholder={t("exam.workbench.defaultPointsPlaceholder")}
                          onChange={(e) =>
                            setPointsByType((prev) => ({ ...prev, [qt]: e.target.value }))
                          }
                          className="h-8 w-full rounded-lg border border-border bg-background px-2 text-xs text-foreground"
                        />
                      </label>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>

        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            {t("common.cancel")}
          </Button>
          <Button
            type="button"
            disabled={importing || !title.trim() || (!file && !rawText.trim())}
            onClick={() => void handleSubmit()}
          >
            {importing ? t("exam.importing") : t("exam.confirmImportPaperBtn")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
