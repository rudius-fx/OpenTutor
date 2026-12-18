"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ChevronLeft, ChevronRight } from "lucide-react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import {
  applyPendingSyncRun,
  dismissPendingSyncRun,
  getPendingSyncRunDetail,
  listPendingSyncRuns,
  type PendingSyncRunDetail,
  type PendingSyncRunSummary,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { PendingSyncReviewDrawer } from "./pending-sync-review-drawer";

interface PendingSyncReviewCardProps {
  courseId: string;
  onApplied?: () => void;
}

export function PendingSyncReviewCard({ courseId, onApplied }: PendingSyncReviewCardProps) {
  const t = useT();
  const [items, setItems] = useState<PendingSyncRunSummary[]>([]);
  const [activeIndex, setActiveIndex] = useState(0);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [detail, setDetail] = useState<PendingSyncRunDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [acting, setActing] = useState<"apply" | "dismiss" | null>(null);
  const detailReqIdRef = useRef(0);
  const tRef = useRef(t);
  tRef.current = t;

  const loadPending = useCallback(async () => {
    try {
      const res = await listPendingSyncRuns(courseId);
      setItems(res.items);
      setActiveIndex((prev) => (prev >= res.items.length ? 0 : prev));
    } catch {
      // 静默降级，不阻塞课程页加载
    }
  }, [courseId]);

  useEffect(() => {
    void loadPending();
  }, [loadPending]);

  const current = items[activeIndex] ?? null;
  const currentId = current?.id ?? null;

  const loadDetail = useCallback(
    async (runId: string) => {
      const reqId = ++detailReqIdRef.current;
      setDetailLoading(true);
      setDetailError(null);
      try {
        const res = await getPendingSyncRunDetail(courseId, runId);
        if (reqId === detailReqIdRef.current) {
          setDetail(res);
        }
      } catch (err) {
        if (reqId === detailReqIdRef.current) {
          setDetailError(err instanceof Error ? err.message : tRef.current("syncReview.loadDetailFailed"));
        }
      } finally {
        if (reqId === detailReqIdRef.current) {
          setDetailLoading(false);
        }
      }
    },
    [courseId],
  );

  useEffect(() => {
    if (drawerOpen && currentId) {
      setDetail(null);
      void loadDetail(currentId);
    }
  }, [drawerOpen, currentId, loadDetail]);

  const handleApply = async () => {
    if (!current || !current.has_pending_payload || acting !== null) return;
    setActing("apply");
    try {
      const res = await applyPendingSyncRun(courseId, current.id);
      toast.success(
        t("syncReview.applySuccess")
          .replace("{file}", res.source_file)
          .replace("{updated}", String(res.nodes_updated))
          .replace("{inserted}", String(res.nodes_inserted)),
      );
      setDrawerOpen(false);
      setDetail(null);
      await loadPending();
      onApplied?.();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("syncReview.applyFailed"));
    } finally {
      setActing(null);
    }
  };

  const handleDismiss = async () => {
    if (!current || acting !== null) return;
    setActing("dismiss");
    try {
      const res = await dismissPendingSyncRun(courseId, current.id);
      toast.success(t("syncReview.dismissSuccess").replace("{file}", res.source_file));
      setDrawerOpen(false);
      setDetail(null);
      await loadPending();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("syncReview.dismissFailed"));
    } finally {
      setActing(null);
    }
  };

  if (!current) return null;

  return (
    <>
      {/* D7 常驻待审卡片：紧凑 3 行摘要 ≈96px、不滚动、固定操作按钮 */}
      <div
        className="rounded-xl border border-amber-500/40 bg-amber-500/5 px-4 py-2.5 flex flex-col gap-1.5"
        data-testid="pending-sync-review-card"
      >
        {/* 第 1 行：徽标 + 文件名 + 多条切换 */}
        <div className="flex items-center justify-between gap-2 min-w-0">
          <div className="flex items-center gap-2 min-w-0">
            <Badge
              variant="outline"
              className="shrink-0 border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-[11px]"
            >
              <AlertTriangle className="size-3 mr-1" />
              {t("syncReview.badge")}
            </Badge>
            <span className="text-xs font-medium text-foreground truncate">
              {current.source_file}
            </span>
          </div>
          {items.length > 1 && (
            <div className="flex items-center gap-1 shrink-0 text-[11px] text-muted-foreground">
              <button
                type="button"
                aria-label="Previous"
                onClick={() => setActiveIndex((i) => (i - 1 + items.length) % items.length)}
                className="rounded p-0.5 hover:bg-muted"
              >
                <ChevronLeft className="size-3.5" />
              </button>
              <span className="tabular-nums">
                {t("syncReview.countIndicator")
                  .replace("{current}", String(activeIndex + 1))
                  .replace("{total}", String(items.length))}
              </span>
              <button
                type="button"
                aria-label="Next"
                onClick={() => setActiveIndex((i) => (i + 1) % items.length)}
                className="rounded p-0.5 hover:bg-muted"
              >
                <ChevronRight className="size-3.5" />
              </button>
            </div>
          )}
        </div>

        {/* 第 2 行：一句话差异摘要 */}
        <p className="text-xs text-muted-foreground truncate tabular-nums">
          {t("syncReview.summaryLine")
            .replace("{old}", String(current.old_count))
            .replace("{new}", String(current.new_count))
            .replace("{blockers}", String(current.blocker_count))
            .replace("{problems}", String(current.affected_problems))
            .replace("{concepts}", String(current.affected_concepts))
            .replace("{cards}", String(current.affected_cards))}
        </p>

        {/* 第 3 行：固定操作按钮 */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] text-amber-700 dark:text-amber-300 truncate">
            {!current.has_pending_payload ? t("syncReview.noPayloadHint") : ""}
          </span>
          <div className="flex items-center gap-1.5 shrink-0">
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 px-2.5 text-xs"
              data-testid="sync-review-open-drawer-btn"
              onClick={() => setDrawerOpen(true)}
            >
              {t("syncReview.viewDetail")}
            </Button>
            <Button
              type="button"
              size="sm"
              className="h-7 px-2.5 text-xs"
              data-testid="sync-review-apply-btn"
              disabled={acting !== null || !current.has_pending_payload}
              onClick={() => void handleApply()}
            >
              {acting === "apply" ? t("syncReview.applying") : t("syncReview.apply")}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 px-2 text-xs text-muted-foreground"
              data-testid="sync-review-dismiss-btn"
              disabled={acting !== null}
              onClick={() => void handleDismiss()}
            >
              {acting === "dismiss" ? t("syncReview.dismissing") : t("syncReview.dismiss")}
            </Button>
          </div>
        </div>
      </div>

      <PendingSyncReviewDrawer
        open={drawerOpen}
        summary={current}
        detail={detail}
        loading={detailLoading}
        error={detailError}
        acting={acting}
        onClose={() => setDrawerOpen(false)}
        onApply={() => void handleApply()}
        onDismiss={() => void handleDismiss()}
      />
    </>
  );
}
