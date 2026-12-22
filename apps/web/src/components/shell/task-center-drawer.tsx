"use client";

import { useEffect } from "react";
import Link from "next/link";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  ExternalLink,
  ListChecks,
  Loader2,
  RefreshCw,
  Square,
  X,
  XCircle,
} from "lucide-react";
import type { AgentTask } from "@/lib/api";
import { useT } from "@/lib/i18n-context";

export const TASK_CENTER_UPDATED_EVENT = "opentutor:tasks-updated";
export const OPEN_IMPORT_JOB_EVENT = "opentutor:open-import-job";

export interface OpenImportJobEventDetail {
  courseId?: string | null;
  problemSetId?: string | null;
  jobId: string;
}

export function parseImportJobFromActionUrl(url: string): OpenImportJobEventDetail | null {
  try {
    const parsed = new URL(url, "http://localhost");
    const jobId = parsed.searchParams.get("importJob")?.trim();
    if (!jobId) return null;
    const courseMatch = parsed.pathname.match(/^\/course\/([^/]+)\/bank\/?$/);
    if (courseMatch?.[1]) {
      return { courseId: decodeURIComponent(courseMatch[1]), problemSetId: null, jobId };
    }
    const setMatch = parsed.pathname.match(/^\/sets\/([^/]+)\/?$/);
    if (setMatch?.[1]) {
      return { courseId: null, problemSetId: decodeURIComponent(setMatch[1]), jobId };
    }
    if (/^\/sets\/?$/.test(parsed.pathname)) {
      return { courseId: null, problemSetId: null, jobId };
    }
    return null;
  } catch {
    return null;
  }
}

export function notifyTaskCenterUpdated(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(TASK_CENTER_UPDATED_EVENT));
  }
}

export function isTaskActive(status: string): boolean {
  return (
    status === "running" ||
    status === "queued" ||
    status === "resuming" ||
    status === "cancel_requested" ||
    status === "pending_approval"
  );
}

interface TaskCenterDrawerProps {
  open: boolean;
  onClose: () => void;
  tasks: AgentTask[];
  loading: boolean;
  cancellingId: string | null;
  onRefresh: () => void;
  onCancel: (taskId: string) => void;
}

function getActionUrl(task: AgentTask): string | null {
  const meta = task.metadata_json;
  if (meta && typeof meta.action_url === "string" && meta.action_url.startsWith("/")) {
    return meta.action_url;
  }
  if (task.course_id) {
    return `/course/${task.course_id}/bank`;
  }
  return null;
}

function getChunkProgress(task: AgentTask): { completed: number; total: number } | null {
  const meta = task.metadata_json;
  if (!meta) return null;
  const total = typeof meta.total_chunks === "number" ? meta.total_chunks : 0;
  const completed = typeof meta.completed_chunks === "number" ? meta.completed_chunks : 0;
  if (total <= 0) return null;
  return { completed: Math.min(completed, total), total };
}

export function TaskCenterDrawer({
  open,
  onClose,
  tasks,
  loading,
  cancellingId,
  onRefresh,
  onCancel,
}: TaskCenterDrawerProps) {
  const t = useT();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const activeTasks = tasks.filter((item) => isTaskActive(item.status));
  const historyTasks = tasks.filter((item) => !isTaskActive(item.status));

  const renderStatusBadge = (status: string) => {
    switch (status) {
      case "running":
      case "resuming":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-brand/10 px-2 py-0.5 text-[11px] font-medium text-brand">
            <Loader2 className="size-3 animate-spin" />
            {t("taskCenter.statusRunning")}
          </span>
        );
      case "queued":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
            <Clock className="size-3" />
            {t("taskCenter.statusQueued")}
          </span>
        );
      case "pending_approval":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
            <AlertCircle className="size-3" />
            {t("taskCenter.statusPendingApproval")}
          </span>
        );
      case "completed":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
            <CheckCircle2 className="size-3" />
            {t("taskCenter.statusCompleted")}
          </span>
        );
      case "failed":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-destructive/15 px-2 py-0.5 text-[11px] font-medium text-destructive">
            <AlertCircle className="size-3" />
            {t("taskCenter.statusFailed")}
          </span>
        );
      case "cancelled":
      case "cancel_requested":
        return (
          <span className="inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
            <XCircle className="size-3" />
            {t("taskCenter.statusCancelled")}
          </span>
        );
      default:
        return (
          <span className="inline-flex items-center rounded-full bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
            {status}
          </span>
        );
    }
  };

  const renderTaskCard = (task: AgentTask) => {
    const progress = getChunkProgress(task);
    const actionUrl = getActionUrl(task);
    const canCancel =
      task.status === "running" ||
      task.status === "queued" ||
      task.status === "resuming" ||
      task.status === "pending_approval";
    const showProgress =
      progress !== null && isTaskActive(task.status) && task.status !== "pending_approval";
    const pct = progress ? Math.round((progress.completed / progress.total) * 100) : null;

    return (
      <div
        key={task.id}
        className="rounded-xl border border-border/70 bg-background/70 p-3 space-y-2"
      >
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <p className="text-xs font-semibold text-foreground truncate" title={task.title}>
              {task.title}
            </p>
            {task.summary && (
              <p className="mt-0.5 text-[11px] text-muted-foreground line-clamp-2">
                {task.summary}
              </p>
            )}
            {task.status === "failed" && task.error_message && task.error_message !== task.summary && (
              <p className="mt-0.5 text-[11px] text-destructive line-clamp-2">
                {task.error_message}
              </p>
            )}
          </div>
          <div className="shrink-0">{renderStatusBadge(task.status)}</div>
        </div>

        {showProgress && progress && (
          <div className="space-y-1">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="h-full bg-brand transition-all duration-300"
                style={{ width: `${Math.max(5, pct ?? 0)}%` }}
              />
            </div>
            <div className="flex justify-between text-[10px] text-muted-foreground">
              <span>
                {progress.completed} / {progress.total}
              </span>
              <span>{pct}%</span>
            </div>
          </div>
        )}

        <div className="flex items-center justify-between gap-2 pt-0.5">
          <span className="text-[10px] text-muted-foreground">
            {task.updated_at || task.created_at
              ? new Date(task.updated_at || task.created_at || "").toLocaleTimeString([], {
                  hour: "2-digit",
                  minute: "2-digit",
                })
              : ""}
          </span>
          <div className="flex items-center gap-2">
            {canCancel && (
              <button
                type="button"
                disabled={cancellingId === task.id}
                onClick={() => onCancel(task.id)}
                className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-0.5 text-[11px] text-muted-foreground hover:text-destructive hover:border-destructive/40 transition-colors disabled:opacity-50"
              >
                <Square className="size-2.5" />
                {t("taskCenter.cancel")}
              </button>
            )}
            {actionUrl && (
              <Link
                href={actionUrl}
                onClick={() => {
                  const detail = parseImportJobFromActionUrl(actionUrl);
                  if (detail && typeof window !== "undefined") {
                    window.dispatchEvent(
                      new CustomEvent<OpenImportJobEventDetail>(OPEN_IMPORT_JOB_EVENT, { detail }),
                    );
                  }
                  onClose();
                }}
                className="inline-flex items-center gap-1 rounded-md bg-muted/80 px-2 py-0.5 text-[11px] font-medium text-foreground hover:bg-muted transition-colors"
              >
                <ExternalLink className="size-2.5" />
                {t("taskCenter.openResult")}
              </Link>
            )}
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div
        className="fixed inset-0 bg-black/30 backdrop-blur-[1px]"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={t("taskCenter.title")}
        className="relative z-10 flex h-full w-full max-w-sm flex-col border-l border-border bg-card shadow-2xl"
      >
        <div className="flex items-center justify-between border-b border-border/70 px-4 py-3">
          <div className="flex items-center gap-2">
            <ListChecks className="size-4 text-brand" />
            <h2 className="text-sm font-semibold text-foreground">{t("taskCenter.title")}</h2>
            {activeTasks.length > 0 && (
              <span className="rounded-full bg-brand/15 px-1.5 py-0.5 text-[10px] font-semibold text-brand">
                {activeTasks.length}
              </span>
            )}
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={onRefresh}
              disabled={loading}
              aria-label={t("taskCenter.refresh")}
              title={t("taskCenter.refresh")}
              className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors disabled:opacity-50"
            >
              <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label={t("taskCenter.close")}
              className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
            >
              <X className="size-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-5">
          {tasks.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-12 text-center text-muted-foreground">
              <ListChecks className="size-8 opacity-30 mb-2" />
              <p className="text-xs font-medium">{t("taskCenter.empty")}</p>
              <p className="mt-1 text-[11px] opacity-80">{t("taskCenter.emptyHint")}</p>
            </div>
          ) : (
            <>
              {activeTasks.length > 0 && (
                <section className="space-y-2">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                    {t("taskCenter.sectionActive")} ({activeTasks.length})
                  </h3>
                  <div className="space-y-2">{activeTasks.map(renderTaskCard)}</div>
                </section>
              )}

              {historyTasks.length > 0 && (
                <section className="space-y-2">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                    {t("taskCenter.sectionHistory")} ({historyTasks.length})
                  </h3>
                  <div className="space-y-2">{historyTasks.map(renderTaskCard)}</div>
                </section>
              )}
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
