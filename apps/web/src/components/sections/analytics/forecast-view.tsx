"use client";

import { useEffect, useState } from "react";
import { getForgettingForecast, type ForgettingForecast, type ForgettingPrediction } from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface ForecastViewProps {
  courseId: string;
}

const URGENCY_STYLES: Record<string, { bg: string; text: string; labelKey: string }> = {
  overdue: { bg: "bg-red-100 dark:bg-red-900/30", text: "text-red-700 dark:text-red-400", labelKey: "forecast.urgency.overdue" },
  urgent: { bg: "bg-orange-100 dark:bg-orange-900/30", text: "text-orange-700 dark:text-orange-400", labelKey: "forecast.urgency.urgent" },
  warning: { bg: "bg-yellow-100 dark:bg-yellow-900/30", text: "text-yellow-700 dark:text-yellow-400", labelKey: "forecast.urgency.soon" },
  ok: { bg: "bg-zinc-100 dark:bg-zinc-800", text: "text-zinc-600 dark:text-zinc-400", labelKey: "forecast.urgency.ok" },
  suspended: { bg: "bg-muted", text: "text-muted-foreground", labelKey: "forecast.urgency.paused" },
};

function RetrievabilityBar({ value }: { value: number }) {
  const t = useT();
  const pct = Math.round(value * 100);
  const color =
    pct >= 90 ? "bg-emerald-500" :
    pct >= 70 ? "bg-yellow-500" :
    pct >= 50 ? "bg-orange-500" :
    "bg-red-500";

  return (
    <div className="flex items-center gap-2 min-w-[120px]">
      <div role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={t("analytics.retrievability")} className="flex-1 h-1.5 rounded-full bg-muted overflow-hidden">
        <div className={`h-full rounded-full ${color} transition-all`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-[10px] tabular-nums text-muted-foreground w-8 text-right">{pct}%</span>
    </div>
  );
}

function PredictionRow({ prediction }: { prediction: ForgettingPrediction }) {
  const t = useT();
  const tf = useTF();
  const style = URGENCY_STYLES[prediction.urgency] ?? URGENCY_STYLES.ok;
  const daysText =
    prediction.days_until_threshold <= 0
      ? t("forecast.now")
      : prediction.days_until_threshold < 1
        ? t("forecast.lessThanOneDay")
        : tf("forecast.daysShort", { count: Math.round(prediction.days_until_threshold) });

  const displayTitle =
    prediction.title === "Course-level" ? t("forecast.courseLevel") : prediction.title;

  const lastReviewed = prediction.last_reviewed
    ? new Date(prediction.last_reviewed).toLocaleDateString(undefined, { month: "short", day: "numeric" })
    : "—";

  return (
    <div className="flex items-center gap-3 px-3.5 py-2.5 rounded-xl bg-muted/30 hover:bg-muted/50 transition-colors">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-1.5">
          <p className="text-xs font-medium truncate">{displayTitle}</p>
          {prediction.needs_variant && (
            <span className="shrink-0 rounded-full bg-amber-100 dark:bg-amber-900/30 px-1.5 py-0.5 text-[9px] font-medium text-amber-700 dark:text-amber-300">
              {t("forecast.variant")}
            </span>
          )}
        </div>
        <p className="text-[10px] text-muted-foreground">
          {t("forecast.lastLabel")}: {lastReviewed} · {t("forecast.stabilityLabel")}:{" "}
          {tf("forecast.daysShort", { count: prediction.stability_days })}
          {prediction.due_date ? ` · ${t("forecast.dueLabel")}: ${prediction.due_date}` : ""}
        </p>
      </div>
      <RetrievabilityBar value={prediction.current_retrievability} />
      <span
        className={`shrink-0 text-[10px] font-medium px-1.5 py-0.5 rounded-full ${style.bg} ${style.text}`}
      >
        {prediction.urgency === "ok" ? daysText : t(style.labelKey)}
      </span>
    </div>
  );
}

export function ForecastView({ courseId }: ForecastViewProps) {
  const t = useT();
  const [data, setData] = useState<ForgettingForecast | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getForgettingForecast(courseId)
      .then((d) => { if (!cancelled) setData(d); })
      .catch(() => { if (!cancelled) setError(true); });
    return () => { cancelled = true; };
  }, [courseId]);

  if (error) {
    return (
      <div className="flex-1 flex items-center justify-center p-8 text-xs text-muted-foreground">
        {t("analytics.loadFailed")}
      </div>
    );
  }

  if (!data) {
    return (
      <div className="flex-1 flex flex-col gap-3 p-4">
        <div className="h-4 w-48 bg-muted animate-pulse rounded" />
        <div className="h-3 w-full bg-muted animate-pulse rounded" />
        <div className="h-3 w-3/4 bg-muted animate-pulse rounded" />
      </div>
    );
  }

  if (data.total_items === 0) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
        <p className="text-sm text-muted-foreground">{t("forecast.emptyTitle")}</p>
        <p className="text-xs text-muted-foreground mt-1">
          {t("forecast.emptyDesc")}
        </p>
      </div>
    );
  }

  const needsAttention = data.predictions.filter(
    (p) => p.urgency === "overdue" || p.urgency === "urgent" || p.urgency === "warning",
  );
  const okItems = data.predictions.filter((p) => p.urgency === "ok" || p.urgency === "suspended");

  return (
    <div role="region" aria-label={t("analytics.forecastPanel")} className="flex-1 flex flex-col overflow-y-auto" data-testid="forecast-panel">
      {/* Summary cards */}
      <div className="grid grid-cols-3 gap-2 p-4 pb-2">
        <div className="rounded-2xl card-shadow bg-card p-3.5 flex flex-col gap-0.5">
          <span className="text-xs text-muted-foreground">{t("analytics.forecastTracked")}</span>
          <span className="text-xl font-semibold tabular-nums">{data.total_items}</span>
        </div>
        <div className="rounded-2xl card-shadow bg-red-50 dark:bg-red-900/20 p-3.5 flex flex-col gap-0.5">
          <span className="text-xs text-red-600 dark:text-red-400">{t("analytics.forecastUrgent")}</span>
          <span className="text-xl font-semibold tabular-nums text-red-700 dark:text-red-400">
            {data.urgent_count}
          </span>
        </div>
        <div className="rounded-2xl card-shadow bg-yellow-50 dark:bg-yellow-900/20 p-3.5 flex flex-col gap-0.5">
          <span className="text-xs text-yellow-600 dark:text-yellow-400">{t("analytics.forecastWarning")}</span>
          <span className="text-xl font-semibold tabular-nums text-yellow-700 dark:text-yellow-400">
            {data.warning_count}
          </span>
        </div>
      </div>

      {/* Needs attention section */}
      {needsAttention.length > 0 && (
        <div className="px-4 pb-2">
          <h4 className="text-xs font-medium text-muted-foreground uppercase tracking-wide mb-1">
            {t("forecast.needsReview").replace("{count}", String(needsAttention.length))}
          </h4>
          <div className="space-y-0.5">
            {needsAttention.map((p, i) => (
              <PredictionRow key={p.concept_id ?? p.content_node_id ?? i} prediction={p} />
            ))}
          </div>
        </div>
      )}

      {/* OK section */}
      {okItems.length > 0 && (
        <div className="px-4 pb-4">
          <h4 className="text-xs font-medium text-muted-foreground uppercase tracking-wide mb-1">
            {t("forecast.onTrack").replace("{count}", String(okItems.length))}
          </h4>
          <div className="space-y-0.5">
            {okItems.map((p, i) => (
              <PredictionRow key={p.concept_id ?? p.content_node_id ?? i} prediction={p} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
