"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, FolderTree, Layers, Sparkles } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { isSuspiciousChapterExplosion, type UnifiedImportJobResponse } from "@/lib/api";

interface UnifiedImportReviewPanelProps {
  job: UnifiedImportJobResponse;
  applyChapters: boolean;
  onApplyChaptersChange: (val: boolean) => void;
  createNewChapters: boolean;
  onCreateNewChaptersChange: (val: boolean) => void;
  reorderByFile: boolean;
  onReorderByFileChange: (val: boolean) => void;
  applyProblems: boolean;
  onApplyProblemsChange: (val: boolean) => void;
  applyFlashcards: boolean;
  onApplyFlashcardsChange: (val: boolean) => void;
  disabled?: boolean;
}

export function UnifiedImportReviewPanel({
  job,
  applyChapters,
  onApplyChaptersChange,
  createNewChapters,
  onCreateNewChaptersChange,
  reorderByFile,
  onReorderByFileChange,
  applyProblems,
  onApplyProblemsChange,
  applyFlashcards,
  onApplyFlashcardsChange,
  disabled = false,
}: UnifiedImportReviewPanelProps) {
  const t = useT();
  const chapterPlan = job.chapter_plan;
  const qaReport = job.qa_match_report;
  const qaVer = job.qa_verification;
  const diagLog = job.diagnostic_log;
  const [diagExpanded, setDiagExpanded] = useState(false);
  const [diagFilter, setDiagFilter] = useState<string>("all");

  const getDiagReasonLabel = (code: string) => {
    switch (code) {
      case "qa_verify_flagged":
        return t("importCenter.diagReason.qa_verify_flagged");
      case "missing_options":
        return t("importCenter.diagReason.missing_options");
      case "missing_question_no":
        return t("importCenter.diagReason.missing_question_no");
      case "missing_sub_group":
        return t("importCenter.diagReason.missing_sub_group");
      case "answer_subgroup_missing":
        return t("importCenter.diagReason.answer_subgroup_missing");
      case "missing_answer_entry":
        return t("importCenter.diagReason.missing_answer_entry");
      case "no_answer_extracted":
        return t("importCenter.diagReason.no_answer_extracted");
      case "llm_degraded_to_rules":
        return t("importCenter.diagReason.llm_degraded_to_rules");
      default:
        return code;
    }
  };

  const filteredDiagItems = diagLog
    ? diagFilter === "all"
      ? diagLog.items
      : diagLog.items.filter((it) => it.reason_code === diagFilter)
    : [];

  return (
    <div className="space-y-4" data-testid="unified-import-review-panel">
      {/* 汇总指标条 */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge variant="outline">
          {t("importCenter.summarySources").replace("{count}", String(job.sources_summary.length))}
        </Badge>
        {chapterPlan ? (
          <Badge variant="outline" className="border-brand/40 text-brand">
            <FolderTree className="size-3 mr-1" />
            {t("importCenter.summaryChapters")
              .replace("{matched}", String(chapterPlan.matched_count))
              .replace("{created}", String(chapterPlan.new_count))}
          </Badge>
        ) : null}
        <Badge variant="outline">
          {t("importCenter.summaryProblems").replace("{count}", String(job.problem_count))}
        </Badge>
        {(job.preview_duplicates_skipped ?? 0) > 0 ? (
          <Badge
            variant="outline"
            data-testid="unified-import-preview-duplicates-badge"
            className="text-muted-foreground"
          >
            {t("importCenter.summaryDuplicatesSkipped").replace(
              "{count}",
              String(job.preview_duplicates_skipped ?? 0),
            )}
          </Badge>
        ) : null}
        {job.flashcard_count > 0 ? (
          <Badge variant="outline">
            <Layers className="size-3 mr-1" />
            {t("importCenter.summaryFlashcards").replace("{count}", String(job.flashcard_count))}
          </Badge>
        ) : null}
        {job.sources_summary.some((s) => s.parser_engine === "mineru") ? (
          <Badge variant="outline" className="border-emerald-500/40 text-emerald-700 dark:text-emerald-300">
            MinerU
          </Badge>
        ) : job.sources_summary.some((s) => s.parser_engine === "vlm_markdown") ? (
          <Badge variant="outline" className="text-muted-foreground">
            VLM Markdown
          </Badge>
        ) : null}
      </div>

      {/* 章节目录对齐预览 */}
      {chapterPlan && chapterPlan.items.length > 0 ? (
        <div className="rounded-xl border border-border bg-muted/20 p-3 space-y-2.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-foreground flex items-center gap-1.5">
              <FolderTree className="size-3.5 text-brand" />
              {t("importCenter.chapterAlignmentTitle")}
            </span>
            <label className="inline-flex items-center gap-1.5 cursor-pointer text-muted-foreground">
              <input
                type="checkbox"
                checked={applyChapters}
                disabled={disabled}
                onChange={(e) => onApplyChaptersChange(e.target.checked)}
              />
              {t("importCenter.applyChaptersToggle")}
            </label>
          </div>

          {applyChapters ? (
            <>
              {isSuspiciousChapterExplosion(chapterPlan) ? (
                <p className="text-[11px] text-amber-700 dark:text-amber-300">
                  {t("importCenter.tooManyNewChaptersHint").replace(
                    "{count}",
                    String(chapterPlan.new_count),
                  )}
                </p>
              ) : null}
              <div className="flex flex-wrap items-center gap-4 text-[11px] text-muted-foreground">
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={createNewChapters}
                    disabled={disabled}
                    onChange={(e) => onCreateNewChaptersChange(e.target.checked)}
                  />
                  {t("importCenter.createNewChaptersToggle")}
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer text-amber-700 dark:text-amber-300">
                  <input
                    type="checkbox"
                    checked={reorderByFile}
                    disabled={disabled}
                    data-testid="unified-import-reorder-checkbox"
                    onChange={(e) => onReorderByFileChange(e.target.checked)}
                  />
                  {t("importCenter.reorderByFileToggle")}
                </label>
              </div>
              <div className="max-h-40 overflow-y-auto space-y-1 pr-1">
                {chapterPlan.items.map((ch, idx) => {
                  const depth = Math.min(Math.max(ch.level ?? 0, 0), 2);
                  return (
                    <div
                      key={`${ch.file_title}-${ch.normalized_key}-${idx}`}
                      style={depth > 0 ? { paddingLeft: `${depth * 16 + 10}px` } : undefined}
                      className="flex items-center justify-between gap-2 rounded-lg border border-border/60 bg-background px-2.5 py-1.5"
                    >
                      <span className="truncate font-medium text-foreground">
                        {depth > 0 ? (
                          <span className="mr-1.5 text-muted-foreground/70 select-none">└</span>
                        ) : null}
                        {ch.file_title}
                      </span>
                      {ch.action === "match" ? (
                        <Badge variant="outline" className="text-[10px] shrink-0 text-emerald-700 dark:text-emerald-300 border-emerald-500/30">
                          {t("importCenter.chapterMatchBadge").replace(
                            "{target}",
                            ch.matched_node_title || "",
                          )}
                        </Badge>
                      ) : (
                        <Badge variant="outline" className="text-[10px] shrink-0 text-brand border-brand/30">
                          {t("importCenter.chapterCreateBadge")}
                        </Badge>
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          ) : null}
        </div>
      ) : null}

      {/* 跨文件题↔答匹配与抽样校验报告 */}
      {qaReport ? (
        <div
          className={`rounded-xl border p-3 space-y-2 text-xs ${
            qaVer?.status === "warning"
              ? "border-amber-500/50 bg-amber-500/10"
              : "border-border bg-muted/20"
          }`}
          data-testid="unified-import-qa-report"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-foreground flex items-center gap-1.5">
              {qaVer?.status === "warning" ? (
                <AlertTriangle className="size-3.5 text-amber-600 dark:text-amber-400" />
              ) : (
                <CheckCircle2 className="size-3.5 text-emerald-600 dark:text-emerald-400" />
              )}
              {t("importCenter.qaMatchTitle")}
            </span>
            <span className="text-[11px] text-muted-foreground">
              {t("importCenter.qaMatchStats")
                .replace("{matched}", String(qaReport.matched_count))
                .replace("{total}", String(qaReport.total_problems))}
            </span>
          </div>

          {qaVer ? (
            <div className="text-[11px] space-y-1.5">
              {qaVer.status === "warning" ? (
                <>
                  <p className="font-medium text-amber-800 dark:text-amber-200">
                    {t("importCenter.qaVerifyWarning").replace(
                      "{rate}",
                      String(Math.round((qaVer.pass_rate ?? 0) * 100)),
                    )}
                  </p>
                  {qaVer.flagged_samples.length > 0 ? (
                    <div className="space-y-1">
                      {qaVer.flagged_samples.slice(0, 3).map((sample, idx) => (
                        <div
                          key={`${sample.question_no ?? idx}-${idx}`}
                          className="rounded-md border border-amber-500/30 bg-background/80 p-2 text-[11px]"
                        >
                          <div className="flex items-baseline gap-1 font-medium text-foreground">
                            <span className="shrink-0">#{sample.question_no || idx + 1}:</span>
                            <MarkdownRenderer
                              content={sample.question ?? ""}
                              inline
                              className="min-w-0 flex-1 line-clamp-1"
                            />
                          </div>
                          <div className="flex flex-wrap items-baseline gap-1 text-muted-foreground">
                            <span className="shrink-0">{t("importCenter.qaSampleAnswer")}:</span>
                            <MarkdownRenderer content={sample.matched_answer ?? ""} inline />
                            <span>— {sample.reason}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </>
              ) : qaVer.status === "passed" ? (
                <p className="text-emerald-700 dark:text-emerald-300">
                  {t("importCenter.qaVerifyPassed")
                    .replace("{passed}", String(qaVer.passed_count))
                    .replace("{sampled}", String(qaVer.sampled_count))}
                </p>
              ) : (
                <p className="text-muted-foreground">{t("importCenter.qaVerifySkipped")}</p>
              )}
            </div>
          ) : null}
        </div>
      ) : null}

      {/* 题目与闪卡入库开关与预览 */}
      <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
        {job.problem_count > 0 ? (
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={applyProblems}
              disabled={disabled}
              onChange={(e) => onApplyProblemsChange(e.target.checked)}
            />
            {t("importCenter.applyProblemsToggle").replace("{count}", String(job.problem_count))}
          </label>
        ) : null}
        {job.flashcard_count > 0 ? (
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={applyFlashcards}
              disabled={disabled}
              onChange={(e) => onApplyFlashcardsChange(e.target.checked)}
            />
            {t("importCenter.applyFlashcardsToggle").replace("{count}", String(job.flashcard_count))}
          </label>
        ) : null}
      </div>

      {job.problem_previews.length > 0 && applyProblems ? (
        <div className="max-h-48 overflow-y-auto space-y-1.5 pr-1">
          {job.problem_previews.slice(0, 20).map((item) => (
            <div
              key={`${item.index}-${item.question.slice(0, 16)}`}
              className="rounded-lg border border-border/60 bg-background px-2.5 py-2 text-xs space-y-1"
            >
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge variant="outline" className="text-[10px]">
                  {getQuestionTypeLabel(item.question_type, t)}
                </Badge>
                {item.chapter_hint ? (
                  <Badge variant="outline" className="text-[10px] text-muted-foreground">
                    {item.chapter_hint}
                  </Badge>
                ) : null}
                {item.qa_match_strategy ? (
                  <Badge variant="outline" className="text-[10px] border-emerald-500/30 text-emerald-700 dark:text-emerald-300">
                    <Sparkles className="size-2.5 mr-0.5" />
                    {t("importCenter.qaMatchedBadge")}
                  </Badge>
                ) : null}
              </div>
              <div className="text-foreground line-clamp-3">
                <MarkdownRenderer content={item.question} compact disableLinks />
              </div>
              {item.correct_answer ? (
                <div className="text-[11px] text-muted-foreground flex items-baseline gap-1 overflow-hidden">
                  <span className="shrink-0">{t("quiz.correctAnswerLabel")}</span>
                  <MarkdownRenderer content={item.correct_answer} inline disableLinks />
                </div>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}

      {/* 解析问题诊断日志块（常驻展示：0 问题显示绿色通过条，>0 问题显示琥珀色可折叠列表） */}
      {diagLog && diagLog.total_issues === 0 ? (
        <div
          data-testid="unified-import-diagnostic-log-clean"
          className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 px-3 py-2 text-xs text-emerald-800 dark:text-emerald-300 flex items-center gap-1.5"
        >
          <CheckCircle2 className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
          <span>{t("importCenter.diagLogClean")}</span>
        </div>
      ) : null}
      {diagLog && diagLog.total_issues > 0 ? (
        <div
          data-testid="unified-import-diagnostic-log"
          className="rounded-xl border border-amber-500/35 bg-amber-500/5 p-3 space-y-2.5 text-xs"
        >
          <button
            type="button"
            data-testid="unified-import-diagnostic-toggle"
            onClick={() => setDiagExpanded((prev) => !prev)}
            className="flex w-full items-center justify-between gap-2 text-left"
          >
            <span className="flex items-center gap-1.5 font-medium text-amber-900 dark:text-amber-200">
              {diagExpanded ? (
                <ChevronDown className="size-3.5 shrink-0" />
              ) : (
                <ChevronRight className="size-3.5 shrink-0" />
              )}
              <AlertTriangle className="size-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
              <span>
                {t("importCenter.diagLogTitle").replace("{count}", String(diagLog.total_issues))}
              </span>
            </span>
            <span className="text-[11px] text-muted-foreground shrink-0">
              {diagExpanded ? t("importCenter.diagCollapse") : t("importCenter.diagExpand")}
            </span>
          </button>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setDiagFilter("all");
                setDiagExpanded(true);
              }}
              className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                diagFilter === "all"
                  ? "border-amber-500 bg-amber-500/20 font-medium text-foreground"
                  : "border-border bg-background/70 text-muted-foreground hover:text-foreground"
              }`}
            >
              {t("importCenter.diagFilterAll")} ({diagLog.total_issues})
            </button>
            {diagLog.summary_by_reason.map((s) => (
              <button
                key={s.code}
                type="button"
                data-testid={`diag-filter-${s.code}`}
                onClick={() => {
                  setDiagFilter(s.code);
                  setDiagExpanded(true);
                }}
                className={`rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                  diagFilter === s.code
                    ? "border-amber-500 bg-amber-500/20 font-medium text-foreground"
                    : "border-border bg-background/70 text-muted-foreground hover:text-foreground"
                }`}
              >
                {getDiagReasonLabel(s.code)} ({s.count})
              </button>
            ))}
          </div>

          {diagExpanded ? (
            <div className="max-h-56 overflow-y-auto space-y-1.5 pr-1">
              {filteredDiagItems.map((item) => (
                <div
                  key={`${item.index}-${item.reason_code}`}
                  className="rounded-lg border border-border/60 bg-background/90 px-2.5 py-2 space-y-1 text-[11px]"
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono font-semibold text-muted-foreground">
                      #{item.question_no || item.index}
                    </span>
                    <Badge variant="outline" className="text-[10px]">
                      {getQuestionTypeLabel(item.question_type, t)}
                    </Badge>
                    {item.chapter_hint ? (
                      <Badge variant="outline" className="text-[10px] text-muted-foreground">
                        {item.chapter_hint}
                      </Badge>
                    ) : null}
                    <Badge
                      variant="secondary"
                      className="text-[10px] bg-amber-500/15 text-amber-800 dark:text-amber-200"
                    >
                      {getDiagReasonLabel(item.reason_code)}
                    </Badge>
                  </div>
                  <MarkdownRenderer
                    content={item.question}
                    inline
                    disableLinks
                    className="text-foreground line-clamp-2"
                  />
                  <p className="text-muted-foreground">{item.detail}</p>
                </div>
              ))}
              {diagLog.truncated ? (
                <p className="text-center text-[10px] text-muted-foreground pt-1">
                  {t("importCenter.diagTruncatedHint").replace("{shown}", String(diagLog.items.length))}
                </p>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {job.warnings.length > 0 ? (
        <div className="rounded-lg border border-border bg-muted/30 p-2.5 text-[11px] text-muted-foreground space-y-0.5">
          {job.warnings.slice(0, 5).map((w, idx) => (
            <p key={idx}>• {w}</p>
          ))}
        </div>
      ) : null}
    </div>
  );
}
