"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";
import { useCourseStore } from "@/store/course";
import { useUiOverlayStore } from "@/store/ui-overlay";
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

function CourseSubpageNotFound() {
  const t = useT();
  return (
    <main
      data-testid="course-not-found"
      className="flex-1 flex items-center justify-center p-6"
    >
      <div className="w-full max-w-md rounded-2xl border border-border bg-card p-6 text-center space-y-4">
        <h1 className="text-lg font-semibold text-foreground">{t("course.notFoundTitle")}</h1>
        <p className="text-sm text-muted-foreground">{t("course.notFoundDesc")}</p>
        <div className="pt-1">
          <Link
            href="/"
            className="inline-flex items-center justify-center rounded-full bg-brand px-4 py-2 text-sm font-medium text-brand-foreground hover:opacity-90 transition-opacity"
          >
            {t("course.backToHome")}
          </Link>
        </div>
      </div>
    </main>
  );
}

export function CourseSubpageShell({
  fallbackTitle,
  mainClassName = "flex-1 max-w-5xl mx-auto w-full min-w-0 px-4 pt-6 pb-24",
  logTag = "CourseSubpage",
  children,
}: CourseSubpageShellProps) {
  const params = useParams();
  const router = useRouter();
  const courseId = params.id as string;
  const { isAdmin = false, isGuest, roleReady = true, aiAvailable } = useAuthRole();
  const [chatOpen, setChatOpen] = useState(false);
  const [fallbackDoneId, setFallbackDoneId] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthStatus | null>(
    () => ttlCache.get<HealthStatus>("course:health") ?? null,
  );
  const fallbackFetchedRef = useRef<string | null>(null);

  const activeCourse = useCourseStore((s) => s.activeCourse);
  const courses = useCourseStore((s) => s.courses);
  const loading = useCourseStore((s) => s.loading);
  const fetchCourses = useCourseStore((s) => s.fetchCourses);
  const setActiveCourse = useCourseStore((s) => s.setActiveCourse);
  const upsertCourse = useCourseStore((s) => s.upsertCourse);
  const drawerOpenCount = useUiOverlayStore((s) => s.drawerOpenCount);
  const batchDockVisible = useUiOverlayStore((s) => s.batchDockVisible);

  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    if (courses.length === 0) void fetchCourses();
  }, [courses.length, fetchCourses, isGuest, roleReady]);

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
    if (!roleReady || isGuest) return;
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
        // 404 or network failure handled cleanly by empty state
      })
      .finally(() => {
        if (!cancelled) setFallbackDoneId(courseId);
      });
    return () => {
      cancelled = true;
    };
  }, [course, courseId, isGuest, loading, roleReady, setActiveCourse, upsertCourse]);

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

  const isNotFound = course === null && !loading && fallbackDoneId === courseId;

  if (!roleReady || isGuest) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center text-sm text-muted-foreground">
        {fallbackTitle}
      </div>
    );
  }

  return (
    <div className="min-h-screen max-w-full overflow-x-hidden bg-background flex flex-col">
      <WorkspaceHeader courseName={course?.name || fallbackTitle} courseId={courseId} />
      {isNotFound ? (
        <CourseSubpageNotFound />
      ) : (
        <main className={`${mainClassName} pb-24`}>
          {children({ courseId, course, aiActionsEnabled, isGuest, isOwner, canEditCourse, isAdmin })}
        </main>
      )}
      {!isGuest && !isNotFound && (
        <>
          {drawerOpenCount === 0 && (
            <ChatFab
              open={chatOpen}
              onToggle={() => setChatOpen((prev) => !prev)}
              className={batchDockVisible ? "bottom-24" : undefined}
            />
          )}
          <ChatDrawer
            courseId={courseId}
            open={chatOpen}
            onOpenChange={setChatOpen}
            aiActionsEnabled={aiActionsEnabled}
          />
        </>
      )}
    </div>
  );
}
