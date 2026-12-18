"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import { AlertTriangle, CheckCircle2, Clock, Flag, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import {
  abandonExam,
  submitExam,
  type ExamReport,
  type ExamRoundActive,
} from "@/lib/api";

interface ExamSessionProps {
  exam: ExamRoundActive;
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

export function ExamSession({ exam, onSubmitted, onAbandoned }: ExamSessionProps) {
  const t = useT();
  const tf = useTF();
  const storageKey = `opentutor:exam-draft:${exam.id}`;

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
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(exam.remaining_seconds);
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
      const report = await submitExam(exam.id, payload);
      try {
        window.sessionStorage.removeItem(storageKey);
      } catch {
        // ignore
      }
      onSubmitted(report);
    } catch (err) {
      submittingRef.current = false;
      setSubmitting(false);
      setError(err instanceof Error ? err.message : t("exam.submitFailed"));
    }
  }, [exam.id, exam.items, onSubmitted, storageKey, t]);

  // 限时倒计时与归零自动交卷
  useEffect(() => {
    if (exam.time_limit_minutes === null || !exam.expires_at) return;
    const expiresMs = new Date(exam.expires_at).getTime();
    const timer = window.setInterval(() => {
      const left = Math.max(0, Math.floor((expiresMs - Date.now()) / 1000));
      setRemainingSeconds(left);
      if (left <= 0) {
        window.clearInterval(timer);
        void handleSubmit();
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [exam.expires_at, exam.time_limit_minutes, handleSubmit]);

  const handleAbandon = async () => {
    if (abandoning || submittingRef.current) return;
    setAbandoning(true);
    setError(null);
    try {
      await abandonExam(exam.id);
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
          {remainingSeconds !== null ? (
            <span
              className={`inline-flex items-center gap-1.5 font-mono font-semibold ${
                remainingSeconds <= 300 ? "text-destructive" : "text-foreground"
              }`}
            >
              <Clock className="size-4" />
              {formatTimer(remainingSeconds)}
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              <Clock className="size-4" />
              {t("exam.durationUnlimited")}
            </span>
          )}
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

          <div className="text-sm leading-relaxed whitespace-pre-wrap text-foreground">
            {currentItem.question}
          </div>

          {/* 选项 / 输入区 */}
          {currentItem.question_type === "tf" ? (
            <div className="flex gap-3">
              {["True", "False"].map((val) => {
                const selected = answers[currentItem.problem_id] === val;
                return (
                  <button
                    key={val}
                    type="button"
                    onClick={() => setAnswer(currentItem.problem_id, val)}
                    className={`flex-1 rounded-xl border px-4 py-3 text-sm font-medium transition-colors ${
                      selected
                        ? "border-brand bg-brand/10 text-brand"
                        : "border-border bg-background hover:bg-muted/50"
                    }`}
                  >
                    {val === "True" ? t("exam.tfTrue") : t("exam.tfFalse")}
                  </button>
                );
              })}
            </div>
          ) : currentItem.options && Object.keys(currentItem.options).length > 0 ? (
            <div className="space-y-2">
              {Object.entries(currentItem.options).map(([key, text]) => {
                const isMulti = currentItem.question_type === "select_all";
                const currentVal = answers[currentItem.problem_id] ?? "";
                const selected = isMulti
                  ? currentVal.split(",").map((s) => s.trim()).includes(key)
                  : currentVal === key;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() =>
                      isMulti
                        ? toggleSelectAll(currentItem.problem_id, key)
                        : setAnswer(currentItem.problem_id, key)
                    }
                    className={`flex w-full items-start gap-3 rounded-xl border px-4 py-3 text-left text-sm transition-colors ${
                      selected
                        ? "border-brand bg-brand/10 text-foreground"
                        : "border-border bg-background hover:bg-muted/50"
                    }`}
                  >
                    <span className="font-semibold text-brand shrink-0">{key}.</span>
                    <span className="whitespace-pre-wrap">{text}</span>
                    {selected && <CheckCircle2 className="ml-auto size-4 shrink-0 text-brand" />}
                  </button>
                );
              })}
            </div>
          ) : (
            <textarea
              rows={4}
              value={answers[currentItem.problem_id] ?? ""}
              onChange={(e) => setAnswer(currentItem.problem_id, e.target.value)}
              placeholder={t("exam.answerPlaceholder")}
              className="w-full rounded-xl border border-border bg-background p-3 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            />
          )}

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
