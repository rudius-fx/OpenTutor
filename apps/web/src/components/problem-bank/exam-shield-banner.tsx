"use client";

import { useState } from "react";
import { Lock, ShieldCheck, Unlock } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useT, useTF } from "@/lib/i18n-context";
import type { ShieldedPaperSummary } from "@/lib/api";

interface ExamShieldBannerProps {
  hiddenCount: number;
  shieldedPapers: ShieldedPaperSummary[];
  showingProtected: boolean;
  onToggleShowProtected: () => void;
  onTogglePaperShield?: (
    paper: ShieldedPaperSummary,
    override: "lock" | "unlock" | null,
  ) => Promise<void>;
}

export function ExamShieldBanner({
  hiddenCount,
  shieldedPapers,
  showingProtected,
  onToggleShowProtected,
  onTogglePaperShield,
}: ExamShieldBannerProps) {
  const t = useT();
  const tf = useTF();
  const [manageOpen, setManageOpen] = useState(false);
  const [busyPaperId, setBusyPaperId] = useState<string | null>(null);

  if (hiddenCount <= 0 && shieldedPapers.length === 0) return null;

  const totalShielded = shieldedPapers.reduce((acc, p) => acc + p.hidden_count, 0) || hiddenCount;

  const handleOverride = async (
    paper: ShieldedPaperSummary,
    override: "lock" | "unlock" | null,
  ) => {
    if (!onTogglePaperShield) return;
    setBusyPaperId(paper.paper_id);
    try {
      await onTogglePaperShield(paper, override);
    } finally {
      setBusyPaperId(null);
    }
  };

  return (
    <>
      <div
        data-testid="exam-shield-banner"
        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200/80 bg-amber-50/70 px-3.5 py-2.5 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200"
      >
        <div className="flex items-center gap-2 min-w-0">
          <Lock className="size-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
          <span className="truncate">
            {showingProtected
              ? tf("problemBank.shield.showingProtected", {
                  count: totalShielded,
                  papers: Math.max(1, shieldedPapers.length),
                })
              : tf("problemBank.shield.hiddenSummary", {
                  count: hiddenCount || totalShielded,
                  papers: Math.max(1, shieldedPapers.length),
                })}
          </span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 px-2.5 text-xs bg-background/80"
            onClick={onToggleShowProtected}
          >
            {showingProtected
              ? t("problemBank.shield.hideProtected")
              : t("problemBank.shield.showProtected")}
          </Button>
          {onTogglePaperShield && shieldedPapers.length > 0 && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2.5 text-xs"
              onClick={() => setManageOpen(true)}
            >
              {t("problemBank.shield.manage")}
            </Button>
          )}
        </div>
      </div>

      <Dialog open={manageOpen} onOpenChange={setManageOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4 text-amber-600" />
              {t("problemBank.shield.manageTitle")}
            </DialogTitle>
            <DialogDescription>{t("problemBank.shield.manageDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-2 max-h-72 overflow-y-auto py-1">
            {shieldedPapers.map((p) => (
              <div
                key={p.paper_id}
                className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="font-medium text-foreground truncate">{p.title}</div>
                  <div className="text-muted-foreground">
                    {tf("problemBank.shield.paperCountHint", { count: p.hidden_count })}
                  </div>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 shrink-0 gap-1 text-xs"
                  disabled={busyPaperId === p.paper_id}
                  onClick={() => void handleOverride(p, "unlock")}
                >
                  <Unlock className="size-3" />
                  {t("problemBank.shield.unlockForMe")}
                </Button>
              </div>
            ))}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" onClick={() => setManageOpen(false)}>
              {t("common.close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
