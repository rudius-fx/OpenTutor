"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { BookOpen, ClipboardCheck, Database, GitBranch } from "lucide-react";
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

function GuestCourseView({ courseId }: { courseId: string }) {
  const t = useT();
  const { course, contentTree } = useCourseData(courseId);

  const cards = [
    {
      href: `/course/${courseId}/notes`,
      icon: BookOpen,
      title: t("course.notes"),
      desc: t("guest.entryNotesDesc"),
    },
    {
      href: `/course/${courseId}/bank`,
      icon: Database,
      title: t("nav.questionBank"),
      desc: t("guest.entryBankDesc"),
    },
    {
      href: `/course/${courseId}/exam`,
      icon: ClipboardCheck,
      title: t("nav.mockExam"),
      desc: t("guest.entryExamDesc"),
    },
    {
      href: `/course/${courseId}/graph`,
      icon: GitBranch,
      title: t("nav.knowledgeGraph"),
      desc: t("guest.entryGraphDesc"),
    },
  ];

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <WorkspaceHeader courseName={course?.name || t("course.defaultTitle")} courseId={courseId} />
      <main className="flex-1 max-w-5xl mx-auto w-full px-5 py-6 space-y-6">
        <div className="rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
          {t("guest.courseBanner")}
        </div>

        <section className="space-y-2">
          <h1 className="text-2xl font-bold tracking-tight text-foreground">
            {course?.name || t("course.defaultTitle")}
          </h1>
          {course?.description && (
            <p className="text-sm text-muted-foreground">{course.description}</p>
          )}
        </section>

        <section className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          {cards.map((card) => {
            const Icon = card.icon;
            return (
              <Link
                key={card.href}
                href={card.href}
                className="group flex items-start gap-3 rounded-2xl border border-border/60 bg-card p-5 transition-all hover:border-brand/40 hover:shadow-sm"
              >
                <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-brand-muted text-brand">
                  <Icon className="size-5" />
                </div>
                <div className="space-y-1">
                  <div className="font-semibold text-foreground group-hover:text-brand transition-colors">
                    {card.title}
                  </div>
                  <p className="text-xs text-muted-foreground">{card.desc}</p>
                </div>
              </Link>
            );
          })}
        </section>

        {contentTree.length > 0 && (
          <section className="rounded-2xl border border-border/60 bg-card p-5 space-y-3">
            <h2 className="text-sm font-semibold text-foreground">{t("guest.chapterOutline")}</h2>
            <ul className="space-y-1.5 text-sm text-muted-foreground">
              {contentTree.map((node) => (
                <li key={node.id} className="flex items-center justify-between gap-2">
                  <Link
                    href={`/course/${courseId}/notes`}
                    className="truncate hover:text-foreground transition-colors"
                  >
                    {node.title}
                  </Link>
                  {node.children && node.children.length > 0 && (
                    <span className="text-xs text-muted-foreground/70 shrink-0">
                      {node.children.length}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </main>
    </div>
  );
}

function OwnerCourseView({ courseId }: { courseId: string }) {
  const t = useT();
  const [chatOpen, setChatOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const notesDrawerOpen = useWorkspaceStore((s) => s.notesDrawerOpen);
  const setNotesDrawerOpen = useWorkspaceStore((s) => s.setNotesDrawerOpen);

  const { health, course, courses, contentTree, aiActionsEnabled } = useCourseData(courseId);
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
        <RuntimeAlert health={health} />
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
        />
      </ErrorBoundary>
      <SearchDialog open={searchOpen} onClose={() => setSearchOpen(false)} courseId={courseId} />
    </div>
  );
}

export default function CoursePage() {
  const params = useParams();
  const courseId = params.id as string;
  const { isGuest, roleReady = true } = useAuthRole();
  if (!roleReady) return null;
  return isGuest ? <GuestCourseView courseId={courseId} /> : <OwnerCourseView courseId={courseId} />;
}
