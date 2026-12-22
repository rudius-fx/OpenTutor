"use client";

import { useEffect, useState, useCallback } from "react";
import { useParams } from "next/navigation";
import { FileText, History, LayoutTemplate, Sparkles } from "lucide-react";
import { WorkspaceHeader } from "@/components/shell/workspace-header";
import { Button } from "@/components/ui/button";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";
import {
  getGuestActiveExam,
  getGuestExamReport,
  listGuestExamHistory,
} from "@/lib/guest-local-store";
import {
  getActiveExam,
  getExamReport,
  listCourseConcepts,
  listCourseOverview,
  listExamHistory,
  listExamPapers,
  listExamTemplates,
  listSourceLabels,
  type Course,
  type CourseConceptItem,
  type ExamHistoryItem,
  type ExamPaperSummary,
  type ExamReport,
  type ExamRoundActive,
  type ExamTemplate,
  type SourceLabelItem,
} from "@/lib/api";
import { ExamBuilder } from "./_components/exam-builder";
import { ExamSession } from "./_components/exam-session";
import { ExamReportView } from "./_components/exam-report";
import { TemplateManager } from "./_components/template-manager";
import { PaperLibrary } from "./_components/paper-library";

type ExamTab = "papers" | "templates" | "free" | "history";

export default function CourseExamPage() {
  const params = useParams<{ id: string }>();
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
  const [concepts, setConcepts] = useState<CourseConceptItem[]>([]);
  const [sourceLabels, setSourceLabels] = useState<SourceLabelItem[]>([]);
  const [selectedReport, setSelectedReport] = useState<ExamReport | null>(null);
  const [resolvedCourseId, setResolvedCourseId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loading = Boolean(courseId) && resolvedCourseId !== courseId;
  const canEditCourse = !isGuest && Boolean(course && course.is_owner !== false);

  const refreshAll = useCallback(
    async (cid: string) => {
      try {
        const [courses, act, hist, tpls, pprs, cRes, lRes] = await Promise.all([
          listCourseOverview(),
          isGuest ? Promise.resolve(getGuestActiveExam(cid)) : getActiveExam(cid),
          isGuest ? Promise.resolve(listGuestExamHistory(cid)) : listExamHistory(cid, 20),
          isGuest ? Promise.resolve([] as ExamTemplate[]) : listExamTemplates(cid).catch(() => [] as ExamTemplate[]),
          listExamPapers(cid).catch(() => [] as ExamPaperSummary[]),
          listCourseConcepts(cid).catch(() => ({ concepts: [] as CourseConceptItem[] })),
          listSourceLabels(cid).catch(() => ({ course_id: cid, labels: [] as SourceLabelItem[] })),
        ]);
        setCourse(courses.find((item) => item.id === cid) ?? null);
        setActiveExam(act);
        setHistory(hist);
        setTemplates(tpls);
        setPapers(pprs);
        setConcepts(cRes.concepts ?? []);
        setSourceLabels(lRes.labels ?? []);
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : t("exam.loadFailed"));
      } finally {
        setResolvedCourseId(cid);
      }
    },
    [isGuest, t],
  );

  useEffect(() => {
    if (!courseId || !roleReady) return;
    let active = true;
    void Promise.all([
      listCourseOverview(),
      isGuest ? Promise.resolve(getGuestActiveExam(courseId)) : getActiveExam(courseId),
      isGuest ? Promise.resolve(listGuestExamHistory(courseId)) : listExamHistory(courseId, 20),
      isGuest ? Promise.resolve([] as ExamTemplate[]) : listExamTemplates(courseId).catch(() => [] as ExamTemplate[]),
      listExamPapers(courseId).catch(() => [] as ExamPaperSummary[]),
      listCourseConcepts(courseId).catch(() => ({ concepts: [] as CourseConceptItem[] })),
      listSourceLabels(courseId).catch(() => ({ course_id: courseId, labels: [] as SourceLabelItem[] })),
    ])
      .then(([courses, act, hist, tpls, pprs, cRes, lRes]) => {
        if (!active) return;
        setCourse(courses.find((item) => item.id === courseId) ?? null);
        setActiveExam(act);
        setHistory(hist);
        setTemplates(tpls);
        setPapers(pprs);
        setConcepts(cRes.concepts ?? []);
        setSourceLabels(lRes.labels ?? []);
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

  const handleOpenHistoryReport = async (roundId: string) => {
    try {
      if (isGuest) {
        const rep = getGuestExamReport(courseId, roundId);
        if (!rep) {
          setError(t("exam.loadFailed"));
          return;
        }
        setSelectedReport(rep);
        return;
      }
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
            isGuest={isGuest}
            onReportUpdated={(next) => {
              setSelectedReport(next);
              if (isGuest) {
                setHistory(listGuestExamHistory(courseId));
              }
            }}
            onBack={() => {
              setSelectedReport(null);
              void refreshAll(courseId);
            }}
          />
        ) : activeExam ? (
          <ExamSession
            exam={activeExam}
            isGuest={isGuest}
            onSubmitted={(rep) => {
              setActiveExam(null);
              setSelectedReport(rep);
              if (isGuest) {
                setHistory(listGuestExamHistory(courseId));
              } else {
                void listExamHistory(courseId, 20).then(setHistory).catch(() => {});
              }
            }}
            onAbandoned={() => {
              setActiveExam(null);
              if (isGuest) {
                setHistory(listGuestExamHistory(courseId));
              } else {
                void listExamHistory(courseId, 20).then(setHistory).catch(() => {});
              }
            }}
          />
        ) : (
          <>
            {isGuest && (
              <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 px-3.5 py-2 text-xs text-muted-foreground">
                {t("exam.guestLocalNotice")}
              </div>
            )}
            {/* 标签切换栏：访客仅试卷库与记录；公开课学习者含试卷库/自由组卷/云端记录；作者含全部 4 标签 */}
            <div className="flex flex-wrap items-center gap-1.5 rounded-2xl border border-border/60 bg-muted/30 p-1.5">
              {(
                isGuest
                  ? ([
                      ["papers", t("exam.tabPapers"), FileText, papers.length],
                      ["history", t("exam.tabHistory"), History, history.length],
                    ] as const)
                  : !canEditCourse
                    ? ([
                        ["papers", t("exam.tabPapers"), FileText, papers.length],
                        ["free", t("exam.tabFreeForm"), Sparkles, null],
                        ["history", t("exam.tabHistory"), History, history.length],
                      ] as const)
                    : ([
                        ["papers", t("exam.tabPapers"), FileText, papers.length],
                        ["templates", t("exam.tabTemplates"), LayoutTemplate, templates.length],
                        ["free", t("exam.tabFreeForm"), Sparkles, null],
                        ["history", t("exam.tabHistory"), History, history.length],
                      ] as const)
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
              <PaperLibrary
                courseId={courseId}
                papers={papers}
                sourceLabels={sourceLabels}
                isGuest={isGuest}
                readOnly={!canEditCourse}
                onSourceLabelsUpdated={setSourceLabels}
                onPapersChanged={() => void refreshAll(courseId)}
                onExamStarted={(round) => {
                  setSelectedReport(null);
                  setActiveExam(round);
                }}
              />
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

            {!isGuest && tab === "free" && (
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
