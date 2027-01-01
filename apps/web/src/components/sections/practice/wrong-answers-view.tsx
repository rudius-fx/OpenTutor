"use client";

import { useT } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { RotateCcw, CheckCircle2, AlertTriangle } from "lucide-react";
import { listWrongAnswers, retryWrongAnswer, getWrongAnswerStats, type WrongAnswer } from "@/lib/api";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SkeletonText } from "@/components/ui/skeleton";
import { toast } from "sonner";

interface WrongAnswersViewProps {
  courseId: string;
  contentNodeId?: string;
  includeDescendants?: boolean;
}

interface RetryState {
  value: string;
  submitting: boolean;
  feedback: {
    is_correct: boolean;
    correct_answer: string | null;
    explanation: string | null;
  } | null;
}

const CATEGORY_KEYS: Record<string, string> = {
  conceptual: "errorCategory.conceptual",
  procedural: "errorCategory.procedural",
  computational: "errorCategory.computational",
  reading: "errorCategory.reading",
  careless: "errorCategory.careless",
};

const DIAGNOSIS_KEYS: Record<string, string> = {
  fundamental_gap: "diagnosis.fundamentalGap",
  transfer_gap: "diagnosis.transferGap",
  trap_vulnerability: "diagnosis.trapVulnerability",
  carelessness: "diagnosis.carelessness",
  mastered: "diagnosis.mastered",
};

function formatBadgeLabel(value: string): string {
  return value
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function isChoiceQuestion(item: WrongAnswer): boolean {
  return !!item.options && Object.keys(item.options).length > 0;
}

const VIRTUALIZE_THRESHOLD = 20;

const WrongAnswerRow = memo(function WrongAnswerRow({
  item,
  retryState,
  onRetryInputChange,
  onRetrySubmit,
}: {
  item: WrongAnswer;
  retryState?: RetryState;
  onRetryInputChange: (id: string, value: string) => void;
  onRetrySubmit: (item: WrongAnswer, answer: string) => void;
}) {
  const t = useT();
  const optionEntries = useMemo(
    () => Object.entries(item.options ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    [item.options],
  );

  const value = retryState?.value ?? "";
  const submitting = retryState?.submitting ?? false;
  const feedback = retryState?.feedback;

  return (
    <article
      className="rounded-2xl card-shadow bg-card p-4 space-y-3"
      data-testid={`wrong-answer-row-${item.id}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-2">
          <MarkdownRenderer
            content={item.question ?? t("wrongAnswers.untitled")}
            compact
            className="text-sm font-medium text-foreground"
          />
          <div className="flex flex-wrap gap-2">
            {item.question_type ? (
              <Badge variant="outline">{getQuestionTypeLabel(item.question_type, t)}</Badge>
            ) : null}
            {item.error_category ? (
              <Badge variant="secondary">
                {CATEGORY_KEYS[item.error_category] ? t(CATEGORY_KEYS[item.error_category]) : formatBadgeLabel(item.error_category)}
              </Badge>
            ) : null}
            {item.diagnosis ? (
              <Badge variant="secondary">
                {DIAGNOSIS_KEYS[item.diagnosis] ? t(DIAGNOSIS_KEYS[item.diagnosis]) : formatBadgeLabel(item.diagnosis)}
              </Badge>
            ) : null}
            <Badge variant="outline">{t("wrongAnswers.reviewedCount").replace("{count}", String(item.review_count))}</Badge>
          </div>
        </div>
        <Badge variant={item.mastered ? "secondary" : "outline"}>
          {item.mastered ? t("diagnosis.mastered") : t("wrongAnswers.needsRetry")}
        </Badge>
      </div>

      <div className="rounded-xl bg-muted/30 p-3 text-sm space-y-1">
        <div className="flex flex-wrap items-baseline gap-1 text-muted-foreground">
          <span className="shrink-0">{t("wrongAnswers.yourLastAnswer")}:</span>
          {item.user_answer ? (
            <MarkdownRenderer content={item.user_answer} inline className="text-foreground" />
          ) : (
            <span className="text-foreground">—</span>
          )}
        </div>
        {item.knowledge_points?.length ? (
          <div className="flex flex-wrap gap-1.5 pt-1">
            {item.knowledge_points.slice(0, 4).map((point) => (
              <Badge key={point} variant="outline" className="text-[10px]">
                {point}
              </Badge>
            ))}
          </div>
        ) : null}
      </div>

      {isChoiceQuestion(item) ? (
        <div className="grid gap-2 sm:grid-cols-2">
          {optionEntries.map(([key, label]) => (
            <Button
              key={key}
              type="button"
              variant={value === key ? "default" : "outline"}
              className="h-auto justify-start whitespace-normal py-3 text-left"
              disabled={submitting}
              onClick={() => onRetrySubmit(item, key)}
            >
              <span className="mr-2 shrink-0 font-semibold">{key}.</span>
              <MarkdownRenderer content={label} inline className="min-w-0 flex-1 text-left" />
            </Button>
          ))}
        </div>
      ) : (
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input
            value={value}
            disabled={submitting}
            placeholder={t("wrongAnswers.retryPlaceholder")}
            onChange={(event) => onRetryInputChange(item.id, event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && value.trim()) {
                event.preventDefault();
                onRetrySubmit(item, value);
              }
            }}
          />
          <Button
            type="button"
            disabled={submitting || !value.trim()}
            onClick={() => onRetrySubmit(item, value)}
          >
            {submitting ? t("wrongAnswers.retrying") : t("wrongAnswers.retryAction")}
          </Button>
        </div>
      )}

      {feedback ? (
        <div
          className={`rounded-xl border p-3 space-y-2 ${
            feedback.is_correct
              ? "border-success/40 bg-success-muted/40"
              : "border-warning/40 bg-warning-muted/40"
          }`}
        >
          <div className="flex items-center gap-2 text-sm font-medium">
            {feedback.is_correct ? (
              <CheckCircle2 className="size-4 text-success" />
            ) : (
              <AlertTriangle className="size-4 text-warning-foreground" />
            )}
            <span>{feedback.is_correct ? t("wrongAnswers.correctOnRetry") : t("wrongAnswers.stillNeedsWork")}</span>
          </div>
          {feedback.correct_answer ? (
            <div className="flex flex-wrap items-baseline gap-1 text-sm text-muted-foreground">
              <span className="shrink-0">{t("wrongAnswers.correctAnswerLabel")}:</span>
              <MarkdownRenderer
                content={feedback.correct_answer}
                inline
                className="text-foreground"
              />
            </div>
          ) : null}
          {feedback.explanation ? (
            <MarkdownRenderer
              content={feedback.explanation}
              className="prose prose-sm max-w-none dark:prose-invert"
            />
          ) : null}
        </div>
      ) : null}
    </article>
  );
});

export function WrongAnswersView({
  courseId,
  contentNodeId,
  includeDescendants = true,
}: WrongAnswersViewProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const [items, setItems] = useState<WrongAnswer[]>([]);
  const [stats, setStats] = useState<{
    total: number;
    mastered: number;
    unmastered: number;
  } | null>(null);
  const [loading, setLoading] = useState(true);
  const [retryStateById, setRetryStateById] = useState<Record<string, RetryState>>({});

  const loadWrongAnswers = useCallback(async () => {
    try {
      const [wrongAnswers, summary] = await Promise.all([
        listWrongAnswers(courseId, {
          mastered: false,
          ...(contentNodeId ? { contentNodeId, includeDescendants } : {}),
        }),
        getWrongAnswerStats(
          courseId,
          contentNodeId ? { contentNodeId, includeDescendants } : undefined,
        ),
      ]);
      setItems(wrongAnswers);
      setStats(summary);
    } catch {
      setItems([]);
      setStats(null);
    } finally {
      setLoading(false);
    }
  }, [courseId, contentNodeId, includeDescendants]);

  useEffect(() => {
    void loadWrongAnswers();
  }, [loadWrongAnswers]);

  const onRetryInputChange = useCallback((id: string, value: string) => {
    setRetryStateById((prev) => ({
      ...prev,
      [id]: {
        value,
        submitting: prev[id]?.submitting ?? false,
        feedback: prev[id]?.feedback ?? null,
      },
    }));
  }, []);

  const onRetrySubmit = useCallback(async (item: WrongAnswer, rawAnswer: string) => {
    const answer = rawAnswer.trim();
    if (!answer) return;

    setRetryStateById((prev) => ({
      ...prev,
      [item.id]: {
        value: answer,
        submitting: true,
        feedback: prev[item.id]?.feedback ?? null,
      },
    }));

    try {
      const result = await retryWrongAnswer(item.id, answer);
      setRetryStateById((prev) => ({
        ...prev,
        [item.id]: {
          value: answer,
          submitting: false,
          feedback: result,
        },
      }));

      if (result.is_correct) {
        toast.success(tRef.current("wrongAnswers.clearedToast"));
        await loadWrongAnswers();
      } else {
        toast.error(tRef.current("wrongAnswers.stillIncorrectToast"));
      }
    } catch (error) {
      setRetryStateById((prev) => ({
        ...prev,
        [item.id]: {
          value: answer,
          submitting: false,
          feedback: prev[item.id]?.feedback ?? null,
        },
      }));
      toast.error((error as Error).message || tRef.current("wrongAnswers.retryFailed"));
    }
  }, [loadWrongAnswers]);

  const shouldVirtualize = items.length > VIRTUALIZE_THRESHOLD;
  const rowVirtualizer = useVirtualizer({
    count: shouldVirtualize ? items.length : 0,
    getScrollElement: () => scrollContainerRef.current,
    estimateSize: () => 220,
    overscan: 5,
    initialRect: { width: 720, height: 600 },
  });

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center p-8" data-testid="wrong-answers-panel" role="status">
        <SkeletonText lines={4} className="w-full max-w-2xl" />
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div
        className="flex-1 flex flex-col items-center justify-center gap-3 p-8 text-center"
        data-testid="wrong-answers-panel"
      >
        <CheckCircle2 className="size-10 text-success" />
        <div>
          <p className="text-sm font-medium">{t("wrongAnswers.noActive")}</p>
          <p className="text-xs text-muted-foreground">
            {t("wrongAnswers.emptyHint")}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div
      role="region"
      aria-label={t("a11y.wrongAnswers")}
      className="flex-1 flex flex-col overflow-hidden"
      data-testid="wrong-answers-panel"
    >
      <div className="border-b border-border/60 px-4 py-3">
        <div className="flex items-center gap-2 text-sm font-medium">
          <RotateCcw className="size-4 text-warning-foreground" />
          <span>{t("wrongAnswers.title")}</span>
        </div>
        <p className="mt-1 text-xs text-muted-foreground">
          {t("wrongAnswers.headerHint")}
        </p>
      </div>

      <div ref={scrollContainerRef} className="flex-1 overflow-y-auto p-4 space-y-4">
        {stats ? (
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="rounded-2xl card-shadow bg-card p-3">
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{t("wrongAnswers.active")}</p>
              <p className="mt-1 text-xl font-semibold tabular-nums">{stats.unmastered}</p>
            </div>
            <div className="rounded-2xl card-shadow bg-card p-3">
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{t("wrongAnswers.mastered")}</p>
              <p className="mt-1 text-xl font-semibold tabular-nums">{stats.mastered}</p>
            </div>
            <div className="rounded-2xl card-shadow bg-card p-3">
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{t("wrongAnswers.allLogged")}</p>
              <p className="mt-1 text-xl font-semibold tabular-nums">{stats.total}</p>
            </div>
          </div>
        ) : null}

        {shouldVirtualize ? (
          <div
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              width: "100%",
              position: "relative",
            }}
          >
            {rowVirtualizer.getVirtualItems().map((virtualRow) => {
              const item = items[virtualRow.index];
              if (!item) return null;
              return (
                <div
                  key={item.id}
                  data-index={virtualRow.index}
                  ref={rowVirtualizer.measureElement}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                  className="pb-3"
                >
                  <WrongAnswerRow
                    item={item}
                    retryState={retryStateById[item.id]}
                    onRetryInputChange={onRetryInputChange}
                    onRetrySubmit={onRetrySubmit}
                  />
                </div>
              );
            })}
          </div>
        ) : (
          <div className="space-y-3">
            {items.map((item) => (
              <WrongAnswerRow
                key={item.id}
                item={item}
                retryState={retryStateById[item.id]}
                onRetryInputChange={onRetryInputChange}
                onRetrySubmit={onRetrySubmit}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
