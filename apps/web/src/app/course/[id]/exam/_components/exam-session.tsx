"use client";

import { memo, useState, useEffect, useRef, useCallback } from "react";
import { AlertTriangle, Clock, Flag, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { QuestionInputRenderer } from "@/components/sections/practice/question-input-renderer";
import {
  abandonExam,
  gradeGuestExamPaper,
  submitExam,
  type ExamReport,
  type ExamRoundActive,
} from "@/lib/api";
import {
  abandonGuestActiveExam,
  clearGuestActiveExam,
  saveGuestExamReport,
} from "@/lib/guest-local-store";

interface ExamSessionProps {
  exam: ExamRoundActive;
  isGuest?: boolean;
  guestScopeKey?: string;
  submitExamFn?: typeof submitExam;
  abandonExamFn?: typeof abandonExam;
  gradeGuestFn?: typeof gradeGuestExamPaper;
  onSubmitted: (report: ExamReport) => void;
  onAbandoned: () => void;
}

function formatTimer(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const h = Math.floor(safe / 3600);
  const m = Math.floor((safe % 3600) / 60);
  const s = safe % 60;
  if (h > 0) {
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

/** 独立倒计时子组件：每秒刷新仅重渲染计时器，避免整份考卷与 KaTeX 公式每秒重渲染。 */
const ExamCountdownTimer = memo(function ExamCountdownTimer({
  initialRemainingSeconds,
  timeLimitMinutes,
  expiresAt,
  unlimitedLabel,
  onExpire,
}: {
  initialRemainingSeconds: number | null;
  timeLimitMinutes: number | null;
  expiresAt: string | null;
  unlimitedLabel: string;
  onExpire: () => void;
}) {
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(
    initialRemainingSeconds,
  );
  const onExpireRef = useRef(onExpire);
  onExpireRef.current = onExpire;

  useEffect(() => {
    setRemainingSeconds(initialRemainingSeconds);
  }, [initialRemainingSeconds, expiresAt]);

  useEffect(() => {
    if (timeLimitMinutes === null || !expiresAt) return;
    const expiresMs = new Date(expiresAt).getTime();
    const timer = window.setInterval(() => {
      const left = Math.max(0, Math.floor((expiresMs - Date.now()) / 1000));
      setRemainingSeconds(left);
      if (left <= 0) {
        window.clearInterval(timer);
        onExpireRef.current();
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [expiresAt, timeLimitMinutes]);

  if (remainingSeconds !== null) {
    return (
      <span
        className={`inline-flex items-center gap-1.5 font-mono font-semibold ${
          remainingSeconds <= 300 ? "text-destructive" : "text-foreground"
        }`}
      >
        <Clock className="size-4" />
        {formatTimer(remainingSeconds)}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <Clock className="size-4" />
      {unlimitedLabel}
    </span>
  );
});

export function ExamSession({
  exam,
  isGuest = false,
  guestScopeKey,
  submitExamFn = submitExam,
  abandonExamFn = abandonExam,
  gradeGuestFn = gradeGuestExamPaper,
  onSubmitted,
  onAbandoned,
}: ExamSessionProps) {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const storageKey = `opentutor:exam-draft:${exam.id}`;
  const effectiveGuestScope = guestScopeKey ?? exam.course_id ?? "";

  const [answers, setAnswers] = useState<Record<string, string>>(() => {
    if (typeof window === "undefined") return {};
    try {
      const raw = window.sessionStorage.getItem(storageKey);
      return raw ? (JSON.parse(raw) as Record<string, string>) : {};
    } catch {
      return {};
    }
  });
  const [currentIndex, setCurrentIndex] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [abandoning, setAbandoning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submittingRef = useRef(false);
  const answersRef = useRef(answers);
  useEffect(() => {
    answersRef.current = answers;
  }, [answers]);

  // 草稿持久化至 sessionStorage
  useEffect(() => {
    try {
      window.sessionStorage.setItem(storageKey, JSON.stringify(answers));
    } catch {
      // 忽略隐私模式配额错误
    }
  }, [answers, storageKey]);

  const handleSubmit = useCallback(async () => {
    if (submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const payload = exam.items.map((item) => ({
        problem_id: item.problem_id,
        user_answer: answersRef.current[item.problem_id] ?? "",
      }));
      let report: ExamReport;
      if (isGuest) {
        const targetPaperId = exam.paper_id ?? exam.section_id;
        if (!targetPaperId) {
          throw new Error(tRef.current("exam.guestMissingPaperId"));
        }
        report = await gradeGuestFn(targetPaperId, {
          round_id: exam.id,
          started_at: exam.created_at,
          duration_minutes: exam.time_limit_minutes,
          answers: payload,
        });
        if (effectiveGuestScope) {
          saveGuestExamReport(effectiveGuestScope, report);
          clearGuestActiveExam(effectiveGuestScope);
        }
      } else {
        report = await submitExamFn(exam.id, payload);
      }
      try {
        window.sessionStorage.removeItem(storageKey);
      } catch {
        // ignore
      }
      onSubmitted(report);
    } catch (err) {
      submittingRef.current = false;
      setSubmitting(false);
      setError(err instanceof Error ? err.message : tRef.current("exam.submitFailed"));
    }
  }, [
    effectiveGuestScope,
    exam.created_at,
    exam.id,
    exam.items,
    exam.paper_id,
    exam.section_id,
    exam.time_limit_minutes,
    gradeGuestFn,
    isGuest,
    onSubmitted,
    storageKey,
    submitExamFn,
  ]);

  const handleAbandon = async () => {
    if (abandoning || submittingRef.current) return;
    setAbandoning(true);
    setError(null);
    try {
      if (isGuest) {
        if (effectiveGuestScope) {
          abandonGuestActiveExam(effectiveGuestScope);
        }
      } else {
        await abandonExamFn(exam.id);
      }
      try {
        window.sessionStorage.removeItem(storageKey);
      } catch {
        // ignore
      }
      onAbandoned();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.abandonFailed"));
      setAbandoning(false);
    }
  };

  const setAnswer = (problemId: string, value: string) => {
    setAnswers((prev) => ({ ...prev, [problemId]: value }));
  };

  const toggleSelectAll = (problemId: string, optionKey: string) => {
    setAnswers((prev) => {
      const current = (prev[problemId] ?? "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const next = current.includes(optionKey)
        ? current.filter((k) => k !== optionKey)
        : [...current, optionKey].sort();
      return { ...prev, [problemId]: next.join(",") };
    });
  };

  const currentItem = exam.items[currentIndex] ?? exam.items[0];
  const answeredCount = exam.items.filter((it) => Boolean((answers[it.problem_id] ?? "").trim())).length;

  return (
    <div className="space-y-5">
      {/* 顶部计时与操作栏 */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border/60 bg-card/70 px-4 py-3">
        <div className="flex items-center gap-4 text-sm">
          <ExamCountdownTimer
            initialRemainingSeconds={exam.remaining_seconds}
            timeLimitMinutes={exam.time_limit_minutes}
            expiresAt={exam.expires_at}
            unlimitedLabel={t("exam.durationUnlimited")}
            onExpire={() => void handleSubmit()}
          />
          <span className="text-xs text-muted-foreground">
            {tf("exam.progressCount", { answered: answeredCount, total: exam.total_count })}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={handleAbandon}
            disabled={abandoning || submitting}
            className="text-muted-foreground hover:text-destructive gap-1"
          >
            <Flag className="size-3.5" />
            {t("exam.abandonBtn")}
          </Button>
          <Button size="sm" onClick={() => void handleSubmit()} disabled={submitting} className="gap-1.5">
            <Send className="size-3.5" />
            {submitting ? t("exam.submitting") : t("exam.submitExamBtn")}
          </Button>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          <AlertTriangle className="size-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 答题卡（有大题分组时按大题分块展示） */}
      {exam.sections && exam.sections.length > 0 ? (
        <div className="space-y-3 rounded-2xl border border-border/50 bg-card/40 p-3.5">
          {exam.paper_title && (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-foreground">{exam.paper_title}</span>
              {exam.total_points != null && (
                <span className="text-muted-foreground">
                  {tf("exam.paperTotalPointsTag", { points: exam.total_points })}
                </span>
              )}
            </div>
          )}
          <div className="space-y-2">
            {exam.sections.map((sec) => {
              const indices = sec.problem_ids
                .map((pid) => exam.items.findIndex((it) => it.problem_id === pid))
                .filter((idx) => idx >= 0);
              if (indices.length === 0) return null;
              return (
                <div key={sec.id} className="space-y-1">
                  <div className="text-[11px] font-medium text-muted-foreground">
                    {sec.title} · {tf("exam.pointsEach", { points: sec.points_per_question })}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {indices.map((idx) => {
                      const item = exam.items[idx];
                      const isAnswered = Boolean((answers[item.problem_id] ?? "").trim());
                      const isCurrent = idx === currentIndex;
                      return (
                        <button
                          key={item.problem_id}
                          type="button"
                          onClick={() => setCurrentIndex(idx)}
                          className={`size-8 rounded-lg text-xs font-medium transition-colors border ${
                            isCurrent
                              ? "border-brand bg-brand text-primary-foreground"
                              : isAnswered
                                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                                : "border-border bg-background text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          {idx + 1}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-1.5">
          {exam.items.map((item, idx) => {
            const isAnswered = Boolean((answers[item.problem_id] ?? "").trim());
            const isCurrent = idx === currentIndex;
            return (
              <button
                key={item.problem_id}
                type="button"
                onClick={() => setCurrentIndex(idx)}
                className={`size-8 rounded-lg text-xs font-medium transition-colors border ${
                  isCurrent
                    ? "border-brand bg-brand text-primary-foreground"
                    : isAnswered
                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                      : "border-border bg-background text-muted-foreground hover:text-foreground"
                }`}
              >
                {idx + 1}
              </button>
            );
          })}
        </div>
      )}

      {/* 当前题目卡片（考中严禁展示答案与解析） */}
      {currentItem && (
        <div className="rounded-2xl border border-border/60 bg-card/60 p-6 space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
            {currentItem.section_title && (
              <span className="rounded-md bg-brand/15 px-2 py-0.5 font-semibold text-brand">
                {currentItem.section_title}
              </span>
            )}
            <span className="rounded-md bg-muted px-2 py-0.5 font-medium text-foreground">
              #{currentIndex + 1} / {exam.total_count}
            </span>
            {currentItem.max_points != null && (
              <span className="rounded-md bg-amber-500/15 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                {tf("exam.pointsValue", { points: currentItem.max_points })}
              </span>
            )}
            <span className="rounded-md bg-muted px-2 py-0.5">
              {getQuestionTypeLabel(currentItem.question_type, t)}
            </span>
            {currentItem.difficulty_layer && (
              <span className="rounded-md bg-muted px-2 py-0.5">L{currentItem.difficulty_layer}</span>
            )}
            <span className="rounded-md bg-brand/10 px-2 py-0.5 text-brand">
              {t(`bank.priority.${currentItem.source_priority}`)}
            </span>
          </div>

          <div className="text-sm leading-relaxed text-foreground">
            <MarkdownRenderer content={currentItem.question} compact />
          </div>

          {/* 选项 / 输入区（统一走 QuestionInputRenderer 考场草稿模式） */}
          <QuestionInputRenderer
            questionType={currentItem.question_type}
            options={currentItem.options}
            singleValue={answers[currentItem.problem_id] || null}
            multiValue={(answers[currentItem.problem_id] ?? "")
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean)}
            textValue={answers[currentItem.problem_id] ?? ""}
            result={null}
            submitting={submitting}
            locked={false}
            hideSubmitButton
            fallbackMode="multiline"
            textPlaceholder={t("exam.answerPlaceholder")}
            onSingleSubmit={(val) => setAnswer(currentItem.problem_id, val)}
            onMultiToggle={(key) => toggleSelectAll(currentItem.problem_id, key)}
            onMultiSubmit={(val) => setAnswer(currentItem.problem_id, val)}
            onTextChange={(val) => setAnswer(currentItem.problem_id, val)}
            onTextSubmit={(val) => setAnswer(currentItem.problem_id, val)}
          />

          {/* 上一题 / 下一题 */}
          <div className="flex items-center justify-between pt-2">
            <Button
              variant="outline"
              size="sm"
              disabled={currentIndex <= 0}
              onClick={() => setCurrentIndex((i) => Math.max(0, i - 1))}
            >
              {t("exam.prevQuestion")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={currentIndex >= exam.items.length - 1}
              onClick={() => setCurrentIndex((i) => Math.min(exam.items.length - 1, i + 1))}
            >
              {t("exam.nextQuestion")}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
