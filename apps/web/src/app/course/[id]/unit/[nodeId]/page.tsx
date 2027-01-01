"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useAuthRole } from "@/hooks/use-auth-role";
import {
  ArrowUp,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Columns2,
  Maximize2,
  PanelLeft,
} from "lucide-react";
import { useWorkspaceStore } from "@/store/workspace";
import { extractQuiz } from "@/lib/api";
import { ChapterHeader } from "@/components/course/chapter-header";
import { ChatFab } from "@/components/chat/chat-fab";
import { ChatDrawer } from "@/components/chat/chat-drawer";
import { toast } from "sonner";
import { useT, useTF } from "@/lib/i18n-context";

import { ErrorBoundary } from "@/components/shared/error-boundary";
import { useUnitData } from "./_components/use-unit-data";
import { ContentBlock } from "./_components/content-block";
import { ErrorAnalysis, ErrorPatternSection } from "./_components/error-analysis";
import { MasteryTimeline } from "./_components/mastery-timeline";
import { PracticePanel, type DifficultyChoice, type PracticeScope } from "./_components/practice-panel";
import { GraphPanel } from "./_components/graph-panel";
import { UnitSidebarToc, type TocHeading } from "./_components/unit-sidebar-toc";

type LayoutMode = "split" | "notes" | "practice";

export default function UnitPage() {
  const params = useParams();
  const router = useRouter();
  const courseId = params.id as string;
  const nodeId = params.nodeId as string;
  const { isGuest, roleReady = true } = useAuthRole();
  const t = useT();
  const tf = useTF();
  const triggerRefresh = useWorkspaceStore((s) => s.triggerRefresh);

  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  const [chatOpen, setChatOpen] = useState(false);
  const [generatingQuiz, setGeneratingQuiz] = useState(false);
  const [focusNewestTrigger, setFocusNewestTrigger] = useState(0);
  const [practiceScope, setPracticeScope] = useState<PracticeScope>("chapter");
  const [difficultyChoice, setDifficultyChoice] = useState<DifficultyChoice>("auto");
  const [layoutMode, setLayoutMode] = useState<LayoutMode>("split");
  const [showSidebar, setShowSidebar] = useState(true);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [headings, setHeadings] = useState<TocHeading[]>([]);
  const notesScrollRef = useRef<HTMLDivElement>(null);

  // Track last visited node for continue-learning CTA
  useEffect(() => {
    try {
      localStorage.setItem(`opentutor_last_node_${courseId}`, nodeId);
    } catch (e) {
      console.warn("[UnitPage] Failed to persist last node:", e);
    }
  }, [courseId, nodeId]);

  const {
    course,
    node,
    nodePath,
    parentNode,
    orderedSiblings,
    prevNode,
    nextNode,
    focusTerms,
    wrongAnswers,
    reviewItems,
    loomEnabled,
    lectorEnabled,
    loadingSignals,
    aiActionsEnabled,
    canEditCourse,
    errorPatterns,
    difficultyRec,
    quizModeHint,
  } = useUnitData(courseId, nodeId);

  const effectiveDifficulty = difficultyChoice === "auto" ? difficultyRec.level : difficultyChoice;

  // Scan rendered Markdown headings inside [role="article"] so TOC never duplicates node headings
  useEffect(() => {
    if (!node || layoutMode === "practice") {
      setHeadings([]);
      return;
    }
    const container = notesScrollRef.current;
    if (!container) return;

    const frame = requestAnimationFrame(() => {
      const elements = container.querySelectorAll<HTMLElement>(
        '[role="article"] h1, [role="article"] h2, [role="article"] h3',
      );
      const nextHeadings: TocHeading[] = [];
      elements.forEach((el, idx) => {
        const text = (el.textContent || "").trim();
        if (!text) return;
        const id = `unit-md-heading-${idx}`;
        el.id = id;
        const level = Number(el.tagName.replace(/^H/i, "")) || 2;
        nextHeadings.push({ id, text, level });
      });
      setHeadings(nextHeadings);
    });

    return () => cancelAnimationFrame(frame);
  }, [node, layoutMode]);

  // Reset notes scroll position when switching chapter nodes
  useEffect(() => {
    notesScrollRef.current?.scrollTo({ top: 0 });
  }, [nodeId]);

  const handleJumpToElement = useCallback((elementId: string) => {
    const container = notesScrollRef.current;
    if (!container) return;
    const target = container.querySelector<HTMLElement>(`[id="${CSS.escape(elementId)}"]`);
    if (!target) return;
    const top =
      target.getBoundingClientRect().top -
      container.getBoundingClientRect().top +
      container.scrollTop -
      12;
    container.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
  }, []);

  const handleGenerateQuiz = useCallback(async () => {
    setGeneratingQuiz(true);
    try {
      const targetNodeId = practiceScope === "chapter" ? nodeId : undefined;
      const res = await extractQuiz(courseId, targetNodeId, quizModeHint, effectiveDifficulty);
      useWorkspaceStore.getState().setPracticeTab("quiz");
      setFocusNewestTrigger((v) => v + 1);
      triggerRefresh("practice");
      toast.success(tf("unit.focusedQuiz.generated", { count: res.problems_created }));
    } catch (error) {
      toast.error((error as Error).message || t("unit.focusedQuiz.failed"));
    } finally {
      setGeneratingQuiz(false);
    }
  }, [courseId, effectiveDifficulty, nodeId, practiceScope, quizModeHint, t, tf, triggerRefresh]);

  if (!roleReady || isGuest) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center text-sm text-muted-foreground">
        {t("common.loading")}
      </div>
    );
  }

  if (!node) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <p className="text-sm text-muted-foreground animate-pulse">{t("general.loading")}</p>
      </div>
    );
  }

  const sidebarVisible = showSidebar && layoutMode !== "practice";
  const notesColClass =
    layoutMode === "notes"
      ? sidebarVisible
        ? "lg:col-span-9"
        : "lg:col-span-12"
      : sidebarVisible
        ? "lg:col-span-5"
        : "lg:col-span-7";
  const practiceColClass =
    layoutMode === "practice"
      ? "lg:col-span-12"
      : sidebarVisible
        ? "lg:col-span-4"
        : "lg:col-span-5";

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <ChapterHeader
        courseId={courseId}
        courseName={course?.name ?? t("course.home")}
        chapterTitle={node.title}
        maxWidthClass="max-w-[1440px]"
      />

      <main className="flex-1 max-w-[1440px] w-full mx-auto px-4 py-3 space-y-3">
        {/* Compact single-row breadcrumbs, prev/next chapter, and layout switcher */}
        <div className="flex flex-wrap items-center gap-2 rounded-xl bg-card border border-border/60 px-3 py-2 text-xs">
          {layoutMode !== "practice" ? (
            <button
              type="button"
              onClick={() => setShowSidebar((v) => !v)}
              aria-pressed={showSidebar}
              title={t("unit.toc.toggle")}
              className={`inline-flex items-center gap-1 rounded-lg px-2 py-1 border transition-colors ${
                showSidebar
                  ? "border-brand/40 bg-brand-muted/50 text-brand"
                  : "border-border text-muted-foreground hover:text-foreground"
              }`}
            >
              <PanelLeft className="size-3.5" />
              <span className="hidden sm:inline">{t("unit.toc.label")}</span>
            </button>
          ) : null}

          <nav aria-label={t("unit.path")} className="flex items-center gap-1.5 min-w-0 overflow-x-auto scrollbar-none">
            {nodePath.map((item, idx) => (
              <span key={item.id} className="inline-flex items-center gap-1.5 shrink-0">
                {idx > 0 ? <span className="text-muted-foreground/50">/</span> : null}
                {idx === nodePath.length - 1 ? (
                  <span className="font-medium text-foreground">{item.title}</span>
                ) : (
                  <Link
                    href={`/course/${courseId}/unit/${item.id}`}
                    className="text-muted-foreground hover:text-brand transition-colors"
                  >
                    {item.title}
                  </Link>
                )}
              </span>
            ))}
          </nav>

          <div className="ml-auto flex flex-wrap items-center gap-2">
            <div className="inline-flex items-center gap-1">
              {prevNode ? (
                <Link
                  href={`/course/${courseId}/unit/${prevNode.id}`}
                  className="inline-flex items-center gap-0.5 rounded-lg border border-border px-2 py-1 text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                  title={prevNode.title}
                >
                  <ChevronLeft className="size-3.5" />
                  <span className="hidden md:inline">{t("unit.nav.prevChapter")}</span>
                </Link>
              ) : null}
              {nextNode ? (
                <Link
                  href={`/course/${courseId}/unit/${nextNode.id}`}
                  className="inline-flex items-center gap-0.5 rounded-lg border border-border px-2 py-1 text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                  title={nextNode.title}
                >
                  <span className="hidden md:inline">{t("unit.nav.nextChapter")}</span>
                  <ChevronRight className="size-3.5" />
                </Link>
              ) : null}
            </div>

            <div
              role="group"
              aria-label={t("unit.layout.label")}
              className="hidden lg:inline-flex items-center rounded-lg bg-muted p-0.5"
            >
              {(
                [
                  { id: "split", label: t("unit.layout.split") },
                  { id: "notes", label: t("unit.layout.notesOnly") },
                  { id: "practice", label: t("unit.layout.practiceOnly") },
                ] as const
              ).map((item) => (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={layoutMode === item.id}
                  onClick={() => setLayoutMode(item.id)}
                  className={`px-2 py-1 rounded-md transition-colors ${
                    layoutMode === item.id
                      ? "bg-background text-foreground font-medium shadow-xs"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Scheme A: Independent-scroll three-column workbench */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 lg:h-[calc(100vh-204px)] lg:min-h-[520px]">
          {sidebarVisible ? (
            <div className="lg:col-span-3 min-h-0">
              <UnitSidebarToc
                courseId={courseId}
                node={node}
                parentNode={parentNode}
                orderedSiblings={orderedSiblings}
                headings={headings}
                onJumpToElement={handleJumpToElement}
                t={t}
              />
            </div>
          ) : null}

          {layoutMode !== "practice" ? (
            <ErrorBoundary section="notes">
              <section
                data-testid="unit-notes-panel"
                className={`${notesColClass} rounded-2xl bg-card card-shadow border border-border/60 flex flex-col min-h-0 lg:h-full overflow-hidden`}
              >
                <div className="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-border/60 bg-muted/20 shrink-0">
                  <h2 className="text-sm font-semibold text-foreground truncate">{t("course.notes")}</h2>
                  <div className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      onClick={() => notesScrollRef.current?.scrollTo({ top: 0, behavior: "smooth" })}
                      title={t("unit.notes.backToTop")}
                      aria-label={t("unit.notes.backToTop")}
                      className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                    >
                      <ArrowUp className="size-3.5" />
                      <span className="hidden sm:inline">{t("unit.notes.backToTop")}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setLayoutMode((m) => (m === "notes" ? "split" : "notes"))}
                      title={layoutMode === "notes" ? t("unit.layout.split") : t("unit.layout.notesOnly")}
                      aria-label={layoutMode === "notes" ? t("unit.layout.split") : t("unit.layout.notesOnly")}
                      className="hidden lg:inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
                    >
                      {layoutMode === "notes" ? <Columns2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
                    </button>
                  </div>
                </div>
                <div
                  ref={notesScrollRef}
                  className="flex-1 min-h-0 overflow-y-auto scrollbar-thin p-5"
                >
                  <ContentBlock node={node} />
                </div>
              </section>
            </ErrorBoundary>
          ) : null}

          {layoutMode !== "notes" ? (
            <ErrorBoundary section="practice">
              <div className={`${practiceColClass} min-h-0 lg:h-full`}>
                <PracticePanel
                  courseId={courseId}
                  nodeId={nodeId}
                  scope={practiceScope}
                  onScopeChange={setPracticeScope}
                  difficultyChoice={difficultyChoice}
                  onDifficultyChoiceChange={setDifficultyChoice}
                  effectiveDifficulty={effectiveDifficulty}
                  quizModeHint={quizModeHint}
                  aiActionsEnabled={aiActionsEnabled}
                  canEditCourse={canEditCourse}
                  generatingQuiz={generatingQuiz}
                  focusNewestTrigger={focusNewestTrigger}
                  onGenerateQuiz={handleGenerateQuiz}
                  t={t}
                />
              </div>
            </ErrorBoundary>
          ) : null}
        </div>

        {/* Optional LOOM knowledge graph — only rendered when enabled */}
        {loomEnabled ? (
          <ErrorBoundary section="knowledge graph">
            <GraphPanel courseId={courseId} focusTerms={focusTerms} t={t} />
          </ErrorBoundary>
        ) : null}

        {/* Bottom collapsible diagnostics & wrong answers bar */}
        <section
          data-testid="unit-diagnostics-collapsible"
          className="rounded-2xl border border-border/60 bg-card/70"
        >
          <button
            type="button"
            onClick={() => setShowDiagnostics((v) => !v)}
            aria-expanded={showDiagnostics}
            className="flex w-full items-center justify-between px-4 py-2.5 text-left text-xs font-medium text-muted-foreground hover:text-foreground transition-colors"
          >
            <span className="inline-flex items-center gap-2">
              <span>{t("unit.diagnostics.collapsibleTitle")}</span>
              {wrongAnswers.length > 0 ? (
                <span className="rounded-full bg-destructive/15 px-2 py-0.5 text-[11px] font-semibold text-destructive">
                  {wrongAnswers.length}
                </span>
              ) : null}
            </span>
            {showDiagnostics ? (
              <ChevronDown className="size-4 shrink-0" />
            ) : (
              <ChevronRight className="size-4 shrink-0" />
            )}
          </button>

          {showDiagnostics ? (
            <div className="px-4 pb-4 pt-1 space-y-4">
              <ErrorBoundary section="error analysis">
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <ErrorPatternSection wrongAnswers={wrongAnswers} errorPatterns={errorPatterns} t={t} />
                  <div className="rounded-2xl bg-card border border-border/60 p-4">
                    <h3 className="text-sm font-semibold mb-3">{t("unit.errorAnalysis")}</h3>
                    {loadingSignals ? (
                      <p className="text-sm text-muted-foreground animate-pulse">{t("unit.loading.errorSignals")}</p>
                    ) : (
                      <ErrorAnalysis items={wrongAnswers} t={t} />
                    )}
                  </div>
                </div>
              </ErrorBoundary>

              {lectorEnabled ? (
                <div className="rounded-2xl bg-card border border-border/60 p-4">
                  <h3 className="text-sm font-semibold mb-3">{t("unit.masteryTimeline")}</h3>
                  {loadingSignals ? (
                    <p className="text-sm text-muted-foreground animate-pulse">{t("unit.loading.masteryTimeline")}</p>
                  ) : (
                    <MasteryTimeline items={reviewItems} t={t} />
                  )}
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      </main>

      <ChatFab open={chatOpen} onToggle={() => setChatOpen((v) => !v)} />
      <ChatDrawer
        courseId={courseId}
        open={chatOpen}
        onOpenChange={setChatOpen}
        aiActionsEnabled={aiActionsEnabled}
      />
    </div>
  );
}
