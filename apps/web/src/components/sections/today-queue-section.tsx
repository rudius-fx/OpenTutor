"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { getTodayQueue, type TodayQueue, type TodayQueueItem } from "@/lib/api";
import { useT } from "@/lib/i18n-context";
import { createRequestSequencer } from "@/lib/latest-request";
import { TodaySessionRunner } from "./today-session-runner";

/** How many items to show before the "show all" toggle. */
const PREVIEW_COUNT = 6;
const STRATEGY_STORAGE_KEY = "opentutor:today-strategy:v1";
const BUDGET_PRESETS: Array<number | null> = [15, 30, 45, 60, null];

interface TodayStrategyPrefs {
  budgetMinutes: number | null;
  collapseByConcept: boolean;
  courseQuota: boolean;
}

const DEFAULT_STRATEGY_PREFS: TodayStrategyPrefs = {
  budgetMinutes: 30,
  collapseByConcept: true,
  courseQuota: true,
};

function readStoredStrategy(): TodayStrategyPrefs {
  if (typeof window === "undefined") return DEFAULT_STRATEGY_PREFS;
  try {
    const raw = window.localStorage.getItem(STRATEGY_STORAGE_KEY);
    if (!raw) return DEFAULT_STRATEGY_PREFS;
    const parsed = JSON.parse(raw) as Partial<TodayStrategyPrefs>;
    const budget =
      parsed.budgetMinutes === null ||
      (typeof parsed.budgetMinutes === "number" && BUDGET_PRESETS.includes(parsed.budgetMinutes))
        ? parsed.budgetMinutes
        : DEFAULT_STRATEGY_PREFS.budgetMinutes;
    return {
      budgetMinutes: budget,
      collapseByConcept:
        typeof parsed.collapseByConcept === "boolean"
          ? parsed.collapseByConcept
          : DEFAULT_STRATEGY_PREFS.collapseByConcept,
      courseQuota:
        typeof parsed.courseQuota === "boolean"
          ? parsed.courseQuota
          : DEFAULT_STRATEGY_PREFS.courseQuota,
    };
  } catch {
    return DEFAULT_STRATEGY_PREFS;
  }
}

function writeStoredStrategy(prefs: TodayStrategyPrefs): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STRATEGY_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // 隐私模式或配额受限时静默忽略
  }
}

const STATE_LABEL: Record<string, string> = {
  new: "today.state.new",
  learning: "today.state.learning",
  review: "today.state.review",
  relearning: "today.state.relearning",
};

function formatOverdue(days: number, t: (key: string) => string): string {
  if (days < 1) return `${Math.round(days * 24)}${t("today.unitHours")}`;
  if (days < 10) return `${days.toFixed(1)}${t("today.unitDays")}`;
  return `${Math.round(days)}${t("today.unitDays")}`;
}

/**
 * Scheduling badge — three states, not two.
 *
 * A never-reviewed card has no `due_at` at all. Calling that "on time" claims a
 * schedule exists and was met, which is the opposite of the truth, so it gets
 * its own neutral state instead.
 */
function DueBadge({ item }: { item: TodayQueueItem }) {
  const t = useT();

  if (item.due_at == null) {
    return (
      <span className="shrink-0 rounded-full bg-muted px-2 py-1 text-[11px] font-medium text-muted-foreground">
        {t("today.notScheduled")}
      </span>
    );
  }

  if (item.overdue) {
    return (
      <span className="shrink-0 rounded-full bg-destructive/10 px-2 py-1 text-[11px] font-medium text-destructive tabular-nums">
        {t("today.late").replace("{time}", formatOverdue(item.overdue_days, t))}
      </span>
    );
  }

  return (
    <span className="shrink-0 rounded-full bg-success-muted px-2 py-1 text-[11px] font-medium text-success">
      {t("today.onTime")}
    </span>
  );
}

function QueueItemRow({
  item,
  index,
  onOpen,
}: {
  item: TodayQueueItem;
  index: number;
  onOpen: (item: TodayQueueItem) => void;
}) {
  const t = useT();
  const isCard = item.kind === "card";
  const stateKey = STATE_LABEL[item.fsrs_state] ?? "today.state.review";

  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(item)}
        className="group flex w-full items-start gap-3 rounded-xl border border-border bg-card px-4 py-3 text-left transition-colors hover:border-brand/40 hover:bg-muted/40"
      >
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-medium tabular-nums text-muted-foreground">
          {index + 1}
        </span>

        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 block text-sm font-medium text-foreground">
            {item.question}
          </span>
          <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            {isCard && (
              <span className="rounded-full bg-info-muted px-1.5 py-0.5 text-[10px] font-medium text-info">
                {t("today.kind.card")}
              </span>
            )}
            {!isCard && item.source_category === "imported" && (
              <span
                data-testid="today-row-imported"
                className="rounded-full bg-brand/10 px-1.5 py-0.5 text-[10px] font-medium text-brand"
              >
                {t("quiz.source.imported")}
              </span>
            )}
            {!isCard && (item.collapsed_count ?? 0) > 0 && (
              <span
                data-testid="today-row-collapsed"
                className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground"
              >
                {t("today.row.collapsedBadge").replace("{count}", String(item.collapsed_count))}
              </span>
            )}
            {item.sprint && (
              <span className="rounded-full bg-warning-muted px-1.5 py-0.5 text-[10px] font-medium text-warning">
                {t("today.sprint.badge")}
              </span>
            )}
            <span className="truncate">{item.course_name}</span>
            <span aria-hidden="true">·</span>
            <span>
              {isCard && item.new ? t("today.newCard") : t(stateKey)}
            </span>
            {!isCard && (
              <>
                <span aria-hidden="true">·</span>
                <span>
                  {item.accuracy == null
                    ? t("today.noEvidence")
                    : t("today.accuracy").replace(
                        "{percent}",
                        String(Math.round(item.accuracy * 100)),
                      )}
                </span>
              </>
            )}
          </span>
        </span>

        <DueBadge item={item} />
      </button>
    </li>
  );
}

export function TodayQueueSection() {
  const t = useT();

  const [queue, setQueue] = useState<TodayQueue | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [strategy, setStrategy] = useState<TodayStrategyPrefs>(readStoredStrategy);
  // 原地连刷模式：null 表示列表视图，非 null 为当前启动下标
  const [runnerStartIndex, setRunnerStartIndex] = useState<number | null>(null);
  // Mount, refresh and retry all call load(), so two responses can arrive out
  // of order. Only the most recently started request may write state.
  const [requests] = useState(createRequestSequencer);

  const updateStrategy = useCallback((patch: Partial<TodayStrategyPrefs>) => {
    setStrategy((prev) => {
      const next = { ...prev, ...patch };
      writeStoredStrategy(next);
      return next;
    });
  }, []);

  const load = useCallback(async () => {
    const ticket = requests.begin();
    setLoading(true);
    setError(null);
    try {
      const next = await getTodayQueue({
        limit: 200,
        ...(strategy.budgetMinutes != null ? { budgetMinutes: strategy.budgetMinutes } : {}),
        ...(strategy.collapseByConcept ? { maxPerConcept: 1 } : {}),
        courseQuota: strategy.courseQuota,
      });
      if (!requests.isLatest(ticket)) return;
      setQueue(next);
    } catch (err) {
      if (!requests.isLatest(ticket)) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (requests.isLatest(ticket)) setLoading(false);
    }
  }, [requests, strategy.budgetMinutes, strategy.collapseByConcept, strategy.courseQuota]);

  useEffect(() => {
    void load();
  }, [load]);

  const counts = queue?.counts;
  const allItems = useMemo(
    () => [...(queue?.due ?? []), ...(queue?.upcoming ?? [])],
    [queue],
  );
  const visible = showAll ? allItems : allItems.slice(0, PREVIEW_COUNT);
  const canStart = allItems.length > 0;

  // 点列表项或「开始」直接按同一份 allItems 下标启动原地连刷
  const openItem = useCallback(
    (item: TodayQueueItem) => {
      const idx = allItems.findIndex((candidate) =>
        candidate.kind === "card" && item.kind === "card"
          ? candidate.card_key === item.card_key
          : candidate.kind === "problem" && item.kind === "problem"
            ? candidate.problem_id === item.problem_id
            : false,
      );
      setRunnerStartIndex(idx >= 0 ? idx : 0);
    },
    [allItems],
  );

  const start = useCallback(() => {
    if (allItems.length > 0) setRunnerStartIndex(0);
  }, [allItems.length]);

  const exitRunner = useCallback(() => {
    setRunnerStartIndex(null);
    void load();
  }, [load]);

  const summary = (() => {
    if (loading) return t("today.loading");
    if (!counts) return t("today.subtitle");
    if (counts.cards_due > 0) {
      return t("today.summaryWithCards")
        .replace("{problems}", String(counts.due))
        .replace("{cards}", String(counts.cards_due))
        .replace("{minutes}", String(queue?.est_minutes ?? 0));
    }
    return t("today.summary")
      .replace("{due}", String(counts.due))
      .replace("{minutes}", String(queue?.est_minutes ?? 0));
  })();

  // The overlay only re-ranks, so all we surface is "this course is sprinting".
  const sprintBanner = (() => {
    const sprint = queue?.sprint;
    if (!sprint?.active || sprint.courses.length === 0) return null;
    const entry = sprint.courses[0];
    // The server sends the name with the entry. The breakdown is only a
    // fallback for a response from an older build; a sprinting course can be
    // absent from it when none of its items made today's queue.
    const courseName =
      entry.course_name ||
      queue?.by_course.find((c) => c.course_id === entry.course_id)?.course_name ||
      "";
    // No name at all means an unrenderable banner: "Sprint: " says nothing.
    if (!courseName) return null;
    const days = entry.days_to_exam;
    if (days == null) return t("today.sprint.forced").replace("{course}", courseName);
    if (days <= 0) return t("today.sprint.today").replace("{course}", courseName);
    return t("today.sprint.banner")
      .replace("{course}", courseName)
      .replace("{days}", String(days));
  })();

  return (
    <section className="flex flex-col gap-4 rounded-2xl border border-border bg-card p-5 card-shadow sm:p-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex flex-col gap-1">
          <h2 className="text-lg font-semibold tracking-tight text-foreground">
            {t("today.title")}
          </h2>
          <p className="text-sm text-muted-foreground">{summary}</p>
          {sprintBanner && (
            <p className="w-fit rounded-full bg-warning-muted px-2 py-0.5 text-[11px] font-medium text-warning">
              {sprintBanner}
            </p>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => void load()}
            className="h-9 rounded-full border border-border px-4 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            {t("today.refresh")}
          </button>
          <button
            type="button"
            onClick={start}
            disabled={!canStart || runnerStartIndex !== null}
            className="h-10 rounded-full bg-brand px-6 text-sm font-medium text-brand-foreground transition-all hover:opacity-90 hover:shadow-md disabled:cursor-not-allowed disabled:opacity-40"
          >
            {t("today.start")}
          </button>
        </div>
      </div>

      {runnerStartIndex !== null && allItems.length > 0 ? (
        <TodaySessionRunner
          items={allItems}
          cards={queue?.cards ?? []}
          startIndex={runnerStartIndex}
          onExit={exitRunner}
          onCompleted={exitRunner}
        />
      ) : (
        <>
          <div
            data-testid="today-strategy-bar"
            className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-muted/20 px-3 py-2 text-xs"
          >
            <span className="text-muted-foreground font-medium">{t("today.strategy.budgetLabel")}</span>
            <div className="inline-flex flex-wrap items-center gap-1" role="group" aria-label={t("today.strategy.budgetLabel")}>
              {BUDGET_PRESETS.map((preset) => {
                const active = strategy.budgetMinutes === preset;
                const key = preset == null ? "unlimited" : String(preset);
                return (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    data-testid={`today-budget-${key}`}
                    onClick={() => updateStrategy({ budgetMinutes: preset })}
                    className={`h-6 rounded-md px-2 text-[11px] transition-colors ${
                      active
                        ? "bg-primary text-primary-foreground font-medium"
                        : "text-muted-foreground hover:bg-muted hover:text-foreground"
                    }`}
                  >
                    {preset == null ? t("today.strategy.unlimited") : `${preset}m`}
                  </button>
                );
              })}
            </div>

            <div className="flex flex-wrap items-center gap-3 sm:ml-auto text-muted-foreground">
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={strategy.collapseByConcept}
                  onChange={(e) => updateStrategy({ collapseByConcept: e.target.checked })}
                  data-testid="today-toggle-collapse"
                />
                <span>{t("today.strategy.collapseByConcept")}</span>
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={strategy.courseQuota}
                  onChange={(e) => updateStrategy({ courseQuota: e.target.checked })}
                  data-testid="today-toggle-quota"
                />
                <span>{t("today.strategy.courseQuota")}</span>
              </label>
            </div>
          </div>

          {counts != null &&
            ((counts.collapsed_by_concept ?? 0) > 0 ||
              (counts.deferred_by_budget ?? 0) > 0 ||
              (counts.suspended_excluded ?? 0) > 0 ||
              (counts.out_of_scope_excluded ?? 0) > 0) && (
              <p
                data-testid="today-budget-summary"
                className="text-xs text-muted-foreground"
              >
                {[
                  (counts.collapsed_by_concept ?? 0) > 0
                    ? t("today.strategy.collapsedHint").replace(
                        "{count}",
                        String(counts.collapsed_by_concept),
                      )
                    : null,
                  (counts.deferred_by_budget ?? 0) > 0
                    ? t("today.strategy.deferredHint").replace(
                        "{count}",
                        String(counts.deferred_by_budget),
                      )
                    : null,
                  (counts.suspended_excluded ?? 0) > 0
                    ? t("today.strategy.suspendedHint").replace(
                        "{count}",
                        String(counts.suspended_excluded),
                      )
                    : null,
                  (counts.out_of_scope_excluded ?? 0) > 0
                    ? t("today.strategy.outOfScopeHint").replace(
                        "{count}",
                        String(counts.out_of_scope_excluded),
                      )
                    : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}

          {error && (
            <div className="flex flex-col gap-2 rounded-xl bg-destructive/5 px-4 py-3 text-sm text-destructive">
              <span>
                {t("today.error")}: {error}
              </span>
              <button
                type="button"
                onClick={() => void load()}
                className="self-start rounded-full border border-destructive/30 px-3 py-1 text-xs"
              >
                {t("today.retry")}
              </button>
            </div>
          )}

          {!loading && !error && allItems.length === 0 && (
            <div className="flex flex-col items-center gap-1 rounded-xl border border-dashed border-border px-4 py-10 text-center">
              <p className="text-sm font-medium text-foreground">{t("today.empty.title")}</p>
              <p className="max-w-sm text-sm text-muted-foreground">{t("today.empty.hint")}</p>
            </div>
          )}

          {visible.length > 0 && (
            <ul className="flex flex-col gap-2">
              {visible.map((item, index) => (
                <QueueItemRow
                  key={item.kind === "card" ? item.card_key : item.problem_id}
                  item={item}
                  index={index}
                  onOpen={openItem}
                />
              ))}
            </ul>
          )}

          {allItems.length > PREVIEW_COUNT && (
            <button
              type="button"
              onClick={() => setShowAll((v) => !v)}
              className="self-start text-sm font-medium text-brand hover:underline"
            >
              {showAll
                ? t("today.showLess")
                : t("today.showAll").replace("{count}", String(allItems.length))}
            </button>
          )}

          {counts != null && counts.cards_held_back > 0 && (
            <p className="text-xs text-muted-foreground">
              {t("today.cardsHeldBack").replace("{count}", String(counts.cards_held_back))}
            </p>
          )}
        </>
      )}
    </section>
  );
}
