"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { hasLostSession } from "@/lib/auth-session";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useCourseStore } from "@/store/course";
import {
  getHealthStatus,
  getCourseProgress,
  getKnowledgeGraph,
  getReviewSession,
  getFeatureFlags,
  approveAgentTask,
  rejectAgentTask,
  logAgentDecision,
  markTaskNotificationsRead,
  listNotifications,
  getLearningOverview,
  getWeeklyReport,
  type HealthStatus,
  type AppNotification,
  type LearningOverview,
  type WeeklyReport,
  listStudyGoals,
  listProblemSets,
  type StudyGoal,
  type ProblemSetSummary,
} from "@/lib/api";
import { fetchRecentAgentTasks } from "@/lib/agent-tasks-dedup";
import { ttlCache } from "@/lib/cache";
import { syncCourseSpaceLayout } from "@/lib/block-system/layout-sync";
import { useT, useTF } from "@/lib/i18n-context";
import { buildLayoutFromMode } from "@/lib/block-system/templates";
import { initStudyNotifications } from "@/lib/study-notifications";
import {
  getCourseMode,
  isModeRecommendationSnoozed,
  snoozeModeRecommendation,
  notificationMatchesTask,
  normalizeConceptLabel,
  type ReviewSummary,
  type PendingTaskSummary,
  type KnowledgeDensitySummary,
  type ModeRecommendation,
} from "../_components/dashboard-utils";
import {
  buildGoalDeadlineSnapshots,
  evaluateModeSuggestion,
} from "../_components/mode-recommendations";

export interface UseDashboardDataOptions {
  /** 是否展开首页折叠的次级洞察面板（跨课知识密度/周报/掌握度概览按需懒加载）。 */
  showAnalytics?: boolean;
}

export function useDashboardData(options: UseDashboardDataOptions = {}) {
  const showAnalytics = Boolean(options.showAnalytics);
  const router = useRouter();
  const { isAdmin = false, isGuest, roleReady = true, exitGuestMode } = useAuthRole();
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  const tfRef = useRef(tf);
  tRef.current = t;
  tfRef.current = tf;
  const courses = useCourseStore((s) => s.courses);
  const loading = useCourseStore((s) => s.loading);
  const error = useCourseStore((s) => s.error);

  const [health, setHealth] = useState<HealthStatus | null>(
    () => ttlCache.get<HealthStatus>("dash:health") ?? null,
  );
  const [reviewSummaries, setReviewSummaries] = useState<ReviewSummary[]>([]);
  const [notifications, setNotifications] = useState<AppNotification[]>([]);
  const [pendingTasks, setPendingTasks] = useState<PendingTaskSummary[]>([]);
  const [actingTasks, setActingTasks] = useState<Set<string>>(new Set());
  const [modeRecommendations, setModeRecommendations] = useState<ModeRecommendation[]>([]);
  const [actingModeCourses, setActingModeCourses] = useState<Set<string>>(new Set());
  const [upcomingDeadlines, setUpcomingDeadlines] = useState<Array<StudyGoal & { courseName: string }>>([]);
  const [dailyDigest, setDailyDigest] = useState<AppNotification | null>(null);
  const [knowledgeDensity, setKnowledgeDensity] = useState<KnowledgeDensitySummary | null>(null);
  const [weeklyReport, setWeeklyReport] = useState<WeeklyReport | null>(null);
  const [masteryOverview, setMasteryOverview] = useState<LearningOverview | null>(null);
  const [featuredSets, setFeaturedSets] = useState<ProblemSetSummary[]>([]);
  const [featuredSetsLoading, setFeaturedSetsLoading] = useState(false);

  const totalActiveGoals = courses.reduce((sum, c) => sum + (c.active_goal_count ?? 0), 0);
  const totalPendingApprovals = courses.reduce((sum, c) => sum + (c.pending_approval_count ?? 0), 0);
  const totalRunningTasks = courses.reduce((sum, c) => sum + (c.pending_task_count ?? 0), 0);
  const totalUrgentReviews = reviewSummaries.reduce((s, r) => s + r.overdueCount + r.urgentCount, 0);

  // Route new users to setup after a *successful* initial course fetch.
  const [fetchTriggered, setFetchTriggered] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (!fetchTriggered || loading || error) return;
    // A failed fetch (401 in particular) means "we do not know what is there",
    // not "there is nothing". apiFetch has already sent the browser to /login;
    // also navigating to /setup here makes two pages fight over the tab.
    if (hasLostSession()) return;

    // If courses exist, mark onboarded and stay on the dashboard. There used to
    // be a redirect to the course page when exactly one course existed, which
    // made Home unreachable for single-course accounts (upstream 9f436a7).
    if (courses.length > 0) {
      try { window.localStorage.setItem("opentutor_onboarded", "true"); } catch { /* quota */ }
      return;
    }

    // 无课程时直接停留在首页，由统一入口进入 /new，不再强制跳转多步 /setup 向导。
  }, [router, courses, loading, error, fetchTriggered]);

  // Load courses and health + init study notifications (strictly gated on non-guest role)
  useEffect(() => {
    const refreshHealth = () =>
      getHealthStatus()
        .then((d) => { ttlCache.set("dash:health", d, 30_000); setHealth(d); })
        .catch((e) => console.error("[Dashboard] health check failed:", e));
    refreshHealth();
    const id = setInterval(refreshHealth, 30_000);
    if (!roleReady || isGuest) {
      return () => { clearInterval(id); };
    }
    useCourseStore.getState().fetchCourses().then(() => setFetchTriggered(true));
    const cleanupNotif = initStudyNotifications();
    return () => { clearInterval(id); cleanupNotif(); };
  }, [isGuest, roleReady]);

  // P9: 未建课的轻度登录用户拉取工坊精选/可发现题集（免建课立即开刷）
  useEffect(() => {
    if (!roleReady || isGuest || loading || courses.length > 0) return;
    let cancelled = false;
    setFeaturedSetsLoading(true);
    listProblemSets({ scope: "discover", limit: 6 })
      .then((res) => {
        if (!cancelled) setFeaturedSets(res.items ?? []);
      })
      .catch(() => {
        if (!cancelled) setFeaturedSets([]);
      })
      .finally(() => {
        if (!cancelled) setFeaturedSetsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [courses.length, isGuest, loading, roleReady]);

  // Fetch cross-course review summaries
  useEffect(() => {
    if (!roleReady || isGuest || courses.length === 0) return;
    let cancelled = false;
    const fetchReviews = async () => {
      // A disabled LECTOR is not a failure: ask the flags first, so the
      // dashboard does not fire one review request per course just to collect
      // 501s (upstream fe600d9 / 300dec1).
      const flags = await getFeatureFlags();
      if (cancelled) return;
      if (!flags.lector) {
        setReviewSummaries([]);
        return;
      }
      const results = await Promise.allSettled(
        courses.map(async (course) => {
          const session = await getReviewSession(course.id, 50);
          const items = session?.items ?? [];
          const overdue = items.filter((i) => i.urgency === "overdue").length;
          const urgent = items.filter((i) => i.urgency === "urgent").length;
          if (overdue > 0 || urgent > 0) {
            return { courseId: course.id, courseName: course.name, overdueCount: overdue, urgentCount: urgent, totalCount: items.length } as ReviewSummary;
          }
          return null;
        }),
      );
      if (cancelled) return;
      const summaries = results
        .filter((r): r is PromiseFulfilledResult<ReviewSummary | null> => r.status === "fulfilled")
        .map((r) => r.value)
        .filter((s): s is ReviewSummary => s !== null);
      summaries.sort((a, b) => b.overdueCount - a.overdueCount);
      setReviewSummaries(summaries);
    };
    fetchReviews();
    return () => { cancelled = true; };
  }, [courses, isGuest, roleReady]);

  // Fetch notifications (agent insights) + daily digest
  useEffect(() => {
    if (!roleReady || isGuest) return;
    listNotifications({ unreadOnly: false, limit: 20 })
      .then((res) => {
        const all = res?.notifications ?? [];
        setNotifications(all.filter((n) => !n.read).slice(0, 5));
        const digest = all.find((n) => n.category === "daily_brief");
        if (digest) setDailyDigest(digest);
      })
      .catch((e) => console.error("[Dashboard] notifications fetch failed:", e));
  }, [isGuest, roleReady]);

  // Fetch pending approval tasks（单次 O(1) 请求拉取当前用户全部任务，按课程 ID 关联名称）
  useEffect(() => {
    if (!roleReady || isGuest || courses.length === 0) {
      setPendingTasks([]);
      return;
    }
    let cancelled = false;
    const courseNameById = new Map(courses.map((c) => [c.id, c.name]));
    const fetchPendingTasks = async () => {
      try {
        const tasks = await fetchRecentAgentTasks();
        if (cancelled) return;
        const pending: PendingTaskSummary[] = tasks
          .filter((task) => task.status === "pending_approval")
          .map((task) => ({
            ...task,
            courseName: (task.course_id ? courseNameById.get(task.course_id) : undefined) ?? "",
          }));
        pending.sort((a, b) => new Date(b.created_at ?? 0).getTime() - new Date(a.created_at ?? 0).getTime());
        setPendingTasks(pending.slice(0, 8));
      } catch (e) {
        console.warn("[Dashboard] tasks fetch failed:", e);
      }
    };
    void fetchPendingTasks();
    return () => { cancelled = true; };
  }, [courses, isGuest, roleReady]);

  // Cross-course knowledge density（仅在用户展开首页次级分析面板时按需加载，避免首屏 N 次图谱请求）
  useEffect(() => {
    if (!showAnalytics || !roleReady || isGuest || courses.length < 2) {
      if (!roleReady || isGuest || courses.length < 2) {
        setKnowledgeDensity(null);
      }
      return;
    }
    let cancelled = false;
    const fetchDensity = async () => {
      const conceptFreq = new Map<string, { count: number; display: string }>();
      // 最多抽样最近 8 门课程构建跨课知识关联，避免课程数较多时触发大量串行图谱请求
      for (const course of courses.slice(0, 8)) {
        if (cancelled) return;
        try {
          const graph = await getKnowledgeGraph(course.id);
          const seenInCourse = new Set<string>();
          for (const node of graph.nodes ?? []) {
            const normalized = normalizeConceptLabel(node.label ?? "");
            if (!normalized || seenInCourse.has(normalized)) continue;
            seenInCourse.add(normalized);
            const prev = conceptFreq.get(normalized);
            conceptFreq.set(normalized, { count: (prev?.count ?? 0) + 1, display: prev?.display ?? node.label });
          }
        } catch (e) { console.warn("[Dashboard] knowledge graph failed for course %s:", course.id, e); }
      }
      const allConcepts = [...conceptFreq.values()];
      const shared = allConcepts.filter((v) => v.count >= 2);
      const topShared = [...shared].sort((a, b) => b.count - a.count).slice(0, 6).map((v) => v.display);
      const totalConcepts = allConcepts.length;
      const sharedConcepts = shared.length;
      const densityPct = totalConcepts > 0 ? Math.round((sharedConcepts / totalConcepts) * 100) : 0;
      if (!cancelled) setKnowledgeDensity({ totalConcepts, sharedConcepts, densityPct, topSharedConcepts: topShared });
    };
    void fetchDensity();
    return () => { cancelled = true; };
  }, [courses, isGuest, roleReady, showAnalytics]);

  // Goal-driven dashboard data（O(1) 单次拉取全部 active goals + 低并发拉取进度，且不因语言初始化重跑）
  useEffect(() => {
    if (!roleReady || isGuest || courses.length === 0) {
      setUpcomingDeadlines([]);
      setModeRecommendations([]);
      return;
    }
    let cancelled = false;
    const fetchGoalDrivenDashboardData = async () => {
      const deadlineItems: Array<StudyGoal & { courseName: string }> = [];
      const next: ModeRecommendation[] = [];

      let allGoals: StudyGoal[] = [];
      try {
        allGoals = await listStudyGoals(undefined, "active");
      } catch (e) {
        console.warn("[Dashboard] goals fetch failed:", e);
      }
      if (cancelled) return;

      const goalsByCourse = new Map<string, StudyGoal[]>();
      for (const goal of allGoals) {
        if (!goal.course_id) continue;
        const list = goalsByCourse.get(goal.course_id) ?? [];
        list.push(goal);
        goalsByCourse.set(goal.course_id, list);
      }

      // 受控低并发（最多 3 个并发）避免多门课程时瞬间打满限流桶
      const CONCURRENCY = 3;
      let cursor = 0;
      const worker = async () => {
        while (!cancelled) {
          const idx = cursor++;
          if (idx >= courses.length) return;
          const course = courses[idx];
          const goals = goalsByCourse.get(course.id) ?? [];
          const deadlines = buildGoalDeadlineSnapshots(goals);
          for (const deadline of deadlines) {
            if (deadline.daysLeft >= -1 && deadline.daysLeft <= 30) {
              deadlineItems.push({ ...deadline.goal, courseName: course.name });
            }
          }

          const currentMode = getCourseMode(course);
          if (!currentMode || course.is_owner === false) continue;
          const progress =
            currentMode === "course_following" || currentMode === "self_paced"
              ? await getCourseProgress(course.id).catch(() => null)
              : null;
          if (cancelled) return;
          const suggestion = evaluateModeSuggestion({
            currentMode,
            deadlines,
            progress,
            t: tRef.current,
            tf: tfRef.current,
          });
          if (!suggestion) continue;
          if (isModeRecommendationSnoozed(course.id, suggestion.recommendationKey)) continue;
          next.push({
            courseId: course.id,
            courseName: course.name,
            currentMode,
            ...suggestion,
          });
        }
      };
      await Promise.all(
        Array.from({ length: Math.min(CONCURRENCY, courses.length) }, () => worker()),
      );

      if (cancelled) return;
      deadlineItems.sort((a, b) => new Date(a.target_date!).getTime() - new Date(b.target_date!).getTime());
      setUpcomingDeadlines(deadlineItems.slice(0, 10));
      setModeRecommendations(next.slice(0, 6));
    };
    void fetchGoalDrivenDashboardData();
    return () => { cancelled = true; };
  }, [courses, isGuest, roleReady]);

  // Fetch weekly report and mastery overview（折叠面板展开时按需懒加载）
  useEffect(() => {
    if (!showAnalytics || !roleReady || isGuest || courses.length === 0) return;
    getWeeklyReport().then(setWeeklyReport).catch(() => undefined);
    getLearningOverview().then(setMasteryOverview).catch(() => undefined);
  }, [courses.length, isGuest, roleReady, showAnalytics]);

  // Action handlers
  const actOnTask = async (taskId: string, action: "approve" | "reject") => {
    setActingTasks((prev) => new Set(prev).add(taskId));
    try {
      if (action === "approve") await approveAgentTask(taskId);
      else await rejectAgentTask(taskId);
      await markTaskNotificationsRead(taskId).catch(() => undefined);
      setPendingTasks((prev) => prev.filter((task) => task.id !== taskId));
      setNotifications((prev) => prev.filter((notification) => !notificationMatchesTask(notification, taskId)));
    } catch (e) { console.warn("[Dashboard] task action failed:", e); } finally {
      setActingTasks((prev) => { const next = new Set(prev); next.delete(taskId); return next; });
    }
  };

  const applyModeRecommendation = async (item: ModeRecommendation) => {
    const targetCourse = courses.find((c) => c.id === item.courseId);
    if (targetCourse && targetCourse.is_owner === false) return;
    setActingModeCourses((prev) => new Set(prev).add(item.courseId));
    try {
      const layout = buildLayoutFromMode(item.suggestedMode);
      await syncCourseSpaceLayout(item.courseId, layout);
      await logAgentDecision({
        course_id: item.courseId, action: "apply_mode_recommendation",
        title: `${t("home.modeRecommendations.apply")} · ${item.courseName}`, reason: item.reason,
        decision_type: "mode_suggestion", source: "home_command_center", top_signal_type: "manual_override",
        metadata_json: { recommendation_key: item.recommendationKey, current_mode: item.currentMode, suggested_mode: item.suggestedMode, signals: item.signals },
      }).catch(() => undefined);
      setModeRecommendations((prev) => prev.filter((rec) => rec.courseId !== item.courseId));
    } catch (e) { console.warn("[Dashboard] mode recommendation apply failed:", e); } finally {
      setActingModeCourses((prev) => { const next = new Set(prev); next.delete(item.courseId); return next; });
    }
  };

  const dismissModeRecommendation = (item: ModeRecommendation) => {
    snoozeModeRecommendation(item.courseId, item.recommendationKey);
    void logAgentDecision({
      course_id: item.courseId, action: "snooze_mode_recommendation",
      title: `${t("home.modeRecommendations.snooze")} · ${item.courseName}`, reason: item.reason,
      decision_type: "mode_suggestion", source: "home_command_center", top_signal_type: "manual_override",
      metadata_json: { recommendation_key: item.recommendationKey, current_mode: item.currentMode, suggested_mode: item.suggestedMode, signals: item.signals },
    }).catch(() => undefined);
    setModeRecommendations((prev) =>
      prev.filter((rec) => !(rec.courseId === item.courseId && rec.recommendationKey === item.recommendationKey)),
    );
  };

  return {
    router, t, tf, isAdmin, isGuest, roleReady, exitGuestMode, courses, loading, error, health,
    featuredSets, featuredSetsLoading,
    reviewSummaries, notifications, pendingTasks, actingTasks,
    modeRecommendations, actingModeCourses, upcomingDeadlines,
    dailyDigest, knowledgeDensity, weeklyReport, masteryOverview,
    totalActiveGoals, totalPendingApprovals, totalRunningTasks, totalUrgentReviews,
    actOnTask, applyModeRecommendation, dismissModeRecommendation,
  };
}
