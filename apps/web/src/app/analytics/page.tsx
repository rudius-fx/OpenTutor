"use client";

import { useEffect, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";
import {
  getLearningOverview,
  getGlobalTrends,
  getMemoryStats,
  triggerConsolidation,
  type LearningOverview,
  type LearningTrends,
  type MemoryStats,
} from "@/lib/api";
import { MetricCard } from "./metric-card";
import { DiagnosedPatterns } from "./diagnosed-patterns";
import { MemoryHealthSection } from "./memory-health-section";
import { MemoryTimelineSection } from "./memory-timeline-section";
import { CourseSummaries } from "./course-summaries";

const StudyTimeChart = dynamic(
  () => import("./study-time-chart").then((m) => m.StudyTimeChart),
  { ssr: false },
);
const QuizActivityChart = dynamic(
  () => import("./quiz-activity-chart").then((m) => m.QuizActivityChart),
  { ssr: false },
);
const GapDistributionChart = dynamic(
  () => import("./gap-distribution-chart").then((m) => m.GapDistributionChart),
  { ssr: false },
);
const ErrorBreakdownChart = dynamic(
  () => import("./error-breakdown-chart").then((m) => m.ErrorBreakdownChart),
  { ssr: false },
);

export default function AnalyticsPage() {
  const t = useT();
  const router = useRouter();
  const { isGuest, roleReady = true } = useAuthRole();
  const [overview, setOverview] = useState<LearningOverview | null>(null);
  const [trends, setTrends] = useState<LearningTrends | null>(null);
  const [memStats, setMemStats] = useState<MemoryStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [consolidating, setConsolidating] = useState(false);

  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    let cancelled = false;

    Promise.allSettled([getLearningOverview(), getGlobalTrends(30), getMemoryStats()])
      .then(([overviewResult, trendsResult, memoryResult]) => {
        if (cancelled) return;
        if (overviewResult.status === "fulfilled") {
          setOverview(overviewResult.value);
        }
        if (trendsResult.status === "fulfilled") {
          setTrends(trendsResult.value);
        }
        if (memoryResult.status === "fulfilled") {
          setMemStats(memoryResult.value);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [isGuest, roleReady]);

  if (!roleReady || isGuest) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <span className="text-muted-foreground animate-pulse">{t("common.loading")}</span>
      </div>
    );
  }

  const handleConsolidate = async () => {
    setConsolidating(true);
    try {
      await triggerConsolidation();
      const ms = await getMemoryStats();
      setMemStats(ms);
    } catch {
      // ignore
    } finally {
      setConsolidating(false);
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <span className="text-muted-foreground animate-pulse">{t("common.loading")}</span>
      </div>
    );
  }

  const totalMinutes = overview?.total_study_minutes ?? 0;
  const trendData = trends?.trend ?? [];

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border/60 px-6 py-3 flex items-center gap-3 glass">
        <button
          type="button"
          onClick={() => router.push("/")}
          className="text-sm text-muted-foreground hover:text-foreground"
          title={t("analytics.backToDashboard")}
        >
          &larr; {t("common.back")}
        </button>
        <h1 className="text-lg font-semibold text-foreground">{t("analytics.title")}</h1>
        <div className="ml-auto" />
      </header>

      <div className="max-w-6xl mx-auto p-6 space-y-6" data-testid="analytics-page">
        {/* Key Metrics */}
        <div className="grid md:grid-cols-4 gap-4">
          <MetricCard
            label={t("analytics.metric.courses")}
            value={String(overview?.total_courses ?? 0)}
          />
          <MetricCard
            label={t("analytics.metric.avgMastery")}
            value={
              overview?.average_mastery != null
                ? `${(overview.average_mastery * 100).toFixed(0)}%`
                : "—"
            }
          />
          <MetricCard
            label={t("analytics.metric.studyTime")}
            value={totalMinutes >= 60 ? `${Math.floor(totalMinutes / 60)}h ${totalMinutes % 60}m` : `${totalMinutes}m`}
          />
          <MetricCard
            label={t("analytics.metric.quizQuestions")}
            value={String(trendData.reduce((sum, d) => sum + d.quiz_total, 0))}
          />
        </div>

        {/* Charts Row */}
        <div className="grid lg:grid-cols-2 gap-6">
          <StudyTimeChart data={trendData} />
          <QuizActivityChart data={trendData} />
        </div>

        {/* Pie Charts Row */}
        <div className="grid lg:grid-cols-2 gap-6">
          <GapDistributionChart gapBreakdown={overview?.gap_type_breakdown ?? {}} />
          <ErrorBreakdownChart errorBreakdown={overview?.error_category_breakdown ?? {}} />
        </div>

        <DiagnosedPatterns diagnosisBreakdown={overview?.diagnosis_breakdown ?? {}} />

        {/* Memory Health */}
        {memStats && memStats.total > 0 && (
          <MemoryHealthSection
            memStats={memStats}
            consolidating={consolidating}
            onConsolidate={handleConsolidate}
          />
        )}

        {/* Daily Memory Timeline (v0.14.0) */}
        <MemoryTimelineSection
          courses={(overview?.course_summaries ?? []).map((c) => ({
            course_id: c.course_id,
            course_name: c.course_name,
          }))}
        />

        {/* Course Summaries */}
        <CourseSummaries courseSummaries={overview?.course_summaries ?? []} />
      </div>
    </div>
  );
}
