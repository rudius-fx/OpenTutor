"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Info,
  Loader2,
  Pencil,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT, useTF } from "@/lib/i18n-context";
import type {
  ApplySolutionFixesResponse,
  AuditSolutionItem,
  AuditSolutionStatus,
  AuditSolutionsResponse,
  SolutionFixItemPayload,
} from "@/lib/api";

export interface SolutionAuditDialogProps {
  open: boolean;
  problemIds: string[];
  onClose: () => void;
  auditSolutions: (problemIds: string[]) => Promise<AuditSolutionsResponse>;
  applySolutionFixes: (fixes: SolutionFixItemPayload[]) => Promise<ApplySolutionFixesResponse>;
  onApplied: (updatedIds: string[]) => void;
}

interface ItemDraft {
  applyAnswer: boolean;
  applyExplanation: boolean;
  answerValue: string;
  explanationValue: string;
  answerEdited: boolean;
  explanationEdited: boolean;
  editOpen: boolean;
  applied: boolean;
  error?: string;
}

type StatusFilter = "all" | AuditSolutionStatus;

const STATUS_ORDER: Record<AuditSolutionStatus, number> = {
  needs_fix: 0,
  uncertain: 1,
  ok: 2,
};

function splitAnswerKeys(raw: string | null | undefined): Set<string> {
  if (!raw) return new Set();
  return new Set(
    raw
      .split(/[,/;|]/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean),
  );
}

export function SolutionAuditDialog({
  open,
  problemIds,
  onClose,
  auditSolutions,
  applySolutionFixes,
  onApplied,
}: SolutionAuditDialogProps) {
  const t = useT();
  const tf = useTF();

  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [result, setResult] = useState<AuditSolutionsResponse | null>(null);
  const [drafts, setDrafts] = useState<Record<string, ItemDraft>>({});
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [applying, setApplying] = useState(false);
  const [runNonce, setRunNonce] = useState(0);

  const idsKey = useMemo(() => problemIds.join(","), [problemIds]);

  const initDrafts = useCallback((items: AuditSolutionItem[]) => {
    const next: Record<string, ItemDraft> = {};
    for (const item of items) {
      const answerVal = item.suggested_correct_answer ?? item.current_correct_answer ?? "";
      const explVal = item.suggested_explanation ?? item.current_explanation ?? "";
      const isCoding = item.question_type.toLowerCase() === "coding";
      const canApplyAns = item.status === "needs_fix" && item.answer_changed && (isCoding || answerVal.trim().length > 0);
      const canApplyExpl = item.status === "needs_fix" && item.explanation_changed && explVal.trim().length > 0;
      next[item.problem_id] = {
        applyAnswer: canApplyAns,
        applyExplanation: canApplyExpl,
        answerValue: answerVal,
        explanationValue: explVal,
        answerEdited: false,
        explanationEdited: false,
        editOpen: false,
        applied: false,
      };
    }
    setDrafts(next);
  }, []);

  useEffect(() => {
    if (!open || problemIds.length === 0) return;
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    setResult(null);
    setDrafts({});
    setStatusFilter("all");

    auditSolutions(problemIds)
      .then((res) => {
        if (cancelled) return;
        setResult(res);
        initDrafts(res.items);
      })
      .catch((err) => {
        if (cancelled) return;
        setLoadError(err instanceof Error ? err.message : t("problemBank.audit.loadFailed"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, idsKey, runNonce]);

  const sortedItems = useMemo(() => {
    if (!result) return [];
    return [...result.items].sort((a, b) => STATUS_ORDER[a.status] - STATUS_ORDER[b.status]);
  }, [result]);

  const visibleItems = useMemo(() => {
    if (statusFilter === "all") return sortedItems;
    return sortedItems.filter((item) => item.status === statusFilter);
  }, [sortedItems, statusFilter]);

  const pendingFixes = useMemo<SolutionFixItemPayload[]>(() => {
    if (!result) return [];
    const list: SolutionFixItemPayload[] = [];
    for (const item of result.items) {
      const d = drafts[item.problem_id];
      if (!d || d.applied) continue;
      const isCoding = item.question_type.toLowerCase() === "coding";
      const applyAns = d.applyAnswer && (isCoding || d.answerValue.trim().length > 0);
      const applyExpl = d.applyExplanation && d.explanationValue.trim().length > 0;
      if (!applyAns && !applyExpl) continue;
      list.push({
        problem_id: item.problem_id,
        apply_answer: applyAns,
        correct_answer: applyAns ? d.answerValue : null,
        answer_edited: d.answerEdited,
        apply_explanation: applyExpl,
        explanation: applyExpl ? d.explanationValue : null,
        explanation_edited: d.explanationEdited,
      });
    }
    return list;
  }, [result, drafts]);

  const updateDraft = (problemId: string, updater: (prev: ItemDraft) => ItemDraft) => {
    setDrafts((prev) => {
      const current = prev[problemId];
      if (!current) return prev;
      return { ...prev, [problemId]: updater(current) };
    });
  };

  const handleApply = async () => {
    if (pendingFixes.length === 0 || applying) return;
    setApplying(true);
    try {
      const res = await applySolutionFixes(pendingFixes);
      const updatedSet = new Set(res.updated_ids);
      const errMap = new Map<string, string>();
      for (const rawErr of res.errors) {
        const sepIdx = rawErr.indexOf(":");
        if (sepIdx > 0) {
          const pid = rawErr.slice(0, sepIdx).trim();
          const msg = rawErr.slice(sepIdx + 1).trim();
          errMap.set(pid, msg || rawErr);
        }
      }

      if (res.updated_count > 0) {
        onApplied(res.updated_ids);
      }

      if (res.errors.length === 0) {
        toast.success(tf("problemBank.audit.applySuccess", { count: res.updated_count }));
        onClose();
      } else {
        // 保留弹窗，标记已成功项为“已应用”并在失败卡片展示错误
        setDrafts((prev) => {
          const next = { ...prev };
          for (const pid of Object.keys(next)) {
            if (updatedSet.has(pid)) {
              next[pid] = {
                ...next[pid],
                applied: true,
                applyAnswer: false,
                applyExplanation: false,
                error: undefined,
              };
            } else if (errMap.has(pid)) {
              next[pid] = {
                ...next[pid],
                error: errMap.get(pid),
              };
            }
          }
          return next;
        });
        toast.warning(
          tf("problemBank.audit.applyPartialError", {
            updated: res.updated_count,
            failed: res.errors.length,
          }),
        );
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("problemBank.audit.applyFailed"));
    } finally {
      setApplying(false);
    }
  };

  const isAllExternalEmpty =
    Boolean(result) && result!.checked_count === 0 && result!.skipped_external_count > 0;

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen && !applying) onClose();
      }}
    >
      <DialogContent className="sm:max-w-4xl max-h-[88vh] flex flex-col overflow-hidden p-0">
        <DialogHeader className="px-6 pt-5 pb-3 border-b border-border shrink-0">
          <DialogTitle className="flex items-center gap-2 text-base">
            <ShieldCheck className="size-4 text-brand" />
            {t("problemBank.audit.title")}
          </DialogTitle>
          <DialogDescription className="text-xs">
            {tf("problemBank.audit.subtitle", { count: problemIds.length })}
          </DialogDescription>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto px-6 py-4 space-y-4">
          {loading ? (
            <div className="flex flex-col items-center justify-center py-14 text-center space-y-3">
              <Loader2 className="size-7 animate-spin text-brand" />
              <div className="text-sm font-medium text-foreground">
                {tf("problemBank.audit.loading", { count: problemIds.length })}
              </div>
              <p className="text-xs text-muted-foreground max-w-md">
                {t("problemBank.audit.loadingHint")}
              </p>
            </div>
          ) : loadError ? (
            <div className="rounded-xl border border-destructive/30 bg-destructive/5 p-5 text-center space-y-3">
              <XCircle className="size-6 text-destructive mx-auto" />
              <div className="text-sm font-medium text-destructive">{loadError}</div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="gap-1.5"
                onClick={() => setRunNonce((n) => n + 1)}
              >
                <RefreshCw className="size-3.5" />
                {t("common.retry")}
              </Button>
            </div>
          ) : isAllExternalEmpty ? (
            <div className="rounded-xl border border-amber-300/60 bg-amber-50/50 dark:bg-amber-950/20 p-6 text-center space-y-2">
              <Info className="size-6 text-amber-600 mx-auto" />
              <div className="text-sm font-medium text-foreground">
                {t("problemBank.audit.allExternalTitle")}
              </div>
              <p className="text-xs text-muted-foreground max-w-md mx-auto">
                {tf("problemBank.audit.allExternalDesc", {
                  count: result!.skipped_external_count,
                })}
              </p>
            </div>
          ) : result ? (
            <>
              {/* 顶部汇总与状态筛选 Tab */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  {(
                    [
                      { key: "all", label: tf("problemBank.audit.tabAll", { count: result.checked_count }) },
                      {
                        key: "needs_fix",
                        label: tf("problemBank.audit.tabNeedsFix", { count: result.needs_fix_count }),
                      },
                      {
                        key: "uncertain",
                        label: tf("problemBank.audit.tabUncertain", { count: result.uncertain_count }),
                      },
                      { key: "ok", label: tf("problemBank.audit.tabOk", { count: result.ok_count }) },
                    ] as Array<{ key: StatusFilter; label: string }>
                  ).map((tab) => (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setStatusFilter(tab.key)}
                      className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                        statusFilter === tab.key
                          ? "bg-brand text-white"
                          : "bg-muted/60 text-muted-foreground hover:bg-muted"
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                {result.skipped_external_count > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-md bg-amber-500/10 px-2 py-1 text-[11px] text-amber-700 dark:text-amber-400">
                    <Info className="size-3" />
                    {tf("problemBank.audit.skippedExternalHint", {
                      count: result.skipped_external_count,
                    })}
                  </span>
                )}
              </div>

              {visibleItems.length === 0 ? (
                <div className="rounded-xl border border-border bg-muted/20 p-8 text-center text-xs text-muted-foreground">
                  {t("problemBank.audit.emptyTab")}
                </div>
              ) : (
                <div className="space-y-3">
                  {visibleItems.map((item, idx) => {
                    const draft = drafts[item.problem_id];
                    if (!draft) return null;
                    const isCoding = item.question_type.toLowerCase() === "coding";
                    const canCheckAnswer = !draft.applied && (isCoding || draft.answerValue.trim().length > 0);
                    const canCheckExplanation = !draft.applied && draft.explanationValue.trim().length > 0;
                    const oldKeys = splitAnswerKeys(item.current_correct_answer);
                    const newKeys = splitAnswerKeys(draft.answerValue);
                    const optionEntries = item.options
                      ? Object.entries(item.options).sort(([a], [b]) => a.localeCompare(b))
                      : [];

                    return (
                      <div
                        key={item.problem_id}
                        className={`rounded-xl border p-4 space-y-3 ${
                          draft.applied
                            ? "border-emerald-300/70 bg-emerald-50/30 dark:bg-emerald-950/10 opacity-80"
                            : item.status === "needs_fix"
                              ? "border-rose-300/70 dark:border-rose-900/60 bg-card"
                              : item.status === "uncertain"
                                ? "border-amber-300/70 dark:border-amber-900/60 bg-card"
                                : "border-border bg-card/60"
                        }`}
                      >
                        {/* 卡片头：序号 + 题型 + 状态徽章 */}
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-semibold text-muted-foreground">#{idx + 1}</span>
                            <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                              {t(`bank.type.${item.question_type}`) || item.question_type}
                            </span>
                            {draft.applied ? (
                              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                                <CheckCircle2 className="size-3" />
                                {t("problemBank.audit.statusApplied")}
                              </span>
                            ) : item.status === "needs_fix" ? (
                              <span className="inline-flex items-center gap-1 rounded-full bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-700 dark:text-rose-400">
                                <XCircle className="size-3" />
                                {t("problemBank.audit.statusNeedsFix")}
                              </span>
                            ) : item.status === "uncertain" ? (
                              <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-400">
                                <AlertTriangle className="size-3" />
                                {t("problemBank.audit.statusUncertain")}
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                                <CheckCircle2 className="size-3" />
                                {t("problemBank.audit.statusOk")}
                              </span>
                            )}
                          </div>

                          {/* 勾选应用开关与微调折叠按钮 */}
                          {!draft.applied && (
                            <div className="flex flex-wrap items-center gap-3 text-xs">
                              <label
                                className={`inline-flex items-center gap-1.5 select-none ${
                                  canCheckAnswer ? "cursor-pointer" : "opacity-50 cursor-not-allowed"
                                }`}
                              >
                                <input
                                  type="checkbox"
                                  disabled={!canCheckAnswer}
                                  checked={draft.applyAnswer}
                                  onChange={(e) =>
                                    updateDraft(item.problem_id, (prev) => ({
                                      ...prev,
                                      applyAnswer: e.target.checked,
                                    }))
                                  }
                                />
                                {t("problemBank.audit.applyAnswer")}
                              </label>
                              <label
                                className={`inline-flex items-center gap-1.5 select-none ${
                                  canCheckExplanation ? "cursor-pointer" : "opacity-50 cursor-not-allowed"
                                }`}
                              >
                                <input
                                  type="checkbox"
                                  disabled={!canCheckExplanation}
                                  checked={draft.applyExplanation}
                                  onChange={(e) =>
                                    updateDraft(item.problem_id, (prev) => ({
                                      ...prev,
                                      applyExplanation: e.target.checked,
                                    }))
                                  }
                                />
                                {t("problemBank.audit.applyExplanation")}
                              </label>
                              <Button
                                type="button"
                                size="sm"
                                variant="ghost"
                                className="h-6 px-2 text-[11px] gap-1"
                                onClick={() =>
                                  updateDraft(item.problem_id, (prev) => ({
                                    ...prev,
                                    editOpen: !prev.editOpen,
                                  }))
                                }
                              >
                                <Pencil className="size-3" />
                                {t("problemBank.audit.editSuggestion")}
                                {draft.editOpen ? (
                                  <ChevronUp className="size-3" />
                                ) : (
                                  <ChevronDown className="size-3" />
                                )}
                              </Button>
                            </div>
                          )}
                        </div>

                        {/* 单题写回错误信息 */}
                        {draft.error && (
                          <div className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                            {draft.error}
                          </div>
                        )}

                        {/* 题干与客观题选项 */}
                        <div className="rounded-lg bg-muted/30 px-3.5 py-2.5 text-sm space-y-2">
                          <MarkdownRenderer content={item.question} compact />
                          {optionEntries.length > 0 && (
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1.5 border-t border-border/60">
                              {optionEntries.map(([key, val]) => {
                                const upperKey = key.toUpperCase();
                                const isOld = oldKeys.has(upperKey);
                                const isNew =
                                  item.status === "needs_fix" &&
                                  (item.answer_changed || draft.answerEdited) &&
                                  newKeys.has(upperKey);
                                return (
                                  <div
                                    key={key}
                                    className={`flex items-start gap-1.5 rounded-md border px-2 py-1 text-xs ${
                                      isNew
                                        ? "border-emerald-400/70 bg-emerald-50/70 dark:bg-emerald-950/30"
                                        : isOld && item.status === "needs_fix" && item.answer_changed
                                          ? "border-rose-300/70 bg-rose-50/50 dark:bg-rose-950/20"
                                          : "border-border/60 bg-background/60"
                                    }`}
                                  >
                                    <span className="font-semibold shrink-0">{key}.</span>
                                    <div className="min-w-0 flex-1">
                                      <MarkdownRenderer content={val} compact />
                                    </div>
                                  </div>
                                );
                              })}
                            </div>
                          )}
                        </div>

                        {/* 诊断问题列表 */}
                        {item.issues.length > 0 && (
                          <ul className="rounded-lg border border-amber-300/50 bg-amber-50/40 dark:bg-amber-950/20 px-3.5 py-2 text-xs space-y-1 text-foreground">
                            {item.issues.map((issue, i) => (
                              <li key={i} className="flex items-start gap-1.5">
                                <span className="text-amber-600 shrink-0">•</span>
                                <span>{issue}</span>
                              </li>
                            ))}
                          </ul>
                        )}

                        {/* 新旧对比区（needs_fix 或用户主动编辑时展开） */}
                        {(item.status === "needs_fix" || draft.editOpen || draft.answerEdited || draft.explanationEdited) && (
                          <div className="space-y-2.5">
                            {(item.answer_changed || draft.answerEdited || draft.applyAnswer) && (
                              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                                <div className="rounded-lg border border-border/70 bg-muted/20 p-2.5 space-y-1">
                                  <div className="text-[11px] font-medium text-muted-foreground">
                                    {t("problemBank.audit.currentAnswer")}
                                  </div>
                                  <div className="text-xs">
                                    <MarkdownRenderer
                                      content={item.current_correct_answer || t("bank.detail.noAnswer")}
                                      compact
                                    />
                                  </div>
                                </div>
                                <div className="rounded-lg border border-emerald-300/70 dark:border-emerald-800/60 bg-emerald-50/40 dark:bg-emerald-950/20 p-2.5 space-y-1">
                                  <div className="text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                                    {t("problemBank.audit.suggestedAnswer")}
                                  </div>
                                  <div className="text-xs">
                                    <MarkdownRenderer
                                      content={draft.answerValue || t("bank.detail.noAnswer")}
                                      compact
                                    />
                                  </div>
                                </div>
                              </div>
                            )}

                            {(item.explanation_changed || draft.explanationEdited || draft.applyExplanation) && (
                              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                                <div className="rounded-lg border border-border/70 bg-muted/20 p-2.5 space-y-1">
                                  <div className="text-[11px] font-medium text-muted-foreground">
                                    {t("problemBank.audit.currentExplanation")}
                                  </div>
                                  <div className="text-xs">
                                    <MarkdownRenderer
                                      content={item.current_explanation || t("bank.detail.noExplanation")}
                                      compact
                                    />
                                  </div>
                                </div>
                                <div className="rounded-lg border border-emerald-300/70 dark:border-emerald-800/60 bg-emerald-50/40 dark:bg-emerald-950/20 p-2.5 space-y-1">
                                  <div className="text-[11px] font-medium text-emerald-700 dark:text-emerald-400">
                                    {t("problemBank.audit.suggestedExplanation")}
                                  </div>
                                  <div className="text-xs">
                                    <MarkdownRenderer
                                      content={draft.explanationValue || t("bank.detail.noExplanation")}
                                      compact
                                    />
                                  </div>
                                </div>
                              </div>
                            )}
                          </div>
                        )}

                        {/* 行内微调编辑框 */}
                        {draft.editOpen && !draft.applied && (
                          <div className="rounded-lg border border-border bg-muted/15 p-3 space-y-2.5">
                            <div>
                              <label className="block text-[11px] font-medium text-muted-foreground mb-1">
                                {t("problemBank.audit.editAnswerLabel")}
                              </label>
                              <textarea
                                rows={2}
                                value={draft.answerValue}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  updateDraft(item.problem_id, (prev) => ({
                                    ...prev,
                                    answerValue: val,
                                    answerEdited: true,
                                    applyAnswer:
                                      !isCoding && val.trim().length === 0 ? false : prev.applyAnswer,
                                    error: undefined,
                                  }));
                                }}
                                className="w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-brand"
                              />
                            </div>
                            <div>
                              <label className="block text-[11px] font-medium text-muted-foreground mb-1">
                                {t("problemBank.audit.editExplanationLabel")}
                              </label>
                              <textarea
                                rows={4}
                                value={draft.explanationValue}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  updateDraft(item.problem_id, (prev) => ({
                                    ...prev,
                                    explanationValue: val,
                                    explanationEdited: true,
                                    applyExplanation:
                                      val.trim().length === 0 ? false : prev.applyExplanation,
                                    error: undefined,
                                  }));
                                }}
                                className="w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-brand"
                              />
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : null}
        </div>

        <DialogFooter className="px-6 py-3 border-t border-border shrink-0 flex items-center justify-between gap-2">
          <div className="text-xs text-muted-foreground">
            {result && !isAllExternalEmpty
              ? tf("problemBank.audit.selectedToApply", { count: pendingFixes.length })
              : ""}
          </div>
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="sm" disabled={applying} onClick={onClose}>
              {t("common.close")}
            </Button>
            {!loading && !loadError && result && !isAllExternalEmpty && (
              <Button
                type="button"
                size="sm"
                disabled={applying || pendingFixes.length === 0}
                onClick={() => void handleApply()}
                className="gap-1.5"
              >
                {applying && <Loader2 className="size-3.5 animate-spin" />}
                {tf("problemBank.audit.applyBtn", { count: pendingFixes.length })}
              </Button>
            )}
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
