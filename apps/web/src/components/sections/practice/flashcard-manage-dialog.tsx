"use client";

import { useEffect, useState } from "react";
import { useT, useTF } from "@/lib/i18n-context";
import {
  batchArchiveFlashcards,
  type Flashcard,
  type FlashcardRef,
  type LectorFlashcard,
} from "@/lib/api";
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

interface FlashcardManageDialogProps {
  open: boolean;
  cards: (Flashcard | LectorFlashcard)[];
  onOpenChange: (open: boolean) => void;
  onBatchArchived: (archivedRefs: FlashcardRef[]) => void;
}

function refKey(batchId: string, cardIndex: number): string {
  return `${batchId}:${cardIndex}`;
}

export function FlashcardManageDialog({
  open,
  cards,
  onOpenChange,
  onBatchArchived,
}: FlashcardManageDialogProps) {
  const t = useT();
  const tf = useTF();
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [archiving, setArchiving] = useState(false);

  const persistedCards = cards.filter(
    (c): c is (Flashcard | LectorFlashcard) & { batch_id: string; card_index: number } =>
      Boolean(c.batch_id) && c.card_index !== undefined,
  );

  useEffect(() => {
    if (!open) setSelectedKeys([]);
  }, [open]);

  const allSelected = persistedCards.length > 0 && selectedKeys.length === persistedCards.length;

  const toggleKey = (key: string) => {
    setSelectedKeys((prev) =>
      prev.includes(key) ? prev.filter((item) => item !== key) : [...prev, key],
    );
  };

  const toggleAll = () => {
    setSelectedKeys(
      allSelected ? [] : persistedCards.map((c) => refKey(c.batch_id, c.card_index)),
    );
  };

  const handleArchiveSelected = async () => {
    if (selectedKeys.length === 0 || archiving) return;
    const refs: FlashcardRef[] = persistedCards
      .filter((c) => selectedKeys.includes(refKey(c.batch_id, c.card_index)))
      .map((c) => ({ batch_id: c.batch_id, card_index: c.card_index }));
    if (refs.length === 0) return;

    setArchiving(true);
    try {
      const res = await batchArchiveFlashcards(refs);
      toast.success(tf("flashcard.manage.archivedSuccess", { count: res.archived_count }));
      onBatchArchived(res.items);
      setSelectedKeys([]);
      onOpenChange(false);
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.delete.failed"));
    } finally {
      setArchiving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] flex flex-col" data-testid="flashcard-manage-dialog">
        <DialogHeader>
          <DialogTitle>{t("flashcard.manage.title")}</DialogTitle>
          <DialogDescription>{t("flashcard.manage.description")}</DialogDescription>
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
            {tf("flashcard.manage.selectedCount", { count: selectedKeys.length, total: persistedCards.length })}
          </span>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-border/50 pr-1">
          {persistedCards.map((card, idx) => {
            const key = refKey(card.batch_id, card.card_index);
            const checked = selectedKeys.includes(key);
            return (
              <label
                key={key}
                className="flex items-start gap-3 py-2.5 px-1 cursor-pointer hover:bg-muted/40 rounded-lg transition-colors"
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => toggleKey(key)}
                  className="mt-1 size-4 rounded border-border accent-primary shrink-0"
                />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-semibold text-muted-foreground">#{idx + 1}</span>
                    {card.difficulty ? (
                      <Badge variant="outline" className="text-[10px]">
                        {card.difficulty}
                      </Badge>
                    ) : null}
                  </div>
                  <MarkdownRenderer
                    content={card.front}
                    inline
                    className="text-xs font-medium text-foreground line-clamp-2"
                  />
                  <MarkdownRenderer
                    content={card.back}
                    inline
                    className="text-xs text-muted-foreground line-clamp-1"
                  />
                </div>
              </label>
            );
          })}
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={archiving}>
            {t("general.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={selectedKeys.length === 0 || archiving}
            onClick={() => void handleArchiveSelected()}
          >
            {archiving
              ? t("quiz.manage.archiving")
              : tf("quiz.manage.archiveSelected", { count: selectedKeys.length })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
