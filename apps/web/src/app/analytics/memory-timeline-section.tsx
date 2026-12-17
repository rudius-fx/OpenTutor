"use client";

import { useCallback, useEffect, useState } from "react";
import { CalendarDays, ChevronDown, ChevronRight } from "lucide-react";
import {
  getMemoryTimeline,
  type MemoryTimelineDay,
  type MemoryTimelineResponse,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";

interface CourseOption {
  course_id: string;
  course_name: string;
}

interface MemoryTimelineSectionProps {
  courses: CourseOption[];
}

export function MemoryTimelineSection({ courses }: MemoryTimelineSectionProps) {
  const t = useT();
  const [selectedCourseId, setSelectedCourseId] = useState<string>("");
  const [days, setDays] = useState<number>(30);
  const [data, setData] = useState<MemoryTimelineResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [expandedDates, setExpandedDates] = useState<Set<string>>(new Set());

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await getMemoryTimeline({
        days,
        ...(selectedCourseId ? { courseId: selectedCourseId } : {}),
      });
      setData(res);
      // 默认展开最近 2 个有记录的日期
      const initialExpanded = new Set<string>();
      for (const day of res.timeline) {
        if (day.practice_total > 0) {
          initialExpanded.add(day.date);
          if (initialExpanded.size >= 2) break;
        }
      }
      setExpandedDates(initialExpanded);
    } catch {
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [days, selectedCourseId]);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleDate = (dateStr: string) => {
    setExpandedDates((prev) => {
      const next = new Set(prev);
      if (next.has(dateStr)) next.delete(dateStr);
      else next.add(dateStr);
      return next;
    });
  };

  const activeDaysList: MemoryTimelineDay[] = (data?.timeline ?? []).filter(
    (d) => d.practice_total > 0 || d.new_concepts_count > 0 || d.reviewed_concepts_count > 0,
  );

  return (
    <section
      data-testid="memory-timeline-section"
      className="rounded-2xl border border-border bg-card p-5 card-shadow space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground flex items-center gap-2">
            <CalendarDays className="size-4 text-brand" />
            {t("analytics.timeline.title")}
          </h2>
          <p className="text-xs text-muted-foreground mt-0.5">
            {t("analytics.timeline.subtitle")}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedCourseId}
            onChange={(e) => setSelectedCourseId(e.target.value)}
            aria-label={t("analytics.timeline.courseFilter")}
            className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
          >
            <option value="">{t("analytics.timeline.allCourses")}</option>
            {courses.map((c) => (
              <option key={c.course_id} value={c.course_id}>
                {c.course_name}
              </option>
            ))}
          </select>

          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            aria-label={t("analytics.timeline.rangeFilter")}
            className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
          >
            <option value={14}>{t("analytics.timeline.days14")}</option>
            <option value={30}>{t("analytics.timeline.days30")}</option>
            <option value={90}>{t("analytics.timeline.days90")}</option>
          </select>
        </div>
      </div>

      {data && (
        <div className="flex flex-wrap gap-3 text-xs text-muted-foreground tabular-nums">
          <span>
            {t("analytics.timeline.summaryActive").replace(
              "{count}",
              String(data.summary.active_days),
            )}
          </span>
          <span>·</span>
          <span>
            {t("analytics.timeline.summaryNew").replace(
              "{count}",
              String(data.summary.total_new_concepts),
            )}
          </span>
          <span>·</span>
          <span>
            {t("analytics.timeline.summaryReviewed").replace(
              "{count}",
              String(data.summary.total_reviewed_concepts),
            )}
          </span>
        </div>
      )}

      {loading ? (
        <div className="h-24 rounded-xl bg-muted/40 animate-pulse" />
      ) : activeDaysList.length === 0 ? (
        <p className="py-6 text-center text-xs text-muted-foreground">
          {t("analytics.timeline.empty")}
        </p>
      ) : (
        <ul className="space-y-2">
          {activeDaysList.map((day) => {
            const expanded = expandedDates.has(day.date);
            const acc =
              day.practice_total > 0
                ? Math.round((day.practice_correct / day.practice_total) * 100)
                : 0;
            return (
              <li
                key={day.date}
                className="rounded-xl border border-border/70 bg-muted/15 overflow-hidden"
              >
                <button
                  type="button"
                  onClick={() => toggleDate(day.date)}
                  className="w-full px-3.5 py-2.5 flex items-center justify-between gap-3 text-left hover:bg-muted/30 transition-colors"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    {expanded ? (
                      <ChevronDown className="size-3.5 text-muted-foreground shrink-0" />
                    ) : (
                      <ChevronRight className="size-3.5 text-muted-foreground shrink-0" />
                    )}
                    <span className="text-xs font-semibold tabular-nums text-foreground">
                      {day.date}
                    </span>
                    <span className="rounded-full bg-emerald-100 dark:bg-emerald-900/30 px-2 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
                      {t("analytics.timeline.newBadge").replace(
                        "{count}",
                        String(day.new_concepts_count),
                      )}
                    </span>
                    <span className="rounded-full bg-brand/10 px-2 py-0.5 text-[10px] font-medium text-brand">
                      {t("analytics.timeline.reviewedBadge").replace(
                        "{count}",
                        String(day.reviewed_concepts_count),
                      )}
                    </span>
                  </div>
                  <span className="text-[11px] text-muted-foreground tabular-nums shrink-0">
                    {day.practice_correct}/{day.practice_total} ({acc}%)
                  </span>
                </button>

                {expanded && (
                  <div className="border-t border-border/60 px-4 py-3 grid gap-3 sm:grid-cols-2 text-xs">
                    <div>
                      <h4 className="text-[11px] font-medium text-emerald-700 dark:text-emerald-400 mb-1.5">
                        {t("analytics.timeline.newHeading")} ({day.new_concepts_count})
                      </h4>
                      {day.new_concepts.length === 0 ? (
                        <p className="text-[11px] text-muted-foreground">—</p>
                      ) : (
                        <ul className="space-y-1">
                          {day.new_concepts.map((c, idx) => (
                            <li
                              key={`${c.course_id}-${c.concept_name}-${idx}`}
                              className="flex items-center justify-between gap-2 rounded-lg bg-background px-2.5 py-1"
                            >
                              <span className="truncate font-medium text-foreground">
                                {c.concept_name}
                              </span>
                              <span className="text-[10px] text-muted-foreground shrink-0 tabular-nums">
                                {c.correct}/{c.attempts}
                                {c.due_date ? ` · ${c.due_date}` : ""}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div>
                      <h4 className="text-[11px] font-medium text-brand mb-1.5">
                        {t("analytics.timeline.reviewedHeading")} ({day.reviewed_concepts_count})
                      </h4>
                      {day.reviewed_concepts.length === 0 ? (
                        <p className="text-[11px] text-muted-foreground">—</p>
                      ) : (
                        <ul className="space-y-1">
                          {day.reviewed_concepts.map((c, idx) => (
                            <li
                              key={`${c.course_id}-${c.concept_name}-${idx}`}
                              className="flex items-center justify-between gap-2 rounded-lg bg-background px-2.5 py-1"
                            >
                              <span className="truncate font-medium text-foreground">
                                {c.concept_name}
                              </span>
                              <span className="text-[10px] text-muted-foreground shrink-0 tabular-nums">
                                {c.correct}/{c.attempts}
                                {c.stability_days != null ? ` · S=${c.stability_days}d` : ""}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
