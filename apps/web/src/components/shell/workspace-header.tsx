"use client";

import { useState, useCallback } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ArrowLeft, BarChart3, BookOpen, ClipboardCheck, Database, GitBranch, Globe, Home, Lock, LogOut, RefreshCw, Search, Settings, Users } from "lucide-react";
import { toast } from "sonner";
import { NotificationBell } from "./notification-bell";
import { TaskCenterButton } from "./task-center-button";
import { ModeSelector } from "@/components/course/mode-selector";
import { Button } from "@/components/ui/button";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";
import { syncCourse, updateCourse, type CourseVisibility } from "@/lib/api";
import { useCourseStore } from "@/store/course";
import { useWorkspaceStore } from "@/store/workspace";


interface WorkspaceHeaderProps {
  courseName: string;
  courseId?: string;
}

export function WorkspaceHeader({
  courseName,
  courseId,
}: WorkspaceHeaderProps) {
  const t = useT();
  const tf = useTF();
  const { isAdmin = false, isGuest, exitGuestMode } = useAuthRole();
  const pathname = usePathname();
  const normalizedPath = pathname?.replace(/\/+$/, "") ?? "";
  const isCourseSubpage = Boolean(courseId && normalizedPath.startsWith(`/course/${courseId}/`));
  const backHref = isCourseSubpage ? `/course/${courseId}` : "/";
  const backLabel = isCourseSubpage ? t("nav.backToCourse") : t("nav.dashboard");

  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [savingVisibility, setSavingVisibility] = useState(false);
  const courses = useCourseStore((s) => s.courses);
  const activeCourse = useCourseStore((s) => s.activeCourse);
  const upsertCourse = useCourseStore((s) => s.upsertCourse);
  const fetchContentTree = useCourseStore((s) => s.fetchContentTree);
  const fetchIngestionJobs = useCourseStore((s) => s.fetchIngestionJobs);
  const cognitiveState = useWorkspaceStore((s) => s.cognitiveState);

  const currentCourse =
    (activeCourse?.id === courseId ? activeCourse : null) ??
    courses.find((c) => c.id === courseId) ??
    null;
  const isOwner = !isGuest && Boolean(currentCourse && currentCourse.is_owner !== false);
  const canEditCourse = isOwner;

  const currentVisibility: CourseVisibility =
    currentCourse?.visibility === "internal_public" || currentCourse?.visibility === "guest_public"
      ? currentCourse.visibility
      : currentCourse?.metadata?.guest_accessible
        ? "guest_public"
        : "private";

  const handleVisibilityChange = useCallback(
    async (nextVisibility: CourseVisibility) => {
      if (!courseId || savingVisibility || !canEditCourse || nextVisibility === currentVisibility) {
        return;
      }
      setSavingVisibility(true);
      try {
        const updated = await updateCourse(courseId, { visibility: nextVisibility });
        upsertCourse(updated);
        toast.success(
          nextVisibility === "guest_public"
            ? t("visibility.savedGuestPublic")
            : nextVisibility === "internal_public"
              ? t("visibility.savedInternalPublic")
              : t("visibility.savedPrivate"),
        );
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("visibility.updateFailed"));
      } finally {
        setSavingVisibility(false);
      }
    },
    [canEditCourse, courseId, currentVisibility, savingVisibility, t, upsertCourse],
  );

  const handleSync = useCallback(async () => {
    if (!courseId || syncing) return;
    setSyncing(true);
    setSyncMessage(null);
    try {
      const result = await syncCourse(courseId);
      const parts: string[] = [];
      if (result.new_files > 0) parts.push(tf("course.syncNew", { count: result.new_files }));
      if (result.updated_files > 0) parts.push(tf("course.syncUpdated", { count: result.updated_files }));
      if (result.unchanged_files > 0) parts.push(tf("course.syncUnchanged", { count: result.unchanged_files }));
      setSyncMessage(parts.length > 0 ? parts.join(", ") : t("course.syncUpToDate"));

      // Refresh content tree and jobs
      void fetchContentTree(courseId);
      void fetchIngestionJobs(courseId);

      // Clear message after 4 seconds
      setTimeout(() => setSyncMessage(null), 4000);
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("course.syncFailed");
      setSyncMessage(msg);
      setTimeout(() => setSyncMessage(null), 5000);
    } finally {
      setSyncing(false);
    }
  }, [courseId, syncing, fetchContentTree, fetchIngestionJobs, t, tf]);

  return (
    <header
      role="banner"
      aria-label={t("a11y.workspaceHeader")}
      className="flex h-12 shrink-0 items-center gap-2 border-b border-border/60 px-4 glass"
    >
      <div className="flex items-center gap-2 min-w-0">
        <Button
          variant="ghost"
          size="icon-xs"
          asChild
          className="shrink-0 text-muted-foreground hover:text-foreground rounded-lg"
          title={backLabel}
        >
          <Link href={backHref} aria-label={backLabel}>
            <ArrowLeft className="size-4" />
          </Link>
        </Button>

        {isCourseSubpage && courseId ? (
          <Link
            href={`/course/${courseId}`}
            className="truncate text-sm font-semibold text-foreground hover:text-brand transition-colors"
            title={t("nav.backToCourse")}
          >
            {courseName}
          </Link>
        ) : (
          <span className="truncate text-sm font-semibold text-foreground">
            {courseName}
          </span>
        )}

        {courseId && canEditCourse && (
          <Button
            variant="ghost"
            size="icon-xs"
            className="shrink-0 text-muted-foreground hover:text-foreground rounded-lg"
            title={syncing ? t("course.syncingWebSources") : t("course.syncWebSources")}
            aria-label={syncing ? t("course.syncingWebSources") : t("course.syncWebSources")}
            onClick={handleSync}
            disabled={syncing}
          >
            <RefreshCw className={`size-3.5 ${syncing ? "animate-spin" : ""}`} />
          </Button>
        )}

        {courseId && canEditCourse && currentCourse && (
          <label
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
              currentVisibility === "guest_public"
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                : currentVisibility === "internal_public"
                  ? "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300"
                  : "border-border bg-background text-muted-foreground"
            }`}
            title={t("visibility.selectorTooltip")}
          >
            {currentVisibility === "guest_public" ? (
              <Globe className="size-3 shrink-0" />
            ) : currentVisibility === "internal_public" ? (
              <Users className="size-3 shrink-0" />
            ) : (
              <Lock className="size-3 shrink-0" />
            )}
            <select
              aria-label={t("visibility.selectorLabel")}
              disabled={savingVisibility}
              value={currentVisibility}
              onChange={(e) => void handleVisibilityChange(e.target.value as CourseVisibility)}
              className="bg-transparent text-[11px] font-medium outline-none cursor-pointer"
            >
              <option value="private">{t("visibility.private")}</option>
              <option value="internal_public">{t("visibility.internalPublic")}</option>
              {isAdmin && <option value="guest_public">{t("visibility.guestPublic")}</option>}
            </select>
          </label>
        )}

        {courseId && !isGuest && currentCourse && !canEditCourse && (
          <span
            className="inline-flex items-center gap-1 rounded-full border border-sky-500/30 bg-sky-500/10 px-2.5 py-0.5 text-[11px] font-medium text-sky-700 dark:text-sky-300"
            title={t("visibility.publicCourseReadonlyTooltip")}
          >
            <Globe className="size-3 shrink-0" />
            <span>
              {currentCourse.owner_name
                ? tf("visibility.publicByAuthor", { author: currentCourse.owner_name })
                : t("visibility.publicCourseBadge")}
            </span>
          </span>
        )}

        {syncMessage && (
          <span role="status" aria-live="polite" className="text-[11px] text-muted-foreground truncate max-w-[200px] animate-fade-in">
            {syncMessage}
          </span>
        )}
      </div>

      <div className="ml-auto flex items-center gap-1">
        {/* Cognitive state badge */}
        {!isGuest && cognitiveState && (
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium transition-colors ${
              cognitiveState.level === "high"
                ? "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400"
                : cognitiveState.level === "medium"
                  ? "bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400"
                  : "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400"
            }`}
            title={tf("course.cognitiveLoadTooltip", { percent: Math.round(cognitiveState.score * 100) })}
          >
            <span className="size-1.5 rounded-full bg-current" />
            {cognitiveState.level === "high"
              ? t("course.cognitiveOverloaded")
              : cognitiveState.level === "medium"
                ? t("course.cognitiveModerate")
                : t("course.cognitiveFocused")}
          </span>
        )}

        {/* Learning mode selector (owner only) */}
        {canEditCourse && <ModeSelector />}

        {!isGuest && (
          <Button
            variant="ghost"
            size="icon-xs"
            className="text-muted-foreground hover:text-foreground rounded-lg"
            title={t("nav.searchShortcut")}
            aria-label={t("a11y.search")}
            onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true }))}
          >
            <Search className="size-3.5" />
          </Button>
        )}

        {!isGuest && <NotificationBell />}

        {isCourseSubpage && (
          <Button
            variant="ghost"
            size="icon-xs"
            asChild
            className="text-muted-foreground hover:text-foreground rounded-lg"
            title={t("nav.dashboard")}
          >
            <Link href="/" aria-label={t("nav.dashboard")}>
              <Home className="size-3.5" />
            </Link>
          </Button>
        )}

        {courseId && (
          <>
            <Link
              href={`/course/${courseId}/notes`}
              className="p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
              title={t("course.notes")}
              aria-label={t("course.notes")}
            >
              <BookOpen className="size-4" />
            </Link>
            <Link
              href={`/course/${courseId}/bank`}
              className="p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
              title={t("nav.questionBank")}
              aria-label={t("nav.questionBank")}
            >
              <Database className="size-4" />
            </Link>
            <Link
              href={`/course/${courseId}/exam`}
              className="p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
              title={t("nav.mockExam")}
              aria-label={t("nav.mockExam")}
            >
              <ClipboardCheck className="size-4" />
            </Link>
            <Link
              href={`/course/${courseId}/graph`}
              className="p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
              title={t("nav.knowledgeGraph")}
              aria-label={t("nav.knowledgeGraph")}
            >
              <GitBranch className="size-4" />
            </Link>
            {!isGuest && (
              <Link
                href={`/course/${courseId}/profile`}
                className="p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
                title={t("nav.analytics")}
                aria-label={t("nav.analytics")}
              >
                <BarChart3 className="size-4" />
              </Link>
            )}
          </>
        )}

        {isGuest ? (
          <button
            type="button"
            onClick={exitGuestMode}
            className="ml-1 inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] font-medium text-amber-800 dark:text-amber-200 hover:bg-amber-500/20 transition-colors"
            title={t("guest.exitMode")}
          >
            <LogOut className="size-3" />
            <span>{t("guest.exitMode")}</span>
          </button>
        ) : (
          <>
            <TaskCenterButton variant="icon" />
            <Button
              variant="ghost"
              size="icon-xs"
              asChild
              className="text-muted-foreground hover:text-foreground rounded-lg"
              title={t("nav.settings")}
            >
              <Link href="/settings" aria-label={t("nav.settings")}>
                <Settings className="size-3.5" />
              </Link>
            </Button>
          </>
        )}
      </div>
    </header>
  );
}
