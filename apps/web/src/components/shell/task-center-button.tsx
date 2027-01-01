"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ListChecks, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { cancelAgentTask, listAgentTasks, type AgentTask } from "@/lib/api";
import { fetchRecentAgentTasks } from "@/lib/agent-tasks-dedup";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";
import {
  isTaskActive,
  TASK_CENTER_UPDATED_EVENT,
  TaskCenterDrawer,
} from "./task-center-drawer";

interface TaskCenterButtonProps {
  variant?: "icon" | "sidebar";
}

function isAuthBlockedError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const status = (err as { status?: number }).status;
  return status === 401 || status === 403;
}

export function TaskCenterButton({ variant = "icon" }: TaskCenterButtonProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const { isGuest, roleReady = true } = useAuthRole();
  const canPoll = roleReady && !isGuest;

  const [open, setOpen] = useState(false);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [loading, setLoading] = useState(false);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [authBlocked, setAuthBlocked] = useState(false);

  const prevStatusRef = useRef<Map<string, string>>(new Map());
  const initializedRef = useRef(false);

  const fetchTasks = useCallback(async (force = false) => {
    if (!canPoll || authBlocked) return;
    setLoading(true);
    try {
      const rows = force
        ? await listAgentTasks(undefined, 30)
        : await fetchRecentAgentTasks(30);
      if (initializedRef.current) {
        for (const item of rows) {
          const prev = prevStatusRef.current.get(item.id);
          if (prev && isTaskActive(prev) && !isTaskActive(item.status)) {
            if (item.status === "completed") {
              toast.success(item.summary || `${item.title} ${tRef.current("taskCenter.statusCompleted")}`);
            } else if (item.status === "failed") {
              toast.error(item.error_message || item.summary || `${item.title} ${tRef.current("taskCenter.statusFailed")}`);
            }
          } else if (prev && prev !== "pending_approval" && item.status === "pending_approval") {
            toast.info(item.summary || `${item.title} ${tRef.current("taskCenter.statusPendingApproval")}`);
          }
        }
      }
      const nextMap = new Map<string, string>();
      for (const item of rows) {
        nextMap.set(item.id, item.status);
      }
      prevStatusRef.current = nextMap;
      initializedRef.current = true;
      setTasks(rows);
    } catch (err) {
      if (isAuthBlockedError(err)) {
        setAuthBlocked(true);
      }
    } finally {
      setLoading(false);
    }
  }, [authBlocked, canPoll]);

  // 初次加载与外部任务触发事件监听
  useEffect(() => {
    if (!canPoll || authBlocked) return;
    void fetchTasks();
    const onExternalUpdate = () => {
      void fetchTasks(true);
    };
    window.addEventListener(TASK_CENTER_UPDATED_EVENT, onExternalUpdate);
    return () => {
      window.removeEventListener(TASK_CENTER_UPDATED_EVENT, onExternalUpdate);
    };
  }, [authBlocked, canPoll, fetchTasks]);

  const activeCount = tasks.filter((item) => isTaskActive(item.status)).length;

  // 仅当存在运行中任务或抽屉打开时才以 4s 频率轮询
  useEffect(() => {
    if (!canPoll || authBlocked) return;
    if (!open && activeCount === 0) return;
    const timer = window.setInterval(() => {
      void fetchTasks(true);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [activeCount, authBlocked, canPoll, fetchTasks, open]);

  const handleCancel = useCallback(
    async (taskId: string) => {
      setCancellingId(taskId);
      try {
        await cancelAgentTask(taskId);
        toast.info(t("taskCenter.cancelRequested"));
        await fetchTasks(true);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("taskCenter.cancelFailed"));
      } finally {
        setCancellingId(null);
      }
    },
    [fetchTasks, t],
  );

  if (!canPoll) {
    return null;
  }

  return (
    <>
      {variant === "sidebar" ? (
        <button
          type="button"
          onClick={() => {
            setOpen(true);
            void fetchTasks();
          }}
          className="px-3 py-2.5 rounded-xl text-sm text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors text-left flex items-center justify-between gap-2"
        >
          <span className="flex items-center gap-2">
            {activeCount > 0 ? (
              <Loader2 className="size-3.5 animate-spin text-brand" />
            ) : (
              <ListChecks className="size-3.5" />
            )}
            {t("taskCenter.title")}
          </span>
          {activeCount > 0 && (
            <span className="rounded-full bg-brand px-1.5 py-0.5 text-[10px] font-semibold text-brand-foreground">
              {activeCount}
            </span>
          )}
        </button>
      ) : (
        <button
          type="button"
          onClick={() => {
            setOpen(true);
            void fetchTasks();
          }}
          title={t("taskCenter.title")}
          aria-label={t("taskCenter.title")}
          className="relative p-2 rounded-xl text-muted-foreground hover:text-foreground hover:bg-muted transition-colors"
        >
          {activeCount > 0 ? (
            <Loader2 className="size-4 animate-spin text-brand" />
          ) : (
            <ListChecks className="size-4" />
          )}
          {activeCount > 0 && (
            <span className="absolute -top-0.5 -right-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-brand px-1 text-[10px] font-semibold text-brand-foreground">
              {activeCount}
            </span>
          )}
        </button>
      )}

      <TaskCenterDrawer
        open={open}
        onClose={() => setOpen(false)}
        tasks={tasks}
        loading={loading}
        cancellingId={cancellingId}
        onRefresh={() => void fetchTasks()}
        onCancel={(taskId) => void handleCancel(taskId)}
      />
    </>
  );
}
