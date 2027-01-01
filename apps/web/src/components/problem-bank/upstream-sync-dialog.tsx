"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  GitPullRequest,
  Loader2,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  getProblemSetUpstreamDiff,
  pullProblemSetUpstream,
  type UpstreamDiffResponse,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface UpstreamSyncDialogProps {
  open: boolean;
  problemSetId: string;
  onClose: () => void;
  onSynced: () => void;
}

/**
 * R9：Fork 上游差异对比与轻量勘误拉取弹窗。
 * 严格区分“新增内容”、“本地未改题安全勘误”与“本地已改题（已跳过保留）”，
 * 并优雅降级处理历史旧 Fork 与不可达上游源。
 */
export function UpstreamSyncDialog({
  open,
  problemSetId,
  onClose,
  onSynced,
}: UpstreamSyncDialogProps) {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const [loading, setLoading] = useState(false);
  const [pulling, setPulling] = useState(false);
  const [diff, setDiff] = useState<UpstreamDiffResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [pullNewSections, setPullNewSections] = useState(true);
  const [pullNewProblems, setPullNewProblems] = useState(true);
  const [applySafeErrata, setApplySafeErrata] = useState(true);

  const loadDiff = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await getProblemSetUpstreamDiff(problemSetId);
      setDiff(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : tRef.current("workshop.upstream.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [problemSetId]);

  useEffect(() => {
    if (open) {
      setPullNewSections(true);
      setPullNewProblems(true);
      setApplySafeErrata(true);
      void loadDiff();
    }
  }, [open, loadDiff]);

  if (!open) return null;

  const handlePull = async () => {
    if (!diff || diff.status !== "updates_available") return;
    setPulling(true);
    try {
      const res = await pullProblemSetUpstream(problemSetId, {
        pull_new_sections: pullNewSections,
        pull_new_problems: pullNewProblems,
        apply_safe_errata: applySafeErrata,
      });
      toast.success(
        tf("workshop.upstream.pullSuccess", {
          sections: res.sections_pulled,
          problems: res.problems_pulled,
          errata: res.errata_applied,
        }),
      );
      onSynced();
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("workshop.upstream.pullFailed"));
    } finally {
      setPulling(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      data-testid="upstream-sync-dialog"
    >
      <div className="w-full max-w-xl rounded-2xl border border-border bg-card shadow-2xl overflow-hidden flex flex-col max-h-[85vh]">
        <div className="flex items-center justify-between border-b border-border/60 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <GitPullRequest className="size-4 text-brand" />
            <h2 className="text-sm font-semibold text-foreground">
              {t("workshop.upstream.dialogTitle")}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-muted-foreground hover:bg-muted"
            aria-label={t("common.close")}
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4 text-xs">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-10 text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              {t("workshop.upstream.checking")}
            </div>
          ) : error ? (
            <div className="rounded-xl border border-destructive/30 bg-destructive/10 p-3 text-destructive">
              {error}
            </div>
          ) : !diff ? null : diff.status === "legacy_fork_no_lineage" ? (
            <div className="flex items-start gap-2.5 rounded-xl border border-amber-300/60 bg-amber-50/70 dark:bg-amber-950/20 p-3.5 text-amber-800 dark:text-amber-300">
              <AlertTriangle className="size-4 shrink-0 mt-0.5" />
              <div>
                <p className="font-medium">{t("workshop.upstream.legacyTitle")}</p>
                <p className="mt-1 text-[11px] opacity-90">{t("workshop.upstream.legacyDesc")}</p>
              </div>
            </div>
          ) : diff.status === "upstream_unavailable" ? (
            <div className="flex items-start gap-2.5 rounded-xl border border-amber-300/60 bg-amber-50/70 dark:bg-amber-950/20 p-3.5 text-amber-800 dark:text-amber-300">
              <ShieldAlert className="size-4 shrink-0 mt-0.5" />
              <div>
                <p className="font-medium">{t("workshop.upstream.unavailableTitle")}</p>
                <p className="mt-1 text-[11px] opacity-90">{t("workshop.upstream.unavailableDesc")}</p>
              </div>
            </div>
          ) : diff.status === "up_to_date" ? (
            <div className="space-y-3">
              <div className="flex items-center gap-2 rounded-xl border border-emerald-300/60 bg-emerald-50/60 dark:bg-emerald-950/20 p-3.5 text-emerald-700 dark:text-emerald-300">
                <CheckCircle2 className="size-4 shrink-0" />
                <span>{t("workshop.upstream.upToDate")}</span>
              </div>
              {diff.errata_skipped_local_modified.length > 0 && (
                <div className="rounded-xl border border-border/60 bg-muted/30 p-3 space-y-1.5">
                  <p className="font-medium text-foreground">
                    {tf("workshop.upstream.skippedLocalModified", {
                      count: diff.errata_skipped_local_modified.length,
                    })}
                  </p>
                  <ul className="space-y-1 text-[11px] text-muted-foreground list-disc pl-4">
                    {diff.errata_skipped_local_modified.slice(0, 6).map((item) => (
                      <li key={item.local_problem_id} className="truncate">
                        {item.question_preview}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          ) : diff.status === "updates_available" ? (
            <div className="space-y-3">
              {diff.forked_from_title && (
                <p className="text-muted-foreground">
                  {tf("workshop.upstream.sourceLabel", { title: diff.forked_from_title })}
                </p>
              )}

              {diff.summary.new_section_count > 0 && (
                <label className="flex items-start gap-2.5 rounded-xl border border-border/60 bg-muted/20 p-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pullNewSections}
                    onChange={(e) => setPullNewSections(e.target.checked)}
                    className="mt-0.5 rounded"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="font-medium text-foreground">
                      {tf("workshop.upstream.newSections", {
                        count: diff.summary.new_section_count,
                      })}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {diff.new_sections.slice(0, 8).map((s) => (
                        <span
                          key={s.upstream_section_id}
                          className="rounded-full bg-background border border-border/60 px-2 py-0.5 text-[11px]"
                        >
                          {s.section_type === "paper" ? "📄 " : "📁 "}
                          {s.title}
                        </span>
                      ))}
                    </div>
                  </div>
                </label>
              )}

              {diff.summary.new_problem_count > 0 && (
                <label className="flex items-start gap-2.5 rounded-xl border border-border/60 bg-muted/20 p-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={pullNewProblems}
                    onChange={(e) => setPullNewProblems(e.target.checked)}
                    className="mt-0.5 rounded"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="font-medium text-foreground">
                      {tf("workshop.upstream.newProblems", {
                        count: diff.summary.new_problem_count,
                      })}
                    </div>
                    <ul className="space-y-0.5 text-[11px] text-muted-foreground list-disc pl-4">
                      {diff.new_problems.slice(0, 5).map((p) => (
                        <li key={p.upstream_problem_id} className="truncate">
                          {p.question_preview}
                        </li>
                      ))}
                    </ul>
                  </div>
                </label>
              )}

              {diff.summary.errata_safe_count > 0 && (
                <label className="flex items-start gap-2.5 rounded-xl border border-emerald-300/60 bg-emerald-50/40 dark:bg-emerald-950/15 p-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={applySafeErrata}
                    onChange={(e) => setApplySafeErrata(e.target.checked)}
                    className="mt-0.5 rounded"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="font-medium text-emerald-800 dark:text-emerald-300">
                      {tf("workshop.upstream.safeErrata", {
                        count: diff.summary.errata_safe_count,
                      })}
                    </div>
                    <p className="text-[11px] text-muted-foreground">
                      {t("workshop.upstream.safeErrataHint")}
                    </p>
                  </div>
                </label>
              )}

              {diff.errata_skipped_local_modified.length > 0 && (
                <div className="rounded-xl border border-amber-300/50 bg-amber-50/40 dark:bg-amber-950/15 p-3 space-y-1">
                  <div className="font-medium text-amber-800 dark:text-amber-300">
                    {tf("workshop.upstream.skippedLocalModified", {
                      count: diff.errata_skipped_local_modified.length,
                    })}
                  </div>
                  <p className="text-[11px] text-muted-foreground">
                    {t("workshop.upstream.skippedLocalModifiedHint")}
                  </p>
                </div>
              )}

              {diff.existing_paper_changed_count > 0 && (
                <div className="rounded-xl border border-border/60 bg-muted/20 p-2.5 text-[11px] text-muted-foreground">
                  {tf("workshop.upstream.existingPapersUnchanged", {
                    count: diff.existing_paper_changed_count,
                  })}
                </div>
              )}
            </div>
          ) : null}
        </div>

        <div className="flex items-center justify-between border-t border-border/60 px-5 py-3 bg-muted/20">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => void loadDiff()}
            disabled={loading || pulling}
            className="gap-1.5 text-xs"
          >
            <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} />
            {t("common.refresh")}
          </Button>
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              {t("common.close")}
            </Button>
            {diff?.status === "updates_available" && (
              <Button
                type="button"
                size="sm"
                data-testid="upstream-sync-confirm-btn"
                disabled={
                  pulling ||
                  (!pullNewSections && !pullNewProblems && !applySafeErrata)
                }
                onClick={() => void handlePull()}
                className="gap-1.5"
              >
                {pulling && <Loader2 className="size-3.5 animate-spin" />}
                {t("workshop.upstream.pullBtn")}
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
