"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronUp, Loader2, X } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import type { PendingSyncRunDetail, PendingSyncRunSummary } from "@/lib/api";

const INITIAL_GROUP_LIMIT = 6;

interface PendingSyncReviewDrawerProps {
  open: boolean;
  summary: PendingSyncRunSummary | null;
  detail: PendingSyncRunDetail | null;
  loading: boolean;
  error: string | null;
  acting: "apply" | "dismiss" | null;
  onClose: () => void;
  onApply: () => void;
  onDismiss: () => void;
}

function CollapsibleGroup<T>({
  title,
  items,
  emptyLabel,
  expandLabel,
  collapseLabel,
  renderItem,
  testId,
}: {
  title: string;
  items: T[];
  emptyLabel: string;
  expandLabel: (count: number) => string;
  collapseLabel: string;
  renderItem: (item: T, idx: number) => React.ReactNode;
  testId: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const overflow = Math.max(0, items.length - INITIAL_GROUP_LIMIT);
  const visibleItems = expanded || overflow === 0 ? items : items.slice(0, INITIAL_GROUP_LIMIT);

  return (
    <section className="space-y-2" data-testid={testId}>
      <div className="flex items-center justify-between">
        <h4 className="text-xs font-semibold text-foreground">{title}</h4>
        <Badge variant="secondary" className="text-[10px] tabular-nums">
          {items.length}
        </Badge>
      </div>
      {items.length === 0 ? (
        <p className="rounded-lg border border-border/60 bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
          {emptyLabel}
        </p>
      ) : (
        <>
          <ul className="space-y-1.5">{visibleItems.map((item, idx) => renderItem(item, idx))}</ul>
          {overflow > 0 && (
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              data-testid={`${testId}-toggle`}
              className="inline-flex items-center gap-1 text-xs text-brand hover:underline"
            >
              {expanded ? (
                <>
                  <ChevronUp className="size-3.5" />
                  {collapseLabel}
                </>
              ) : (
                <>
                  <ChevronDown className="size-3.5" />
                  {expandLabel(overflow)}
                </>
              )}
            </button>
          )}
        </>
      )}
    </section>
  );
}

export function PendingSyncReviewDrawer({
  open,
  summary,
  detail,
  loading,
  error,
  acting,
  onClose,
  onApply,
  onDismiss,
}: PendingSyncReviewDrawerProps) {
  const t = useT();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open || !summary) return null;

  const active = detail ?? summary;
  const formatReason = (reason: string, confidence?: number | null) => {
    if (reason === "low-confidence-with-references") {
      const pct = confidence != null ? Math.round(confidence * 100) : 0;
      return t("syncReview.reason.lowConfidence").replace("{pct}", String(pct));
    }
    if (reason === "cross-source-split-children") {
      return t("syncReview.reason.crossSourceSplit");
    }
    return t("syncReview.reason.unmatched");
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label={t("syncReview.drawerTitle")}
      data-testid="sync-review-drawer"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="flex h-screen w-full max-w-[500px] flex-col border-l border-border bg-card shadow-2xl">
        {/* 固定头部 */}
        <header className="shrink-0 border-b border-border px-5 py-4 flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <AlertTriangle className="size-4 shrink-0 text-amber-500" />
              <h3 className="text-sm font-semibold text-foreground truncate">
                {t("syncReview.drawerTitle")} · {active.source_file}
              </h3>
            </div>
            <p className="text-xs text-muted-foreground">{t("syncReview.drawerSubtitle")}</p>
            <p className="text-[11px] text-muted-foreground tabular-nums">
              {t("syncReview.summaryLine")
                .replace("{old}", String(active.old_count))
                .replace("{new}", String(active.new_count))
                .replace("{blockers}", String(active.blocker_count))
                .replace("{problems}", String(active.affected_problems))
                .replace("{concepts}", String(active.affected_concepts))
                .replace("{cards}", String(active.affected_cards))}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("general.close")}
            data-testid="sync-review-drawer-close"
            className="rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </header>

        {/* 主体三组结构化差异 */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-5">
          {!active.has_pending_payload && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              {t("syncReview.noPayloadHint")}
            </div>
          )}

          {loading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-xs text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              {t("syncReview.loadingDetail")}
            </div>
          ) : error ? (
            <div role="alert" className="rounded-xl border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
              {error}
            </div>
          ) : detail ? (
            <>
              <CollapsibleGroup
                key={`${detail.id}-sections`}
                testId="sync-review-group-sections"
                title={t("syncReview.group.sections")}
                items={detail.sections}
                emptyLabel={t("syncReview.group.empty")}
                expandLabel={(cnt) => t("syncReview.expandMore").replace("{count}", String(cnt))}
                collapseLabel={t("syncReview.collapse")}
                renderItem={(sec, idx) => (
                  <li
                    key={`${sec.old_node_id}-${idx}`}
                    className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 text-xs space-y-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-foreground truncate">{sec.title}</span>
                      <Badge variant="outline" className="shrink-0 text-[10px]">
                        {formatReason(sec.reason, sec.confidence)}
                      </Badge>
                    </div>
                    <p className="text-[11px] text-muted-foreground tabular-nums">
                      {sec.problems} 题 · {sec.knowledge} 知识点 · {sec.cards} 闪卡
                    </p>
                  </li>
                )}
              />

              <CollapsibleGroup
                key={`${detail.id}-problems`}
                testId="sync-review-group-problems"
                title={t("syncReview.group.problems")}
                items={detail.problems}
                emptyLabel={t("syncReview.group.empty")}
                expandLabel={(cnt) => t("syncReview.expandMore").replace("{count}", String(cnt))}
                collapseLabel={t("syncReview.collapse")}
                renderItem={(prob) => (
                  <li
                    key={prob.id}
                    className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 text-xs space-y-1"
                  >
                    <MarkdownRenderer
                      content={prob.question}
                      inline
                      className="text-foreground line-clamp-2"
                    />
                    <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
                      <span className="truncate">{prob.chapter_title ?? "—"}</span>
                      <Badge variant="secondary" className="shrink-0 text-[10px]">
                        {prob.action === "relink"
                          ? t("syncReview.problemAction.relink")
                          : t("syncReview.problemAction.reconcile")}
                      </Badge>
                    </div>
                  </li>
                )}
              />

              <CollapsibleGroup
                key={`${detail.id}-concepts`}
                testId="sync-review-group-concepts"
                title={t("syncReview.group.concepts")}
                items={detail.concepts}
                emptyLabel={t("syncReview.group.empty")}
                expandLabel={(cnt) => t("syncReview.expandMore").replace("{count}", String(cnt))}
                collapseLabel={t("syncReview.collapse")}
                renderItem={(concept) => (
                  <li
                    key={concept.id}
                    className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 text-xs space-y-0.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-foreground truncate">{concept.name}</span>
                      <span className="text-[11px] text-muted-foreground truncate">
                        {concept.chapter_title ?? "—"}
                      </span>
                    </div>
                    {concept.source_anchor && (
                      <p className="text-[11px] text-muted-foreground line-clamp-1">
                        {concept.source_anchor}
                      </p>
                    )}
                  </li>
                )}
              />
            </>
          ) : null}
        </div>

        {/* 固定底部操作栏 */}
        <footer className="shrink-0 border-t border-border px-5 py-3 flex items-center justify-end gap-2 bg-card">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={acting !== null}
            onClick={onDismiss}
            data-testid="sync-review-drawer-dismiss"
          >
            {acting === "dismiss" ? t("syncReview.dismissing") : t("syncReview.dismiss")}
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={acting !== null || !active.has_pending_payload}
            onClick={onApply}
            data-testid="sync-review-drawer-apply"
          >
            {acting === "apply" ? (
              <Loader2 className="size-3.5 mr-1 animate-spin" />
            ) : (
              <Check className="size-3.5 mr-1" />
            )}
            {acting === "apply" ? t("syncReview.applying") : t("syncReview.apply")}
          </Button>
        </footer>
      </div>
    </div>
  );
}
