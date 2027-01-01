import { useEffect, useMemo, useState, useCallback } from "react";
import { EMPTY_CONTENT_TREE, useCourseStore } from "@/store/course";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useChatStore } from "@/store/chat";
import { useWorkspaceStore } from "@/store/workspace";
import {
  getFeatureFlags,
  getHealthStatus,
  listWrongAnswers,
  getReviewSession,
  type ChatAction,
  type HealthStatus,
  type WrongAnswer,
  type ReviewItem,
} from "@/lib/api";
import { ttlCache } from "@/lib/cache";
import { buildFocusTerms, findNodeById, findPathToNode } from "@/lib/content-tree";
import {
  matchesFocus,
  scoreWrongAnswerFocus,
  buildErrorPatternSummary,
  buildMasterySummary,
  buildErrorTrendSummary,
  recommendQuizDifficulty,
  modeHintFromDifficulty,
} from "./unit-utils";

export function useUnitData(courseId: string, nodeId: string) {
  const { isGuest, roleReady = true, aiAvailable } = useAuthRole();
  const courses = useCourseStore((s) => s.courses);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);
  const activeCourse = useCourseStore((s) => s.activeCourse);
  const setActiveCourse = useCourseStore((s) => s.setActiveCourse);
  const fetchContentTree = useCourseStore((s) => s.fetchContentTree);
  const contentTree = useCourseStore((s) => s.contentTrees[courseId] ?? EMPTY_CONTENT_TREE);
  const contentTreeLoaded = useCourseStore((s) => Object.prototype.hasOwnProperty.call(s.contentTrees, courseId));
  const setSelectedNodeId = useWorkspaceStore((s) => s.setSelectedNodeId);
  const [health, setHealth] = useState<HealthStatus | null>(
    () => ttlCache.get<HealthStatus>("course:health") ?? null,
  );
  const [wrongAnswers, setWrongAnswers] = useState<WrongAnswer[]>([]);
  const [trendBaseAnswers, setTrendBaseAnswers] = useState<WrongAnswer[]>([]);
  const [reviewItems, setReviewItems] = useState<ReviewItem[]>([]);
  // v0.14.0: LOOM 概念图谱已合并转正，不再受实验开关门控
  const loomEnabled = true;
  const [lectorEnabled, setLectorEnabled] = useState(false);
  const [loadedSignalsKey, setLoadedSignalsKey] = useState<string | null>(null);

  const healthReady =
    health?.llm_status !== "mock_fallback" &&
    health?.llm_status !== "configuration_required";
  const aiActionsEnabled = !isGuest && (aiAvailable ?? healthReady);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    if (courses.length === 0) void fetchCourses();
  }, [courses.length, fetchCourses, isGuest, roleReady]);

  useEffect(() => {
    const course = courses.find((c) => c.id === courseId);
    if (course) setActiveCourse(course);
  }, [courseId, courses, setActiveCourse]);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    if (!contentTreeLoaded) void fetchContentTree(courseId);
  }, [courseId, contentTreeLoaded, fetchContentTree, isGuest, roleReady]);

  useEffect(() => {
    setSelectedNodeId(nodeId);
  }, [nodeId, setSelectedNodeId]);

  useEffect(() => {
    let cancelled = false;
    getHealthStatus()
      .then((data) => {
        if (cancelled) return;
        ttlCache.set("course:health", data, 30_000);
        setHealth(data);
      })
      .catch((e) => {
        if (!cancelled) console.error("[Unit] health check failed:", e);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const course =
    (activeCourse?.id === courseId ? activeCourse : null) ??
    courses.find((c) => c.id === courseId) ??
    null;
  const canEditCourse = Boolean(course && course.is_owner !== false);
  const node = useMemo(() => findNodeById(contentTree, nodeId), [contentTree, nodeId]);
  const nodePath = useMemo(() => findPathToNode(contentTree, nodeId), [contentTree, nodeId]);
  const parentNode = nodePath.length > 1 ? nodePath[nodePath.length - 2] : null;
  const signalsKey = `${courseId}:${nodeId}`;
  const orderedSiblings = useMemo(
    () => (parentNode ? (parentNode.children ?? []) : contentTree),
    [parentNode, contentTree],
  );
  const currentSiblingIdx = useMemo(
    () => orderedSiblings.findIndex((item) => item.id === nodeId),
    [orderedSiblings, nodeId],
  );
  const prevNode = currentSiblingIdx > 0 ? orderedSiblings[currentSiblingIdx - 1] : null;
  const nextNode =
    currentSiblingIdx >= 0 && currentSiblingIdx < orderedSiblings.length - 1
      ? orderedSiblings[currentSiblingIdx + 1]
      : null;
  const siblingNodes = useMemo(
    () => orderedSiblings.filter((child) => child.id !== nodeId),
    [orderedSiblings, nodeId],
  );
  const focusTerms = useMemo(() => (node ? buildFocusTerms(node) : []), [node]);

  useEffect(() => {
    if (!roleReady || isGuest || !node) return;
    let cancelled = false;

    // v0.14.0: 严格按选中章节（含子章节）过滤本章错题，不再回退到全课程错题
    listWrongAnswers(courseId, { contentNodeId: nodeId, includeDescendants: true })
      .then((items) => {
        if (cancelled) return;
        if (!items || items.length === 0) {
          setTrendBaseAnswers([]);
          setWrongAnswers([]);
          return;
        }
        const sorted = [...items].sort(
          (a, b) => scoreWrongAnswerFocus(b, focusTerms) - scoreWrongAnswerFocus(a, focusTerms),
        );
        setTrendBaseAnswers(sorted);
        setWrongAnswers(sorted.slice(0, 12));
      })
      .catch((e) => {
        if (cancelled) return;
        console.error("[Unit] wrong answers fetch failed:", e);
        setWrongAnswers([]);
        setTrendBaseAnswers([]);
      });

    getFeatureFlags()
      .then((flags) => {
        if (cancelled) return null;
        setLectorEnabled(Boolean(flags?.lector));
        if (!flags?.lector) {
          setReviewItems([]);
          return null;
        }
        return getReviewSession(courseId, 30);
      })
      .then((session) => {
        if (cancelled || !session) return;
        const allItems = session?.items ?? [];
        const filtered = allItems.filter((item) => matchesFocus(item.concept_label, focusTerms));
        setReviewItems((filtered.length > 0 ? filtered : allItems).slice(0, 12));
      })
      .catch((e) => {
        if (cancelled) return;
        console.error("[Unit] review session fetch failed:", e);
        setReviewItems([]);
      })
      .finally(() => {
        if (!cancelled) setLoadedSignalsKey(signalsKey);
      });

    return () => {
      cancelled = true;
    };
  }, [courseId, focusTerms, isGuest, node, nodeId, roleReady, signalsKey]);

  const loadingSignals = Boolean(node) && loadedSignalsKey !== signalsKey;

  const handleAction = useCallback((action: ChatAction) => {
    if (action.action === "data_updated") {
      const section = action.value as string;
      if (section) {
        useWorkspaceStore
          .getState()
          .triggerRefresh(section as "notes" | "practice" | "analytics" | "plan");
      }
    }
  }, []);

  useEffect(() => {
    const unregister = useChatStore.getState().registerOnAction(handleAction);
    return unregister;
  }, [handleAction]);

  const errorPatterns = useMemo(() => buildErrorPatternSummary(wrongAnswers), [wrongAnswers]);
  const masterySummary = useMemo(() => buildMasterySummary(reviewItems), [reviewItems]);
  const errorTrend = useMemo(() => buildErrorTrendSummary(trendBaseAnswers), [trendBaseAnswers]);
  const difficultyRec = useMemo(
    () => recommendQuizDifficulty(masterySummary, errorTrend, trendBaseAnswers.length),
    [masterySummary, errorTrend, trendBaseAnswers.length],
  );
  const quizModeHint = useMemo(() => modeHintFromDifficulty(difficultyRec.level), [difficultyRec.level]);
  const urgentReviews = reviewItems.filter(
    (item) => item.urgency === "urgent" || item.urgency === "overdue",
  ).length;

  return {
    course,
    node,
    nodePath,
    parentNode,
    orderedSiblings,
    prevNode,
    nextNode,
    siblingNodes,
    focusTerms,
    wrongAnswers,
    reviewItems,
    loomEnabled,
    lectorEnabled,
    loadingSignals,
    aiActionsEnabled,
    canEditCourse,
    errorPatterns,
    masterySummary,
    errorTrend,
    difficultyRec,
    quizModeHint,
    urgentReviews,
  };
}
