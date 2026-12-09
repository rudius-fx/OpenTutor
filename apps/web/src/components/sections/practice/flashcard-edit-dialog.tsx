"use client";

import { useEffect, useState } from "react";
import { useT } from "@/lib/i18n-context";
import { updateFlashcard, type Flashcard, type LectorFlashcard } from "@/lib/api";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";

interface FlashcardEditDialogProps {
  open: boolean;
  card: (Flashcard | LectorFlashcard) | null;
  onOpenChange: (open: boolean) => void;
  onSaved: (updated: Flashcard) => void;
}

export function FlashcardEditDialog({
  open,
  card,
  onOpenChange,
  onSaved,
}: FlashcardEditDialogProps) {
  const t = useT();
  const [front, setFront] = useState("");
  const [back, setBack] = useState("");
  const [difficulty, setDifficulty] = useState<"easy" | "medium" | "hard">("medium");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!card) return;
    setFront(card.front ?? "");
    setBack(card.back ?? "");
    const rawDiff = (card.difficulty ?? "medium").toLowerCase();
    setDifficulty(rawDiff === "easy" || rawDiff === "hard" ? rawDiff : "medium");
  }, [card]);

  const handleSave = async () => {
    if (!card || !card.batch_id || card.card_index === undefined || saving) return;
    const trimmedFront = front.trim();
    const trimmedBack = back.trim();
    if (!trimmedFront || !trimmedBack) {
      toast.error(t("flashcard.edit.required"));
      return;
    }

    setSaving(true);
    try {
      const updated = await updateFlashcard(card.batch_id, card.card_index, {
        front: trimmedFront,
        back: trimmedBack,
        difficulty,
      });
      toast.success(t("flashcard.edit.saved"));
      onSaved(updated);
      onOpenChange(false);
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.edit.failed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="flashcard-edit-dialog">
        <DialogHeader>
          <DialogTitle>{t("flashcard.edit.title")}</DialogTitle>
          <DialogDescription>{t("flashcard.edit.description")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <label className="block space-y-1.5 text-sm">
            <span className="font-medium text-foreground">{t("flashcard.front")}</span>
            <textarea
              value={front}
              onChange={(e) => setFront(e.target.value)}
              rows={3}
              className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
            />
          </label>

          <label className="block space-y-1.5 text-sm">
            <span className="font-medium text-foreground">{t("flashcard.back")}</span>
            <textarea
              value={back}
              onChange={(e) => setBack(e.target.value)}
              rows={3}
              className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
            />
          </label>

          <label className="block space-y-1.5 text-sm">
            <span className="font-medium text-foreground">{t("flashcard.edit.difficultyLabel")}</span>
            <select
              value={difficulty}
              onChange={(e) => setDifficulty(e.target.value as "easy" | "medium" | "hard")}
              className="h-9 w-full rounded-md border border-border bg-background px-3 text-sm"
            >
              <option value="easy">{t("quiz.difficulty.easy")}</option>
              <option value="medium">{t("quiz.difficulty.medium")}</option>
              <option value="hard">{t("quiz.difficulty.hard")}</option>
            </select>
          </label>
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            {t("general.cancel")}
          </Button>
          <Button type="button" onClick={() => void handleSave()} disabled={saving}>
            {saving ? t("settings.saving") : t("flashcard.edit.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
