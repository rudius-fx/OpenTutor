"use client";

import { useEffect, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useT, useTF } from "@/lib/i18n-context";
import { getQuestionTypeLabel } from "@/lib/question-types";
import { batchArchiveProblems, type QuizProblem } from "@/lib/api";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { toast } from "sonner";

const VIRTUALIZE_THRESHOLD = 25;

interface QuizManageDialogProps {
  open: boolean;
  problems: QuizProblem[];
  onOpenChange: (open: boolean) => void;
  onBatchArchived: (archivedIds: string[]) => void;
}

export function QuizManageDialog({
  open,
  problems,
  onOpenChange,
  onBatchArchived,
}: QuizManageDialogProps) {
  const t = useT();
  const tf = useTF();
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [archiving, setArchiving] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) {
      setSelectedIds(new Set());
    }
  }, [open]);

  const allSelected = problems.length > 0 && selectedIds.size === problems.length;

  const toggleId = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const toggleAll = () => {
    setSelectedIds(allSelected ? new Set() : new Set(problems.map((p) => p.id)));
  };

  const handleArchiveSelected = async () => {
    if (selectedIds.size === 0 || archiving) return;
    setArchiving(true);
    try {
      const res = await batchArchiveProblems(Array.from(selectedIds));
      toast.success(tf("quiz.manage.archivedSuccess", { count: res.archived_count }));
      onBatchArchived(res.problem_ids);
      setSelectedIds(new Set());
      onOpenChange(false);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.delete.failed"));
    } finally {
      setArchiving(false);
    }
  };

  const shouldVirtualize = problems.length > VIRTUALIZE_THRESHOLD;
  const rowVirtualizer = useVirtualizer({
    count: shouldVirtualize ? problems.length : 0,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 74,
    overscan: 8,
    initialRect: { width: 620, height: 460 },
  });

  const renderRow = (item: QuizProblem, idx: number) => {
    const checked = selectedIds.has(item.id);
    const metadata = (item.problem_metadata ?? {}) as Record<string, unknown>;
    const concept = typeof metadata.core_concept === "string" ? metadata.core_concept : null;
    return (
      <label className="flex items-start gap-3 py-2.5 px-1 cursor-pointer hover:bg-muted/40 rounded-lg transition-colors">
        <input
          type="checkbox"
          checked={checked}
          onChange={() => toggleId(item.id)}
          className="mt-1 size-4 rounded border-border accent-primary shrink-0"
        />
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-xs font-semibold text-muted-foreground">#{idx + 1}</span>
            <Badge variant="outline" className="text-[10px]">
              {getQuestionTypeLabel(item.question_type, t)}
            </Badge>
            {concept ? (
              <Badge variant="secondary" className="text-[10px]">
                {concept}
              </Badge>
            ) : null}
          </div>
          <MarkdownRenderer
            content={item.question}
            inline
            className="text-xs text-foreground line-clamp-2"
          />
        </div>
      </label>
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] flex flex-col" data-testid="quiz-manage-dialog">
        <DialogHeader>
          <DialogTitle>{t("quiz.manage.title")}</DialogTitle>
          <DialogDescription>{t("quiz.manage.description")}</DialogDescription>
        </DialogHeader>

        <div className="flex items-center justify-between border-b border-border/60 pb-2 text-xs">
          <button
            type="button"
            onClick={toggleAll}
            className="font-medium text-brand hover:underline"
          >
            {allSelected ? t("quiz.manage.clearSelection") : t("quiz.manage.selectAll")}
          </button>
          <span className="text-muted-foreground">
            {tf("quiz.manage.selectedCount", { count: selectedIds.size, total: problems.length })}
          </span>
        </div>

        <div ref={scrollRef} className="flex-1 min-h-0 overflow-y-auto pr-1">
          {shouldVirtualize ? (
            <div
              style={{
                height: `${rowVirtualizer.getTotalSize()}px`,
                width: "100%",
                position: "relative",
              }}
            >
              {rowVirtualizer.getVirtualItems().map((virtualRow) => {
                const item = problems[virtualRow.index];
                if (!item) return null;
                return (
                  <div
                    key={item.id}
                    data-index={virtualRow.index}
                    ref={rowVirtualizer.measureElement}
                    style={{
                      position: "absolute",
                      top: 0,
                      left: 0,
                      width: "100%",
                      transform: `translateY(${virtualRow.start}px)`,
                    }}
                    className="border-b border-border/50"
                  >
                    {renderRow(item, virtualRow.index)}
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="divide-y divide-border/50">
              {problems.map((item, idx) => (
                <div key={item.id}>{renderRow(item, idx)}</div>
              ))}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={archiving}>
            {t("general.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={selectedIds.size === 0 || archiving}
            onClick={() => void handleArchiveSelected()}
          >
            {archiving
              ? t("quiz.manage.archiving")
              : tf("quiz.manage.archiveSelected", { count: selectedIds.size })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
