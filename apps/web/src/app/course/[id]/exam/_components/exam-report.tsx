"use client";

import { useState } from "react";
import { ArrowLeft, CheckCircle2, ChevronDown, ChevronUp, Clock, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT, useTF } from "@/lib/i18n-context";
import type { ExamReport, ExamReportBreakdownItem } from "@/lib/api";

interface ExamReportViewProps {
  report: ExamReport;
  onBack: () => void;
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

export function ExamReportView({ report, onBack }: ExamReportViewProps) {
  const t = useT();
  const tf = useTF();
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});

  const toggleExpand = (pid: string) => {
    setExpandedIds((prev) => ({ ...prev, [pid]: !prev[pid] }));
  };

  const elapsedMin =
    report.elapsed_seconds !== null ? Math.max(1, Math.round(report.elapsed_seconds / 60)) : null;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <Button variant="ghost" size="sm" onClick={onBack} className="gap-1.5">
          <ArrowLeft className="size-4" />
          {t("exam.backToBuilder")}
        </Button>
        {report.timed_out && (
          <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 text-xs font-medium text-amber-600 dark:text-amber-400">
            {t("exam.timedOutBadge")}
          </span>
        )}
      </div>

      {/* 成绩总览 */}
      <section className="rounded-2xl border border-border/60 bg-card/60 p-6">
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
          <div>
            <div className="text-xs text-muted-foreground">{t("exam.accuracyLabel")}</div>
            <div className="text-3xl font-bold text-brand mt-1">{report.accuracy}%</div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("exam.scoreLabel")}</div>
            <div className="text-2xl font-semibold mt-1">
              {report.correct_count} / {report.total_count}
            </div>
          </div>
          <div>
            <div className="text-xs text-muted-foreground">{t("exam.answeredLabel")}</div>
            <div className="text-2xl font-semibold mt-1">{report.answered_count}</div>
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
      </section>

      {/* 分项统计 */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <BreakdownCard
          title={t("exam.breakdownBySource")}
          items={report.by_source_priority}
          labelResolver={(k) => t(`bank.priority.${k}`)}
        />
        <BreakdownCard
          title={t("exam.breakdownByDifficulty")}
          items={report.by_difficulty}
          labelResolver={(k) => `L${k}`}
        />
        <BreakdownCard title={t("exam.breakdownByType")} items={report.by_question_type} />
        <BreakdownCard title={t("exam.breakdownByConcept")} items={report.by_concept} />
      </div>

      {/* 逐题复盘（默认折叠答案解析，点开查看） */}
      <section className="space-y-3">
        <h3 className="text-sm font-semibold">{t("exam.reviewItemsTitle")}</h3>
        {report.items.map((item, idx) => {
          const isExpanded = Boolean(expandedIds[item.problem_id]);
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
                    <div className="text-sm font-medium whitespace-pre-wrap">
                      {idx + 1}. {item.question}
                    </div>
                    <div className="text-xs text-muted-foreground">
                      {t("exam.yourAnswerLabel")}:{" "}
                      <span className="font-medium text-foreground">
                        {item.user_answer?.trim() || t("exam.unansweredPlaceholder")}
                      </span>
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

              {isExpanded && (
                <div className="rounded-lg border border-border/50 bg-muted/30 p-3 space-y-1.5 text-xs">
                  <div>
                    <span className="font-semibold text-emerald-600 dark:text-emerald-400">
                      {t("bank.detail.correctAnswer")}:{" "}
                    </span>
                    <span className="whitespace-pre-wrap">{item.correct_answer || "—"}</span>
                  </div>
                  {item.explanation && (
                    <div className="text-muted-foreground whitespace-pre-wrap">
                      <span className="font-semibold text-foreground">{t("bank.detail.explanation")}: </span>
                      {item.explanation}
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
