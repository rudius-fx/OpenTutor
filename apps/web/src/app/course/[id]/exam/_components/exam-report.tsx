"use client";

import { useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2, ChevronDown, ChevronUp, Clock, Save, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  overrideExamScores,
  type ExamReport,
  type ExamReportBreakdownItem,
} from "@/lib/api";
import { overrideGuestExamScores } from "@/lib/guest-local-store";

interface ExamReportViewProps {
  report: ExamReport;
  isGuest?: boolean;
  guestScopeKey?: string;
  overrideScoresFn?: typeof overrideExamScores;
  onBack: () => void;
  onReportUpdated?: (next: ExamReport) => void;
}

function BreakdownCard({
  title,
  items,
  labelResolver,
}: {
  title: string;
  items: ExamReportBreakdownItem[];
  labelResolver?: (key: string) => string;
}) {
  if (items.length === 0) return null;
  return (
    <div className="rounded-xl border border-border/60 bg-background/60 p-4 space-y-2.5">
      <div className="text-xs font-semibold text-muted-foreground">{title}</div>
      <div className="space-y-2">
        {items.map((it) => (
          <div key={it.key} className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <span className="truncate font-medium">
                {labelResolver ? labelResolver(it.key) : it.key}
              </span>
              <span className="text-muted-foreground">
                {it.correct}/{it.total} ({it.accuracy}%)
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="h-full rounded-full bg-brand transition-all"
                style={{ width: `${Math.min(100, Math.max(0, it.accuracy))}%` }}
              />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function ExamReportView({
  report,
  isGuest = false,
  guestScopeKey,
  overrideScoresFn = overrideExamScores,
  onBack,
  onReportUpdated,
}: ExamReportViewProps) {
  const t = useT();
  const tf = useTF();
  const [currentReport, setCurrentReport] = useState<ExamReport>(report);
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [scoreDrafts, setScoreDrafts] = useState<Record<string, string>>({});
  const [savingPid, setSavingPid] = useState<string | null>(null);
  const [scoreError, setScoreError] = useState<string | null>(null);

  // 切换查看不同历史成绩单时同步重置内部状态，防止残留上一份报告数据
  useEffect(() => {
    setCurrentReport(report);
    setExpandedIds({});
    setScoreDrafts({});
    setScoreError(null);
  }, [report.id, report]);

  const toggleExpand = (pid: string) => {
    setExpandedIds((prev) => ({ ...prev, [pid]: !prev[pid] }));
  };

  const handleSaveScore = async (problemId: string, maxPoints: number) => {
    const raw = scoreDrafts[problemId];
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed < 0 || parsed > maxPoints) {
      setScoreError(tf("exam.scoreRangeError", { max: maxPoints }));
      return;
    }
    setSavingPid(problemId);
    setScoreError(null);
    try {
      const effectiveGuestScope = guestScopeKey ?? currentReport.course_id ?? "";
      const updated = isGuest
        ? overrideGuestExamScores(effectiveGuestScope, currentReport.id, [
            { problem_id: problemId, earned_points: parsed },
          ])
        : await overrideScoresFn(currentReport.id, [
            { problem_id: problemId, earned_points: parsed },
          ]);
      if (!updated) {
        throw new Error(t("exam.scoreSaveFailed"));
      }
      setCurrentReport(updated);
      onReportUpdated?.(updated);
    } catch (err) {
      setScoreError(err instanceof Error ? err.message : t("exam.scoreSaveFailed"));
    } finally {
      setSavingPid(null);
    }
  };

  const elapsedMin =
    currentReport.elapsed_seconds !== null
      ? Math.max(1, Math.round(currentReport.elapsed_seconds / 60))
      : null;

  const hasPoints =
    currentReport.total_points !== null && currentReport.total_points !== undefined;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button variant="ghost" size="sm" onClick={onBack} className="gap-1.5">
          <ArrowLeft className="size-4" />
          {t("exam.backToBuilder")}
        </Button>
        <div className="flex items-center gap-2">
          {currentReport.paper_title && (
            <span className="text-xs font-semibold text-foreground">{currentReport.paper_title}</span>
          )}
          {currentReport.timed_out && (
            <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 text-xs font-medium text-amber-600 dark:text-amber-400">
              {t("exam.timedOutBadge")}
            </span>
          )}
        </div>
      </div>

      {/* 成绩总览 */}
      <section className="rounded-2xl border border-border/60 bg-card/60 p-6">
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          {hasPoints ? (
            <div>
              <div className="text-xs text-muted-foreground">{t("exam.totalPointsScoreLabel")}</div>
              <div className="text-3xl font-bold text-brand mt-1">
                {currentReport.earned_points ?? 0} / {currentReport.total_points}
              </div>
            </div>
          ) : (
            <div>
              <div className="text-xs text-muted-foreground">{t("exam.accuracyLabel")}</div>
              <div className="text-3xl font-bold text-brand mt-1">{currentReport.accuracy}%</div>
            </div>
          )}
          <div>
            <div className="text-xs text-muted-foreground">{t("exam.scoreLabel")}</div>
            <div className="text-2xl font-semibold mt-1">
              {currentReport.correct_count} / {currentReport.total_count}
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("exam.answeredLabel")}</div>
            <div className="text-2xl font-semibold mt-1">{currentReport.answered_count}</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground flex items-center gap-1">
              <Clock className="size-3" />
              {t("exam.elapsedLabel")}
            </div>
            <div className="text-2xl font-semibold mt-1">
              {elapsedMin !== null ? tf("exam.minutesShort", { count: elapsedMin }) : "—"}
            </div>
          </div>
        </div>

        {/* 按大题得分汇总 */}
        {currentReport.by_section && currentReport.by_section.length > 0 && (
          <div className="mt-5 border-t border-border/50 pt-4 grid grid-cols-1 gap-2 sm:grid-cols-3">
            {currentReport.by_section.map((sec) => (
              <div
                key={sec.section_id}
                className="flex items-center justify-between rounded-xl bg-muted/40 px-3 py-2 text-xs"
              >
                <span className="font-medium truncate">{sec.title}</span>
                <span className="font-semibold text-brand shrink-0">
                  {sec.earned_points} / {sec.max_points}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      {scoreError && (
        <div className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {scoreError}
        </div>
      )}

      {/* 分项统计 */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <BreakdownCard
          title={t("exam.breakdownBySource")}
          items={currentReport.by_source_priority}
          labelResolver={(k) => t(`bank.priority.${k}`)}
        />
        <BreakdownCard
          title={t("exam.breakdownByDifficulty")}
          items={currentReport.by_difficulty}
          labelResolver={(k) => `L${k}`}
        />
        <BreakdownCard
          title={t("exam.breakdownByType")}
          items={currentReport.by_question_type}
          labelResolver={(k) => getQuestionTypeLabel(k, t)}
        />
        <BreakdownCard title={t("exam.breakdownByConcept")} items={currentReport.by_concept} />
      </div>

      {/* 逐题复盘（默认折叠答案解析，支持主观题手动调分） */}
      <section className="space-y-3">
        <h3 className="text-sm font-semibold">{t("exam.reviewItemsTitle")}</h3>
        {currentReport.items.map((item, idx) => {
          const isExpanded = Boolean(expandedIds[item.problem_id]);
          const maxPts = item.max_points ?? 1;
          const earnedPts = item.earned_points ?? (item.is_correct ? maxPts : 0);
          const draftVal = scoreDrafts[item.problem_id] ?? String(earnedPts);

          return (
            <div
              key={item.problem_id}
              className="rounded-xl border border-border/60 bg-card/60 p-4 space-y-2.5"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  {item.is_correct ? (
                    <CheckCircle2 className="size-4 text-emerald-500 shrink-0 mt-0.5" />
                  ) : (
                    <XCircle className="size-4 text-destructive shrink-0 mt-0.5" />
                  )}
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      {item.section_title && (
                        <span className="rounded bg-muted px-1.5 py-0.5 font-medium">
                          {item.section_title}
                        </span>
                      )}
                      <span className="rounded bg-brand/10 px-1.5 py-0.5 font-medium text-brand">
                        {earnedPts} / {maxPts}
                      </span>
                      {item.needs_manual_grading && (
                        <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-600 dark:text-amber-400">
                          {t("exam.needsManualGradingBadge")}
                        </span>
                      )}
                      {item.is_score_overridden && (
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-600 dark:text-emerald-400">
                          {t("exam.scoreOverriddenBadge")}
                        </span>
                      )}
                    </div>
                    <div className="flex items-start gap-1 text-sm font-medium">
                      <span className="shrink-0">{idx + 1}.</span>
                      <MarkdownRenderer
                        content={item.question}
                        compact
                        className="min-w-0 flex-1"
                      />
                    </div>
                    <div className="flex flex-wrap items-baseline gap-1 text-xs text-muted-foreground">
                      <span className="shrink-0">{t("exam.yourAnswerLabel")}:</span>
                      {item.user_answer?.trim() ? (
                        <MarkdownRenderer
                          content={item.user_answer}
                          inline
                          className="font-medium text-foreground"
                        />
                      ) : (
                        <span className="font-medium text-foreground">
                          {t("exam.unansweredPlaceholder")}
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => toggleExpand(item.problem_id)}
                  className="shrink-0 gap-1 text-xs"
                >
                  {isExpanded ? t("bank.detail.hideAnswer") : t("bank.detail.showAnswer")}
                  {isExpanded ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
                </Button>
              </div>

              {/* 手动调分（已交卷场次支持） */}
              {currentReport.status === "completed" && (
                <div className="flex flex-wrap items-center gap-2 pt-1 text-xs">
                  <span className="text-muted-foreground">{t("exam.adjustScoreLabel")}</span>
                  <input
                    type="number"
                    step="0.5"
                    min={0}
                    max={maxPts}
                    value={draftVal}
                    onChange={(e) =>
                      setScoreDrafts((prev) => ({ ...prev, [item.problem_id]: e.target.value }))
                    }
                    className="h-7 w-20 rounded-md border border-border bg-background px-2 text-xs"
                  />
                  <span className="text-muted-foreground">/ {maxPts}</span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={savingPid === item.problem_id}
                    onClick={() => void handleSaveScore(item.problem_id, maxPts)}
                    className="h-7 px-2 text-[11px] gap-1"
                  >
                    <Save className="size-3" />
                    {t("exam.saveScoreBtn")}
                  </Button>
                </div>
              )}

              {isExpanded && (
                <div className="rounded-lg border border-border/50 bg-muted/30 p-3 space-y-2 text-xs">
                  <div className="space-y-1">
                    <div className="font-semibold text-emerald-600 dark:text-emerald-400">
                      {t("bank.detail.correctAnswer")}:
                    </div>
                    {item.correct_answer?.trim() ? (
                      <MarkdownRenderer content={item.correct_answer} compact />
                    ) : (
                      <span>—</span>
                    )}
                  </div>
                  {item.explanation && (
                    <div className="space-y-1 text-muted-foreground">
                      <div className="font-semibold text-foreground">{t("bank.detail.explanation")}:</div>
                      <MarkdownRenderer content={item.explanation} compact />
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </section>
    </div>
  );
}
