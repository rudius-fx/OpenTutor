"use client";

import { useEffect, useRef, useState } from "react";
import { EMPTY_CONTENT_TREE, useCourseStore } from "@/store/course";
import { getCourse, getHealthStatus, type HealthStatus } from "@/lib/api";
import { ttlCache } from "@/lib/cache";
import { incrementSessionCount } from "@/lib/block-system/feature-unlock";
import { recordSessionVisit } from "@/lib/learner-persona";
import { useAuthRole } from "@/hooks/use-auth-role";

export function useCourseData(courseId: string) {
  const { isAdmin = false, isGuest, roleReady = true, aiAvailable } = useAuthRole();
  const [health, setHealth] = useState<HealthStatus | null>(
    () => ttlCache.get<HealthStatus>("course:health") ?? null,
  );
  const [fallbackDoneId, setFallbackDoneId] = useState<string | null>(null);
  const fetchedListRef = useRef(false);

  // Use granular selectors to avoid re-rendering on every store change
  const activeCourse = useCourseStore((s) => s.activeCourse);
  const courses = useCourseStore((s) => s.courses);
  const loading = useCourseStore((s) => s.loading);
  const contentTree = useCourseStore((s) => s.contentTrees[courseId] ?? EMPTY_CONTENT_TREE);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);
  const setActiveCourse = useCourseStore((s) => s.setActiveCourse);
  const upsertCourse = useCourseStore((s) => s.upsertCourse);
  const fetchContentTree = useCourseStore((s) => s.fetchContentTree);
  const fetchIngestionJobs = useCourseStore((s) => s.fetchIngestionJobs);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    if (courses.length === 0 && !fetchedListRef.current) {
      fetchedListRef.current = true;
      void fetchCourses();
    }
  }, [courses.length, fetchCourses, isGuest, roleReady]);

  // 严格校验 activeCourse.id === courseId，避免跨课导航短暂串课
  const course =
    (activeCourse?.id === courseId ? activeCourse : null) ??
    courses.find((item) => item.id === courseId) ??
    null;

  useEffect(() => {
    const matched = courses.find((c) => c.id === courseId);
    if (matched) setActiveCourse(matched);
  }, [courseId, courses, setActiveCourse]);

  // 列表加载完毕但仍未命中（如直达 URL）时兜底请求单门课程详情
  useEffect(() => {
    if (!roleReady || isGuest || course !== null || loading || fallbackDoneId === courseId) return;
    let cancelled = false;
    getCourse(courseId)
      .then((fetched) => {
        if (cancelled) return;
        upsertCourse(fetched);
        setActiveCourse(fetched);
      })
      .catch(() => {
        // 404 or unauthorized handled cleanly by view
      })
      .finally(() => {
        if (!cancelled) setFallbackDoneId(courseId);
      });
    return () => {
      cancelled = true;
    };
  }, [course, courseId, fallbackDoneId, isGuest, loading, roleReady, setActiveCourse, upsertCourse]);

  const isOwner = !isGuest && Boolean(course && course.is_owner !== false);
  const canEditCourse = isOwner;

  useEffect(() => {
    if (!roleReady || isGuest || course === null) return;
    void fetchContentTree(courseId);
  }, [course, courseId, fetchContentTree, isGuest, roleReady]);

  useEffect(() => {
    if (roleReady && course !== null && canEditCourse) {
      void fetchIngestionJobs(courseId);
    }
  }, [canEditCourse, course, courseId, fetchIngestionJobs, roleReady]);

  useEffect(() => {
    getHealthStatus()
      .then((data) => {
        ttlCache.set("course:health", data, 30_000);
        setHealth(data);
      })
      .catch((e) => console.error("[Course] health check failed:", e));
  }, []);

  useEffect(() => {
    incrementSessionCount(courseId);
    recordSessionVisit();
  }, [courseId]);

  const healthReady =
    health?.llm_status !== "mock_fallback" &&
    health?.llm_status !== "configuration_required";
  const aiActionsEnabled = !isGuest && (aiAvailable ?? healthReady);

  const courseResolved = course !== null || (!loading && fallbackDoneId === courseId);

  return {
    health,
    course,
    courses,
    contentTree,
    loading,
    courseResolved,
    aiActionsEnabled,
    isAdmin,
    isGuest,
    isOwner,
    canEditCourse,
  };
}
