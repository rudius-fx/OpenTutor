"use client";

import { useState, useEffect, useCallback } from "react";
import { Calendar, CheckCircle2, Clock, Flame, History, Play, RotateCcw, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT, useTF } from "@/lib/i18n-context";
import {
  previewExam,
  startExam,
  updateCourse,
  postExamReset,
  type Course,
  type ExamHistoryItem,
  type ExamPreviewResponse,
  type ExamRoundActive,
  type PostExamResetResponse,
  type SourcePriority,
} from "@/lib/api";

const ALL_PRIORITIES: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

const PRIORITY_I18N: Record<SourcePriority, string> = {
  past_exam: "bank.priority.past_exam",
  predicted: "bank.priority.predicted",
  mock: "bank.priority.mock",
  exercise: "bank.priority.exercise",
  ai_generated: "bank.priority.ai_generated",
};

const ALL_DIFFICULTIES = [1, 2, 3] as const;

interface ExamBuilderProps {
  courseId: string;
  course: Course | null;
  history: ExamHistoryItem[];
  canEditCourse?: boolean;
  onCourseUpdated: (course: Course) => void;
  onExamStarted: (round: ExamRoundActive) => void;
  onOpenHistoryReport: (roundId: string) => void;
}

export function ExamBuilder({
  courseId,
  course,
  history,
  canEditCourse = true,
  onCourseUpdated,
  onExamStarted,
  onOpenHistoryReport,
}: ExamBuilderProps) {
  const t = useT();
  const tf = useTF();

  // ── 冲刺配置与考后重排状态 ──
  const [examDate, setExamDate] = useState<string>(
    typeof course?.metadata?.exam_date === "string" ? course.metadata.exam_date : "",
  );
  const [sprintWindow, setSprintWindow] = useState<number>(
    typeof course?.metadata?.sprint_window_days === "number" ? course.metadata.sprint_window_days : 14,
  );
  const [savingSprint, setSavingSprint] = useState(false);
  const [sprintNotice, setSprintNotice] = useState<string | null>(null);

  const [showResetPanel, setShowResetPanel] = useState(false);
  const [resetMode, setResetMode] = useState<"smooth_spread" | "clear_sprint_only">("smooth_spread");
  const [spreadDays, setSpreadDays] = useState<number>(7);
  const [resetting, setResetting] = useState(false);
  const [resetResult, setResetResult] = useState<PostExamResetResponse | null>(null);

  // ── 组卷筛选状态 ──
  const [selectedPriorities, setSelectedPriorities] = useState<SourcePriority[]>(ALL_PRIORITIES);
  const [selectedDifficulties, setSelectedDifficulties] = useState<number[]>([1, 2, 3]);
  const [unansweredOnly, setUnansweredOnly] = useState(false);
  const [totalCount, setTotalCount] = useState(20);
  const [durationMinutes, setDurationMinutes] = useState<number | null>(60);

  const [preview, setPreview] = useState<ExamPreviewResponse | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadPreview = useCallback(async () => {
    try {
      const res = await previewExam(courseId, {
        source_priorities: selectedPriorities.length > 0 ? selectedPriorities : undefined,
        difficulty_layers: selectedDifficulties.length > 0 ? selectedDifficulties : undefined,
        unanswered_only: unansweredOnly,
      });
      setPreview(res);
    } catch {
      // 预览失败不阻断界面
    }
  }, [courseId, selectedPriorities, selectedDifficulties, unansweredOnly]);

  useEffect(() => {
    let active = true;
    void previewExam(courseId, {
      source_priorities: selectedPriorities.length > 0 ? selectedPriorities : undefined,
      difficulty_layers: selectedDifficulties.length > 0 ? selectedDifficulties : undefined,
      unanswered_only: unansweredOnly,
    })
      .then((res) => {
        if (active) setPreview(res);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [courseId, selectedPriorities, selectedDifficulties, unansweredOnly]);

  const togglePriority = (prio: SourcePriority) => {
    setSelectedPriorities((prev) =>
      prev.includes(prio) ? prev.filter((p) => p !== prio) : [...prev, prio],
    );
  };

  const toggleDifficulty = (lvl: number) => {
    setSelectedDifficulties((prev) =>
      prev.includes(lvl) ? prev.filter((d) => d !== lvl) : [...prev, lvl],
    );
  };

  const handleSaveSprint = async () => {
    setSavingSprint(true);
    setSprintNotice(null);
    try {
      const updated = await updateCourse(courseId, {
        metadata: {
          exam_date: examDate.trim() || null,
          sprint_window_days: sprintWindow,
        },
      });
      onCourseUpdated(updated);
      setSprintNotice(t("exam.sprintSaved"));
    } catch (err) {
      setSprintNotice(err instanceof Error ? err.message : t("exam.sprintSaveFailed"));
    } finally {
      setSavingSprint(false);
    }
  };

  const handlePostExamReset = async () => {
    setResetting(true);
    setSprintNotice(null);
    try {
      const res = await postExamReset(courseId, {
        mode: resetMode,
        spread_days: spreadDays,
      });
      setResetResult(res);
      setExamDate("");
      setShowResetPanel(false);
      if (course) {
        onCourseUpdated({
          ...course,
          metadata: {
            ...(course.metadata ?? {}),
            exam_date: null,
            sprint: false,
            last_exam_date: res.cleared_exam_date ?? course.metadata?.last_exam_date ?? null,
            last_post_exam_reset_at: res.reset_at,
          },
        });
      }
      void loadPreview();
    } catch (err) {
      setSprintNotice(err instanceof Error ? err.message : t("exam.resetFailed"));
    } finally {
      setResetting(false);
    }
  };

  const handleStartExam = async () => {
    setStarting(true);
    setError(null);
    try {
      const round = await startExam(courseId, {
        source_priorities: selectedPriorities.length > 0 ? selectedPriorities : undefined,
        difficulty_layers: selectedDifficulties.length > 0 ? selectedDifficulties : undefined,
        unanswered_only: unansweredOnly,
        total_count: totalCount,
        duration_minutes: durationMinutes,
      });
      onExamStarted(round);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.startFailed"));
    } finally {
      setStarting(false);
    }
  };

  const hasSprintConfigured = Boolean(
    (typeof course?.metadata?.exam_date === "string" && course.metadata.exam_date) ||
      course?.metadata?.sprint,
  );

  return (
    <div className="space-y-6">
      {/* 1. 冲刺设置与考后一键重排卡片 (P4，仅课程所有者可修改课程元数据) */}
      {canEditCourse && (
      <section className="rounded-2xl border border-border/60 bg-card/60 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Flame className="size-4 text-amber-500" />
            <h2 className="text-sm font-semibold">{t("exam.sprintCardTitle")}</h2>
            {hasSprintConfigured && (
              <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-600 dark:text-amber-400">
                {t("exam.sprintConfigured")}
              </span>
            )}
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setShowResetPanel((v) => !v)}
            className="gap-1.5"
          >
            <RotateCcw className="size-3.5" />
            {t("exam.postExamResetBtn")}
          </Button>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs text-muted-foreground">
            <span className="flex items-center gap-1">
              <Calendar className="size-3" />
              {t("exam.examDateLabel")}
            </span>
            <input
              type="date"
              value={examDate}
              onChange={(e) => setExamDate(e.target.value)}
              className="block h-9 rounded-lg border border-border bg-background px-3 text-sm text-foreground"
            />
          </label>
          <label className="space-y-1 text-xs text-muted-foreground">
            <span>{t("exam.sprintWindowLabel")}</span>
            <input
              type="number"
              min={0}
              max={365}
              value={sprintWindow}
              onChange={(e) => setSprintWindow(Math.max(0, Math.min(365, Number(e.target.value) || 0)))}
              className="block h-9 w-24 rounded-lg border border-border bg-background px-3 text-sm text-foreground"
            />
          </label>
          <Button size="sm" onClick={handleSaveSprint} disabled={savingSprint}>
            {savingSprint ? t("exam.saving") : t("exam.saveSprint")}
          </Button>
          {sprintNotice && (
            <span className="text-xs text-muted-foreground">{sprintNotice}</span>
          )}
        </div>

        {showResetPanel && (
          <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 space-y-3">
            <p className="text-xs text-muted-foreground">{t("exam.postExamResetDesc")}</p>
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="radio"
                  name="resetMode"
                  checked={resetMode === "smooth_spread"}
                  onChange={() => setResetMode("smooth_spread")}
                />
                {t("exam.resetModeSmooth")}
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="radio"
                  name="resetMode"
                  checked={resetMode === "clear_sprint_only"}
                  onChange={() => setResetMode("clear_sprint_only")}
                />
                {t("exam.resetModeClearOnly")}
              </label>
              {resetMode === "smooth_spread" && (
                <label className="inline-flex items-center gap-1.5">
                  <span>{t("exam.spreadDaysLabel")}</span>
                  <select
                    value={spreadDays}
                    onChange={(e) => setSpreadDays(Number(e.target.value))}
                    className="h-8 rounded-md border border-border bg-background px-2 text-xs"
                  >
                    <option value={7}>7d</option>
                    <option value={14}>14d</option>
                    <option value={21}>21d</option>
                  </select>
                </label>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" onClick={handlePostExamReset} disabled={resetting}>
                {resetting ? t("exam.resetting") : t("exam.confirmReset")}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setShowResetPanel(false)}>
                {t("common.cancel")}
              </Button>
            </div>
          </div>
        )}

        {resetResult && (
          <div className="flex items-center gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
            <CheckCircle2 className="size-4 shrink-0" />
            <span>
              {tf("exam.resetSuccessSummary", {
                problems: resetResult.rescheduled_problems,
                concepts: resetResult.rescheduled_concepts,
                days: resetResult.spread_days,
              })}
            </span>
          </div>
        )}
      </section>
      )}

      {/* 2. D20 模拟考试组卷配置 */}
      <section className="rounded-2xl border border-border/60 bg-card/60 p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold flex items-center gap-2">
              <Sparkles className="size-4 text-brand" />
              {t("exam.builderTitle")}
            </h2>
            <p className="text-xs text-muted-foreground mt-0.5">{t("exam.builderSubtitle")}</p>
          </div>
          {preview && (
            <div className="rounded-xl bg-muted/60 px-3 py-1.5 text-xs font-medium">
              {tf("exam.availablePoolCount", { count: preview.available_count })}
            </div>
          )}
        </div>

        {/* 五级来源筛选 */}
        <div className="space-y-2">
          <div className="text-xs font-medium text-muted-foreground">{t("exam.sourcePriorityFilter")}</div>
          <div className="flex flex-wrap gap-2">
            {ALL_PRIORITIES.map((prio) => {
              const active = selectedPriorities.includes(prio);
              const count = preview?.by_source_priority?.[prio] ?? 0;
              return (
                <button
                  key={prio}
                  type="button"
                  onClick={() => togglePriority(prio)}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                    active
                      ? "border-brand bg-brand/10 text-brand"
                      : "border-border bg-background text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {t(PRIORITY_I18N[prio])} ({count})
                </button>
              );
            })}
          </div>
        </div>

        {/* 难度与题量/限时 */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <div className="space-y-2">
            <div className="text-xs font-medium text-muted-foreground">{t("exam.difficultyFilter")}</div>
            <div className="flex gap-2">
              {ALL_DIFFICULTIES.map((lvl) => {
                const active = selectedDifficulties.includes(lvl);
                const count = preview?.by_difficulty?.[String(lvl)] ?? 0;
                return (
                  <button
                    key={lvl}
                    type="button"
                    onClick={() => toggleDifficulty(lvl)}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                      active
                        ? "border-brand bg-brand/10 text-brand"
                        : "border-border bg-background text-muted-foreground"
                    }`}
                  >
                    L{lvl} ({count})
                  </button>
                );
              })}
            </div>
          </div>

          <label className="space-y-1.5 text-xs">
            <span className="font-medium text-muted-foreground">{t("exam.questionCountLabel")}</span>
            <input
              type="number"
              min={1}
              max={100}
              value={totalCount}
              onChange={(e) => setTotalCount(Math.max(1, Math.min(100, Number(e.target.value) || 1)))}
              className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
            />
          </label>

          <label className="space-y-1.5 text-xs">
            <span className="font-medium text-muted-foreground flex items-center gap-1">
              <Clock className="size-3" />
              {t("exam.durationLabel")}
            </span>
            <select
              value={durationMinutes === null ? "unlimited" : String(durationMinutes)}
              onChange={(e) =>
                setDurationMinutes(e.target.value === "unlimited" ? null : Number(e.target.value))
              }
              className="block h-9 w-full rounded-lg border border-border bg-background px-3 text-sm"
            >
              <option value="unlimited">{t("exam.durationUnlimited")}</option>
              <option value="30">{t("exam.minutesShort").replace("{count}", "30")}</option>
              <option value="45">{t("exam.minutesShort").replace("{count}", "45")}</option>
              <option value="60">{t("exam.minutesShort").replace("{count}", "60")}</option>
              <option value="90">{t("exam.minutesShort").replace("{count}", "90")}</option>
              <option value="120">{t("exam.minutesShort").replace("{count}", "120")}</option>
            </select>
          </label>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <label className="inline-flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
            <input
              type="checkbox"
              checked={unansweredOnly}
              onChange={(e) => setUnansweredOnly(e.target.checked)}
            />
            {t("exam.unansweredOnly")}
          </label>

          <Button
            onClick={handleStartExam}
            disabled={starting || (preview !== null && preview.available_count === 0)}
            className="gap-1.5"
          >
            <Play className="size-4" />
            {starting ? t("exam.starting") : t("exam.startExamBtn")}
          </Button>
        </div>

        {error && <p className="text-xs text-destructive">{error}</p>}
      </section>

      {/* 3. 往次模拟考试记录 */}
      <section className="rounded-2xl border border-border/60 bg-card/60 p-5 space-y-3">
        <h3 className="text-sm font-semibold flex items-center gap-2">
          <History className="size-4 text-muted-foreground" />
          {t("exam.historyTitle")}
        </h3>
        {history.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t("exam.historyEmpty")}</p>
        ) : (
          <div className="divide-y divide-border/50">
            {history.map((item) => (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="font-medium text-foreground">
                    {new Date(item.created_at).toLocaleString()}
                    <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                      {item.status === "completed" ? t("exam.statusCompleted") : t("exam.statusAbandoned")}
                    </span>
                  </div>
                  <div className="text-muted-foreground">
                    {tf("exam.historyMeta", {
                      correct: item.correct_count,
                      total: item.total_count,
                      accuracy: item.accuracy,
                    })}
                  </div>
                </div>
                <Button size="sm" variant="outline" onClick={() => onOpenHistoryReport(item.id)}>
                  {t("exam.viewReportBtn")}
                </Button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
