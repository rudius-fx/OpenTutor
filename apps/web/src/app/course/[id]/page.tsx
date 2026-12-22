"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useWorkspaceStore } from "@/store/workspace";
import { useCourseStore } from "@/store/course";
import { WorkspaceHeader } from "@/components/shell/workspace-header";
import { RuntimeAlert } from "@/components/shared/runtime-alert";
import { IngestionProgress } from "@/components/shared/ingestion-progress";
import { ContinueLearningCta } from "@/components/course/continue-learning-cta";
import { BlockGrid } from "@/components/blocks/block-grid";
import { ChatFab } from "@/components/chat/chat-fab";
import { ChatDrawer } from "@/components/chat/chat-drawer";
import { SearchDialog } from "@/components/shared/search-dialog";
import { NotesDrawer } from "@/components/blocks/notes-drawer";
import { ErrorBoundary } from "@/components/shared/error-boundary";
import { useT } from "@/lib/i18n-context";
import { useCourseData } from "./_components/use-course-data";
import { useBlockPersistence } from "./_components/use-block-persistence";
import { useChatActions, useQueueModeSuggestion } from "./_components/use-chat-actions";
import { useUnlockSuggestions, useReviewCheck } from "./_components/use-agent-autonomy";
import { useModeEvaluator, useInitPrompt, useGreeting } from "./_components/use-agent-lifecycle";
import { TemplatePicker } from "./_components/template-picker";
import { SyncSettingsPanel } from "@/components/course/sync-settings-panel";
import { PendingSyncReviewCard } from "@/components/course/pending-sync-review-card";
import { TodayQueueSection } from "@/components/sections/today-queue-section";
import type { ContentNode, Course, HealthStatus } from "@/lib/api";

function CourseSkeletonView({ courseId }: { courseId: string }) {
  const t = useT();
  return (
    <div className="min-h-screen bg-background flex flex-col">
      <WorkspaceHeader courseName={t("course.defaultTitle")} courseId={courseId} />
      <main
        data-testid="course-loading-skeleton"
        className="flex-1 max-w-5xl mx-auto w-full px-5 py-8 space-y-6 animate-pulse"
      >
        <div className="h-8 w-64 rounded-lg bg-muted" />
        <div className="h-28 w-full rounded-2xl bg-muted/70" />
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div className="h-24 rounded-2xl bg-muted/60" />
          <div className="h-24 rounded-2xl bg-muted/60" />
        </div>
      </main>
    </div>
  );
}

function CourseNotFoundView({ courseId }: { courseId: string }) {
  const t = useT();
  return (
    <div className="min-h-screen bg-background flex flex-col">
      <WorkspaceHeader courseName={t("course.defaultTitle")} courseId={courseId} />
      <main
        data-testid="course-not-found"
        className="flex-1 flex items-center justify-center p-6"
      >
        <div className="w-full max-w-md rounded-2xl border border-border bg-card p-6 text-center space-y-4">
          <h1 className="text-lg font-semibold text-foreground">
            {t("course.notFoundTitle")}
          </h1>
          <p className="text-sm text-muted-foreground">
            {t("course.notFoundDesc")}
          </p>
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
    </div>
  );
}

function OwnerCourseView({
  courseId,
  health,
  course,
  courses,
  contentTree,
  aiActionsEnabled,
  isAdmin,
}: {
  courseId: string;
  health: HealthStatus | null;
  course: Course | null;
  courses: Course[];
  contentTree: ContentNode[];
  aiActionsEnabled: boolean;
  isAdmin: boolean;
}) {
  const t = useT();
  const [chatOpen, setChatOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const notesDrawerOpen = useWorkspaceStore((s) => s.notesDrawerOpen);
  const setNotesDrawerOpen = useWorkspaceStore((s) => s.setNotesDrawerOpen);

  const { blocks, blocksInitialized } = useBlockPersistence(courseId, course, false);
  const applyBlockTemplate = useWorkspaceStore((s) => s.applyBlockTemplate);

  const handleIngestionComplete = useCallback(() => {
    const store = useWorkspaceStore.getState();
    if (store.spaceLayout.blocks.length === 0) {
      store.applyBlockTemplate("stem_student");
    }
  }, []);

  const handleSyncReviewApplied = useCallback(() => {
    const courseStore = useCourseStore.getState();
    void courseStore.fetchContentTree(courseId);
    void courseStore.fetchIngestionJobs(courseId);
    const workspaceStore = useWorkspaceStore.getState();
    workspaceStore.triggerRefresh("notes");
    workspaceStore.triggerRefresh("practice");
    workspaceStore.triggerRefresh("analytics");
  }, [courseId]);
  const handleAction = useChatActions(courseId);
  const queueModeSuggestion = useQueueModeSuggestion(courseId);

  useUnlockSuggestions(courseId, courses, contentTree, health, blocksInitialized);
  useReviewCheck(courseId, course, aiActionsEnabled);
  useModeEvaluator(courseId, course, aiActionsEnabled, queueModeSuggestion);
  useInitPrompt(courseId, setChatOpen);
  useGreeting(courseId, course, handleAction);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        setSearchOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const hasBlocks = blocks.length > 0;

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <WorkspaceHeader courseName={course?.name || t("course.defaultTitle")} courseId={courseId} />

      <div className="px-5 pt-4 max-w-7xl mx-auto w-full space-y-3">
        {isAdmin && <RuntimeAlert health={health} />}
        <SyncSettingsPanel courseId={courseId} />
        <PendingSyncReviewCard courseId={courseId} onApplied={handleSyncReviewApplied} />
        <IngestionProgress
          courseId={courseId}
          onIngestionComplete={handleIngestionComplete}
        />
      </div>

      <main className="flex-1 max-w-7xl mx-auto w-full px-5 py-6 space-y-6">
        <div id="today" className="scroll-mt-20">
          <ErrorBoundary section="today-queue">
            <TodayQueueSection courseId={courseId} />
          </ErrorBoundary>
        </div>

        <ErrorBoundary section="workspace">
          {hasBlocks ? (
            <BlockGrid courseId={courseId} aiActionsEnabled={aiActionsEnabled} />
          ) : (
            <>
              <ContinueLearningCta courseId={courseId} nodes={contentTree} />
              <TemplatePicker onApplyTemplate={applyBlockTemplate} />
            </>
          )}
        </ErrorBoundary>
      </main>

      <ChatFab open={chatOpen} onToggle={() => setChatOpen((v) => !v)} />
      <ErrorBoundary section="chat">
        <ChatDrawer
          courseId={courseId}
          open={chatOpen}
          aiActionsEnabled={aiActionsEnabled}
        />
      </ErrorBoundary>
      <ErrorBoundary section="notes-drawer">
        <NotesDrawer
          courseId={courseId}
          open={notesDrawerOpen}
          onOpenChange={setNotesDrawerOpen}
          aiActionsEnabled={aiActionsEnabled}
          canEditCourse
        />
      </ErrorBoundary>
      <SearchDialog open={searchOpen} onClose={() => setSearchOpen(false)} courseId={courseId} />
    </div>
  );
}

export default function CoursePage() {
  const params = useParams();
  const router = useRouter();
  const t = useT();
  const courseId = params.id as string;
  const { roleReady = true } = useAuthRole();
  const {
    health,
    course,
    courses,
    contentTree,
    courseResolved,
    aiActionsEnabled,
    isAdmin,
    isGuest,
  } = useCourseData(courseId);

  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  // 访客或角色未就绪前首帧短路（不挂载 WorkspaceHeader，彻底杜绝 403）
  if (!roleReady || isGuest) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center text-sm text-muted-foreground">
        {isGuest ? t("workshop.redirectingGuest") : t("common.loading")}
      </div>
    );
  }

  if (course === null && !courseResolved) {
    return <CourseSkeletonView courseId={courseId} />;
  }

  if (course === null) {
    return <CourseNotFoundView courseId={courseId} />;
  }

  return (
    <OwnerCourseView
      courseId={courseId}
      health={health}
      course={course}
      courses={courses}
      contentTree={contentTree}
      aiActionsEnabled={aiActionsEnabled}
      isAdmin={isAdmin}
    />
  );
}
