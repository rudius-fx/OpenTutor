"use client";

import { useEffect, useState, useCallback } from "react";
import { useParams } from "next/navigation";
import { WorkspaceHeader } from "@/components/shell/workspace-header";
import { useT } from "@/lib/i18n-context";
import {
  getActiveExam,
  getExamReport,
  listCourseOverview,
  listExamHistory,
  type Course,
  type ExamHistoryItem,
  type ExamReport,
  type ExamRoundActive,
} from "@/lib/api";
import { ExamBuilder } from "./_components/exam-builder";
import { ExamSession } from "./_components/exam-session";
import { ExamReportView } from "./_components/exam-report";

export default function CourseExamPage() {
  const params = useParams<{ id: string }>();
  const courseId = params?.id ?? "";
  const t = useT();

  const [course, setCourse] = useState<Course | null>(null);
  const [activeExam, setActiveExam] = useState<ExamRoundActive | null>(null);
  const [history, setHistory] = useState<ExamHistoryItem[]>([]);
  const [selectedReport, setSelectedReport] = useState<ExamReport | null>(null);
  const [resolvedCourseId, setResolvedCourseId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loading = Boolean(courseId) && resolvedCourseId !== courseId;

  const refreshAll = useCallback(async (cid: string) => {
    try {
      const [courses, act, hist] = await Promise.all([
        listCourseOverview(),
        getActiveExam(cid),
        listExamHistory(cid, 20),
      ]);
      setCourse(courses.find((item) => item.id === cid) ?? null);
      setActiveExam(act);
      setHistory(hist);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.loadFailed"));
    } finally {
      setResolvedCourseId(cid);
    }
  }, [t]);

  useEffect(() => {
    if (!courseId) return;
    let active = true;
    void Promise.all([
      listCourseOverview(),
      getActiveExam(courseId),
      listExamHistory(courseId, 20),
    ])
      .then(([courses, act, hist]) => {
        if (!active) return;
        setCourse(courses.find((item) => item.id === courseId) ?? null);
        setActiveExam(act);
        setHistory(hist);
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
  }, [courseId, t]);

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

      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-6 sm:px-6">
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
            onBack={() => {
              setSelectedReport(null);
              void refreshAll(courseId);
            }}
          />
        ) : activeExam ? (
          <ExamSession
            exam={activeExam}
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
          <ExamBuilder
            courseId={courseId}
            course={course}
            history={history}
            onCourseUpdated={setCourse}
            onExamStarted={(round) => {
              setSelectedReport(null);
              setActiveExam(round);
            }}
            onOpenHistoryReport={handleOpenHistoryReport}
          />
        )}
      </main>
    </div>
  );
}
