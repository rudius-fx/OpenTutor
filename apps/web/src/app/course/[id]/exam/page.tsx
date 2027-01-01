"use client";

import { useEffect, useState, useCallback, useMemo } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  Clock,
  Download,
  ExternalLink,
  FileText,
  History,
  LayoutTemplate,
  Library,
  Lock,
  Play,
  Sparkles,
  Unlock,
} from "lucide-react";
import { toast } from "sonner";
import { WorkspaceHeader } from "@/components/shell/workspace-header";
import {
  downloadMarkdownFile,
  type WorkbenchChapterOption,
} from "@/components/exam-workbench/types";
import { Button } from "@/components/ui/button";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";
import {
  exportProblemSetPaperMarkdown,
  getActiveExam,
  getContentTree,
  getExamReport,
  listCourseConcepts,
  listCourseOverview,
  listCourseProblemSets,
  listExamHistory,
  listExamPapers,
  listExamTemplates,
  listSourceLabels,
  setProblemSetPaperShieldPreference,
  startCourseMountedPaperExam,
  type ContentNode,
  type Course,
  type CourseConceptItem,
  type ExamHistoryItem,
  type ExamPaperDetail,
  type ExamPaperSummary,
  type ExamReport,
  type ExamRoundActive,
  type ExamTemplate,
  type MountedProblemSetItem,
  type SourceLabelItem,
} from "@/lib/api";
import { ExamBuilder } from "./_components/exam-builder";
import { TemplateManager } from "./_components/template-manager";
import { PaperLibrary } from "./_components/paper-library";

const PaperComposerWorkbench = dynamic(
  () =>
    import("@/components/exam-workbench/paper-composer-workbench").then(
      (m) => m.PaperComposerWorkbench,
    ),
  { ssr: false },
);
const ExamSession = dynamic(
  () => import("./_components/exam-session").then((m) => m.ExamSession),
  { ssr: false },
);
const ExamReportView = dynamic(
  () => import("./_components/exam-report").then((m) => m.ExamReportView),
  { ssr: false },
);

type ExamTab = "papers" | "templates" | "free" | "history";

function flattenContentTree(nodes: ContentNode[], depth = 0): WorkbenchChapterOption[] {
  const out: WorkbenchChapterOption[] = [];
  for (const node of nodes) {
    out.push({ id: node.id, title: node.title, depth });
    if (node.children?.length) {
      out.push(...flattenContentTree(node.children, depth + 1));
    }
  }
  return out;
}

export default function CourseExamPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const courseId = params?.id ?? "";
  const { isGuest, roleReady = true } = useAuthRole();
  const t = useT();
  const tf = useTF();

  const [tab, setTab] = useState<ExamTab>("papers");
  const [course, setCourse] = useState<Course | null>(null);
  const [activeExam, setActiveExam] = useState<ExamRoundActive | null>(null);
  const [history, setHistory] = useState<ExamHistoryItem[]>([]);
  const [templates, setTemplates] = useState<ExamTemplate[]>([]);
  const [papers, setPapers] = useState<ExamPaperSummary[]>([]);
  const [mountedSets, setMountedSets] = useState<MountedProblemSetItem[]>([]);
  const [chapters, setChapters] = useState<WorkbenchChapterOption[]>([]);
  const [concepts, setConcepts] = useState<CourseConceptItem[]>([]);
  const [sourceLabels, setSourceLabels] = useState<SourceLabelItem[]>([]);
  const [selectedReport, setSelectedReport] = useState<ExamReport | null>(null);
  const [composerOpen, setComposerOpen] = useState(false);
  const [editingPaper, setEditingPaper] = useState<ExamPaperDetail | null>(null);
  const [resolvedCourseId, setResolvedCourseId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyMountedSecId, setBusyMountedSecId] = useState<string | null>(null);

  useEffect(() => {
    if (roleReady && isGuest) {
      router.replace("/sets");
    }
  }, [isGuest, roleReady, router]);

  const loading = Boolean(courseId) && resolvedCourseId !== courseId;
  const canEditCourse = !isGuest && Boolean(course && course.is_owner !== false);

  const mountedPastPaperGroups = useMemo(() => {
    const coursePaperIds = new Set(papers.map((p) => p.id));
    return mountedSets
      .filter((m) => !m.is_unavailable)
      .map((m) => ({
        mounted: m,
        papers: m.sections.filter((s) => {
          if (s.section_type !== "paper") return false;
          const legacyId = (s.paper_config as { legacy_asset_id?: string | null } | null)
            ?.legacy_asset_id;
          return !legacyId || !coursePaperIds.has(legacyId);
        }),
      }))
      .filter((g) => g.papers.length > 0);
  }, [mountedSets, papers]);

  const handleStartMountedPaper = async (problemSetId: string, sectionId: string) => {
    setBusyMountedSecId(sectionId);
    try {
      const round = await startCourseMountedPaperExam(courseId, problemSetId, sectionId);
      setSelectedReport(null);
      setActiveExam(round);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setBusyMountedSecId(null);
    }
  };

  const handleToggleMountedShield = async (
    problemSetId: string,
    sectionId: string,
    currentlyShielded: boolean,
  ) => {
    setBusyMountedSecId(sectionId);
    try {
      await setProblemSetPaperShieldPreference(
        problemSetId,
        sectionId,
        currentlyShielded ? "unlock" : "lock",
      );
      toast.success(
        currentlyShielded
          ? t("problemBank.shield.unlockedToast")
          : t("problemBank.shield.lockedToast"),
      );
      await refreshAll(courseId);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setBusyMountedSecId(null);
    }
  };

  const handleExportMountedPaper = async (problemSetId: string, sectionId: string) => {
    setBusyMountedSecId(sectionId);
    try {
      const res = await exportProblemSetPaperMarkdown(problemSetId, sectionId, false);
      downloadMarkdownFile(res.filename, res.markdown);
      toast.success(t("exam.exportSuccess"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setBusyMountedSecId(null);
    }
  };

  const refreshAll = useCallback(
    async (cid: string) => {
      try {
        const [courses, act, hist, tpls, pprs, cRes, lRes, mountedRes, treeRes] =
          await Promise.all([
            listCourseOverview(),
            getActiveExam(cid),
            listExamHistory(cid, 20),
            listExamTemplates(cid).catch(() => [] as ExamTemplate[]),
            listExamPapers(cid).catch(() => [] as ExamPaperSummary[]),
            listCourseConcepts(cid).catch(() => ({ concepts: [] as CourseConceptItem[] })),
            listSourceLabels(cid).catch(() => ({ course_id: cid, labels: [] as SourceLabelItem[] })),
            listCourseProblemSets(cid).catch(() => [] as MountedProblemSetItem[]),
            getContentTree(cid).catch(() => [] as ContentNode[]),
          ]);
        setCourse(courses.find((item) => item.id === cid) ?? null);
        setActiveExam(act);
        setHistory(hist);
        setTemplates(tpls);
        setPapers(pprs);
        setConcepts(cRes.concepts ?? []);
        setSourceLabels(lRes.labels ?? []);
        setMountedSets(mountedRes ?? []);
        setChapters(flattenContentTree(treeRes ?? []));
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("exam.loadFailed"));
      } finally {
        setResolvedCourseId(cid);
      }
    },
    [t],
  );

  useEffect(() => {
    if (!courseId || !roleReady || isGuest) return;
    let active = true;
    void Promise.all([
      listCourseOverview(),
      getActiveExam(courseId),
      listExamHistory(courseId, 20),
      listExamTemplates(courseId).catch(() => [] as ExamTemplate[]),
      listExamPapers(courseId).catch(() => [] as ExamPaperSummary[]),
      listCourseConcepts(courseId).catch(() => ({ concepts: [] as CourseConceptItem[] })),
      listSourceLabels(courseId).catch(() => ({ course_id: courseId, labels: [] as SourceLabelItem[] })),
      listCourseProblemSets(courseId).catch(() => [] as MountedProblemSetItem[]),
      getContentTree(courseId).catch(() => [] as ContentNode[]),
    ])
      .then(([courses, act, hist, tpls, pprs, cRes, lRes, mountedRes, treeRes]) => {
        if (!active) return;
        setCourse(courses.find((item) => item.id === courseId) ?? null);
        setActiveExam(act);
        setHistory(hist);
        setTemplates(tpls);
        setPapers(pprs);
        setConcepts(cRes.concepts ?? []);
        setSourceLabels(lRes.labels ?? []);
        setMountedSets(mountedRes ?? []);
        setChapters(flattenContentTree(treeRes ?? []));
        setError(null);
        setResolvedCourseId(courseId);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : t("exam.loadFailed"));
        setResolvedCourseId(courseId);
      });
    return () => {
      active = false;
    };
  }, [courseId, isGuest, roleReady, t]);

  if (!roleReady || isGuest) {
    return null;
  }

  if (composerOpen && canEditCourse && !activeExam && !selectedReport) {
    return (
      <div className="flex min-h-screen flex-col bg-background">
        <WorkspaceHeader
          courseName={course?.name ?? t("nav.mockExam")}
          courseId={courseId || undefined}
        />
        <PaperComposerWorkbench
          mode="course"
          courseId={courseId}
          initialCoursePaper={editingPaper}
          mountedSets={mountedSets}
          chapters={chapters}
          concepts={concepts}
          templates={templates}
          sourceLabels={sourceLabels}
          onSourceLabelsUpdated={setSourceLabels}
          onClose={() => {
            setComposerOpen(false);
            setEditingPaper(null);
          }}
          onSaved={() => {
            setComposerOpen(false);
            setEditingPaper(null);
            void refreshAll(courseId);
          }}
          onPublishedToSet={() => {
            void refreshAll(courseId);
          }}
        />
      </div>
    );
  }

  const handleOpenHistoryReport = async (roundId: string) => {
    try {
      const rep = await getExamReport(roundId);
      setSelectedReport(rep);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.loadFailed"));
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <WorkspaceHeader
        courseName={course?.name ?? t("nav.mockExam")}
        courseId={courseId || undefined}
      />

      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-6 sm:px-6 space-y-5">
        {loading ? (
          <div className="py-12 text-center text-sm text-muted-foreground">
            {t("common.loading")}
          </div>
        ) : error ? (
          <div className="rounded-xl border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
            {error}
          </div>
        ) : selectedReport ? (
          <ExamReportView
            report={selectedReport}
            isGuest={false}
            onReportUpdated={(next) => setSelectedReport(next)}
            onBack={() => {
              setSelectedReport(null);
              void refreshAll(courseId);
            }}
          />
        ) : activeExam ? (
          <ExamSession
            exam={activeExam}
            isGuest={false}
            onSubmitted={(rep) => {
              setActiveExam(null);
              setSelectedReport(rep);
              void listExamHistory(courseId, 20).then(setHistory).catch(() => {});
            }}
            onAbandoned={() => {
              setActiveExam(null);
              void listExamHistory(courseId, 20).then(setHistory).catch(() => {});
            }}
          />
        ) : (
          <>
            {/* 私有课程模考标签切换栏 */}
            <div className="flex flex-wrap items-center gap-1.5 rounded-2xl border border-border/60 bg-muted/30 p-1.5">
              {(
                [
                  ["papers", t("exam.tabPapers"), FileText, papers.length],
                  ["templates", t("exam.tabTemplates"), LayoutTemplate, templates.length],
                  ["free", t("exam.tabFreeForm"), Sparkles, null],
                  ["history", t("exam.tabHistory"), History, history.length],
                ] as const
              ).map(([key, label, Icon, badge]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setTab(key)}
                  className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-medium transition-colors ${
                    tab === key
                      ? "bg-background text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <Icon className="size-3.5" />
                  <span>{label}</span>
                  {badge !== null && (
                    <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px]">
                      {badge}
                    </span>
                  )}
                </button>
              ))}
            </div>

            {tab === "papers" && (
              <div className="space-y-5">
                {(() => {
                  const mountedSectionEl =
                    mountedPastPaperGroups.length > 0 ? (
                      <section
                        data-testid="mounted-past-papers-section"
                        className="rounded-2xl border border-border/60 bg-card/60 p-5 space-y-4"
                      >
                        <div className="flex items-center gap-2">
                          <Library className="size-4 text-brand" />
                          <h3 className="text-sm font-semibold text-foreground">
                            {t("exam.mountedPastPapersTitle")}
                          </h3>
                        </div>
                        <div className="space-y-4">
                          {mountedPastPaperGroups.map(({ mounted, papers: secPapers }) => (
                            <div key={mounted.problem_set_id} className="space-y-2">
                              <div className="flex items-center justify-between gap-2 text-xs">
                                <span className="font-medium text-foreground">
                                  {mounted.title || t("courseMount.untitledSet")}
                                </span>
                                <Link
                                  href={`/sets/${mounted.problem_set_id}?tab=papers&fromCourse=${encodeURIComponent(courseId)}`}
                                  className="inline-flex items-center gap-1 text-brand hover:underline"
                                >
                                  {t("exam.openMountedSetBtn")}
                                  <ExternalLink className="size-3" />
                                </Link>
                              </div>
                              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                                {secPapers.map((sec) => {
                                  const cfg = (sec.paper_config ?? {}) as {
                                    year?: number | string | null;
                                    duration_minutes?: number | null;
                                  };
                                  const shielded = sec.paper_shield?.effective_shield ?? true;
                                  const busy = busyMountedSecId === sec.id;
                                  return (
                                    <div
                                      key={sec.id}
                                      className="flex flex-col justify-between gap-2.5 rounded-xl border border-border/60 bg-background px-3.5 py-3 text-xs"
                                    >
                                      <div className="min-w-0 space-y-1">
                                        <div className="flex items-center justify-between gap-2">
                                          <div className="truncate font-medium text-foreground">
                                            {sec.title}
                                          </div>
                                          <span
                                            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] shrink-0 ${
                                              shielded
                                                ? "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
                                                : "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300"
                                            }`}
                                          >
                                            {shielded ? (
                                              <Lock className="size-2.5" />
                                            ) : (
                                              <Unlock className="size-2.5" />
                                            )}
                                            {shielded
                                              ? t("problemBank.shield.lockedShort")
                                              : t("problemBank.shield.unlockedShort")}
                                          </span>
                                        </div>
                                        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                                          <span>
                                            {tf("workshop.cardProblems", {
                                              count: sec.problem_count,
                                            })}
                                          </span>
                                          {cfg.year != null && <span>{String(cfg.year)}</span>}
                                          {cfg.duration_minutes != null && (
                                            <span className="inline-flex items-center gap-0.5">
                                              <Clock className="size-3" />
                                              {Number(cfg.duration_minutes)} min
                                            </span>
                                          )}
                                        </div>
                                      </div>

                                      <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-border/40">
                                        <Button
                                          type="button"
                                          size="sm"
                                          disabled={busy}
                                          onClick={() =>
                                            void handleStartMountedPaper(
                                              mounted.problem_set_id,
                                              sec.id,
                                            )
                                          }
                                          className="h-7 px-2.5 text-xs gap-1"
                                        >
                                          <Play className="size-3" />
                                          {t("exam.startMountedExamBtn")}
                                        </Button>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="outline"
                                          disabled={busy}
                                          onClick={() =>
                                            void handleToggleMountedShield(
                                              mounted.problem_set_id,
                                              sec.id,
                                              shielded,
                                            )
                                          }
                                          className="h-7 px-2 text-xs gap-1"
                                        >
                                          {shielded ? (
                                            <Unlock className="size-3" />
                                          ) : (
                                            <Lock className="size-3" />
                                          )}
                                          {shielded
                                            ? t("problemBank.shield.unlockForMe")
                                            : t("problemBank.shield.lockForMe")}
                                        </Button>
                                        <Button
                                          type="button"
                                          size="sm"
                                          variant="ghost"
                                          disabled={busy}
                                          onClick={() =>
                                            void handleExportMountedPaper(
                                              mounted.problem_set_id,
                                              sec.id,
                                            )
                                          }
                                          className="h-7 px-2 text-xs gap-1"
                                        >
                                          <Download className="size-3" />
                                          MD
                                        </Button>
                                        {mounted.can_edit && (
                                          <Link
                                            href={`/sets/${mounted.problem_set_id}?tab=papers&paper=${sec.id}&fromCourse=${encodeURIComponent(courseId)}`}
                                            className="ml-auto inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-brand"
                                          >
                                            {t("exam.editInWorkshop")}
                                            <ExternalLink className="size-3" />
                                          </Link>
                                        )}
                                      </div>
                                    </div>
                                  );
                                })}
                              </div>
                            </div>
                          ))}
                        </div>
                      </section>
                    ) : null;

                  const libraryEl = (
                    <PaperLibrary
                      courseId={courseId}
                      papers={papers}
                      sourceLabels={sourceLabels}
                      isGuest={false}
                      readOnly={!canEditCourse}
                      onSourceLabelsUpdated={setSourceLabels}
                      onPapersChanged={() => void refreshAll(courseId)}
                      onExamStarted={(round) => {
                        setSelectedReport(null);
                        setActiveExam(round);
                      }}
                      onOpenComposer={(paper) => {
                        setEditingPaper(paper ?? null);
                        setComposerOpen(true);
                      }}
                    />
                  );

                  return papers.length === 0 && mountedSectionEl ? (
                    <>
                      {mountedSectionEl}
                      {libraryEl}
                    </>
                  ) : (
                    <>
                      {libraryEl}
                      {mountedSectionEl}
                    </>
                  );
                })()}
              </div>
            )}

            {canEditCourse && tab === "templates" && (
              <TemplateManager
                courseId={courseId}
                templates={templates}
                concepts={concepts}
                sourceLabels={sourceLabels}
                onSourceLabelsUpdated={setSourceLabels}
                onTemplatesChanged={() => void refreshAll(courseId)}
                onPapersGenerated={() => {
                  void refreshAll(courseId);
                  setTab("papers");
                }}
              />
            )}

            {tab === "free" && (
              <ExamBuilder
                courseId={courseId}
                course={course}
                history={history}
                canEditCourse={canEditCourse}
                onCourseUpdated={setCourse}
                onExamStarted={(round) => {
                  setSelectedReport(null);
                  setActiveExam(round);
                }}
                onOpenHistoryReport={handleOpenHistoryReport}
              />
            )}

            {tab === "history" && (
              <section className="rounded-2xl border border-border/60 bg-card/60 p-5 space-y-3">
                <h3 className="text-sm font-semibold">{t("exam.historyTitle")}</h3>
                {history.length === 0 ? (
                  <p className="text-xs text-muted-foreground">{t("exam.historyEmpty")}</p>
                ) : (
                  <div className="divide-y divide-border/50">
                    {history.map((item) => (
                      <div
                        key={item.id}
                        className="flex flex-wrap items-center justify-between gap-2 py-3 text-xs"
                      >
                        <div className="space-y-0.5">
                          <div className="font-medium text-foreground">
                            {item.paper_title || new Date(item.created_at).toLocaleString()}
                            <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                              {item.status === "completed"
                                ? t("exam.statusCompleted")
                                : t("exam.statusAbandoned")}
                            </span>
                          </div>
                          <div className="text-muted-foreground">
                            {item.total_points != null
                              ? tf("exam.historyPointsMeta", {
                                  earned: item.earned_points ?? 0,
                                  totalPoints: item.total_points,
                                  correct: item.correct_count,
                                  total: item.total_count,
                                })
                              : tf("exam.historyMeta", {
                                  correct: item.correct_count,
                                  total: item.total_count,
                                  accuracy: item.accuracy,
                                })}
                          </div>
                        </div>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => void handleOpenHistoryReport(item.id)}
                        >
                          {t("exam.viewReportBtn")}
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}
          </>
        )}
      </main>
    </div>
  );
}
