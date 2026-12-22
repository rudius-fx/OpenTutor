"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useParams } from "next/navigation";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useCourseStore } from "@/store/course";
import { WorkspaceHeader } from "@/components/shell/workspace-header";
import { ChatFab } from "@/components/chat/chat-fab";
import { ChatDrawer } from "@/components/chat/chat-drawer";
import { getCourse, getHealthStatus, type Course, type HealthStatus } from "@/lib/api";
import { ttlCache } from "@/lib/cache";

export interface CourseSubpageShellContext {
  courseId: string;
  course: Course | null;
  aiActionsEnabled: boolean;
  isGuest: boolean;
  isOwner: boolean;
  canEditCourse: boolean;
  isAdmin: boolean;
}

interface CourseSubpageShellProps {
  fallbackTitle: string;
  mainClassName?: string;
  logTag?: string;
  children: (ctx: CourseSubpageShellContext) => ReactNode;
}

export function CourseSubpageShell({
  fallbackTitle,
  mainClassName = "flex-1 max-w-5xl mx-auto w-full px-4 py-6",
  logTag = "CourseSubpage",
  children,
}: CourseSubpageShellProps) {
  const params = useParams();
  const courseId = params.id as string;
  const { isAdmin = false, isGuest, aiAvailable } = useAuthRole();
  const [chatOpen, setChatOpen] = useState(false);
  const [health, setHealth] = useState<HealthStatus | null>(
    () => ttlCache.get<HealthStatus>("course:health") ?? null,
  );
  const fallbackFetchedRef = useRef<string | null>(null);

  const { activeCourse, courses, loading, fetchCourses, setActiveCourse, upsertCourse } =
    useCourseStore();

  useEffect(() => {
    if (courses.length === 0) void fetchCourses();
  }, [courses.length, fetchCourses]);

  useEffect(() => {
    const matched = courses.find((c) => c.id === courseId);
    if (matched) setActiveCourse(matched);
  }, [courseId, courses, setActiveCourse]);

  // 严格校验 activeCourse.id === courseId，防止跨课导航时短暂串用上一门课对象
  const course =
    (activeCourse?.id === courseId ? activeCourse : null) ??
    courses.find((c) => c.id === courseId) ??
    null;

  useEffect(() => {
    if (course || loading || !courseId || fallbackFetchedRef.current === courseId) return;
    fallbackFetchedRef.current = courseId;
    let cancelled = false;
    getCourse(courseId)
      .then((fetched) => {
        if (cancelled) return;
        upsertCourse(fetched);
        setActiveCourse(fetched);
      })
      .catch(() => {
        // 404 or network failure handled by subpage requests
      });
    return () => {
      cancelled = true;
    };
  }, [course, courseId, loading, setActiveCourse, upsertCourse]);

  useEffect(() => {
    let cancelled = false;
    getHealthStatus()
      .then((data) => {
        if (cancelled) return;
        ttlCache.set("course:health", data, 30_000);
        setHealth(data);
      })
      .catch((error) => {
        if (!cancelled) {
          console.error(`[${logTag}] health check failed:`, error);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [logTag]);

  const isOwner = !isGuest && Boolean(course && course.is_owner !== false);
  const canEditCourse = isOwner;

  const healthReady =
    health?.llm_status !== "mock_fallback" &&
    health?.llm_status !== "configuration_required";
  const aiActionsEnabled = !isGuest && (aiAvailable ?? healthReady);

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <WorkspaceHeader courseName={course?.name || fallbackTitle} courseId={courseId} />
      <main className={mainClassName}>
        {children({ courseId, course, aiActionsEnabled, isGuest, isOwner, canEditCourse, isAdmin })}
      </main>
      {!isGuest && (
        <>
          <ChatFab open={chatOpen} onToggle={() => setChatOpen((prev) => !prev)} />
          <ChatDrawer courseId={courseId} open={chatOpen} aiActionsEnabled={aiActionsEnabled} />
        </>
      )}
    </div>
  );
}
