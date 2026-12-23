"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  deleteProblemSetSection,
  getProblemSetSectionDeletePreview,
  type ProblemSetSection,
  type SectionDeletePreview,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface SectionDeleteDialogProps {
  setId: string;
  section: ProblemSetSection | null;
  onClose: () => void;
  onDeleted: () => void;
}

export function SectionDeleteDialog({
  setId,
  section,
  onClose,
  onDeleted,
}: SectionDeleteDialogProps) {
  const t = useT();
  const tf = useTF();
  const [preview, setPreview] = useState<SectionDeletePreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [archiveExclusive, setArchiveExclusive] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (!section) return;
    setArchiveExclusive(false);
    setPreview(null);
    if (section.section_type !== "paper") return;
    let cancelled = false;
    setLoading(true);
    getProblemSetSectionDeletePreview(setId, section.id)
      .then((res) => {
        if (!cancelled) setPreview(res);
      })
      .catch(() => {
        if (!cancelled) setPreview(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [section, setId]);

  const handleConfirm = async () => {
    if (!section) return;
    setDeleting(true);
    try {
      await deleteProblemSetSection(setId, section.id, {
        archiveExclusiveProblems: section.section_type === "paper" && archiveExclusive,
      });
      toast.success(t("problemBank.sectionDelete.deleted"));
      onDeleted();
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setDeleting(false);
    }
  };

  const isPaper = section?.section_type === "paper";
  const exclusiveCount = preview?.exclusive_problem_count ?? 0;

  return (
    <Dialog open={Boolean(section)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <AlertTriangle className="size-4 text-destructive" />
            {isPaper
              ? t("problemBank.sectionDelete.paperTitle")
              : t("problemBank.sectionDelete.chapterTitle")}
          </DialogTitle>
          <DialogDescription>
            {section
              ? tf(
                  isPaper
                    ? "problemBank.sectionDelete.paperDesc"
                    : "problemBank.sectionDelete.chapterDesc",
                  { title: section.title },
                )
              : ""}
          </DialogDescription>
        </DialogHeader>

        {isPaper && (
          <div className="space-y-2 py-1 text-xs">
            <label className="flex items-start gap-2.5 rounded-lg border border-border p-3 cursor-pointer hover:bg-muted/40">
              <input
                type="radio"
                name="paper-delete-mode"
                checked={!archiveExclusive}
                onChange={() => setArchiveExclusive(false)}
                className="mt-0.5"
              />
              <div>
                <div className="font-medium text-foreground">
                  {t("problemBank.sectionDelete.keepProblemsTitle")}
                </div>
                <div className="text-muted-foreground mt-0.5">
                  {t("problemBank.sectionDelete.keepProblemsDesc")}
                </div>
              </div>
            </label>

            <label
              className={`flex items-start gap-2.5 rounded-lg border p-3 cursor-pointer ${
                exclusiveCount === 0 && !loading
                  ? "opacity-50 cursor-not-allowed border-border"
                  : "border-destructive/40 hover:bg-destructive/5"
              }`}
            >
              <input
                type="radio"
                name="paper-delete-mode"
                disabled={loading || exclusiveCount === 0}
                checked={archiveExclusive}
                onChange={() => setArchiveExclusive(true)}
                className="mt-0.5"
              />
              <div>
                <div className="font-medium text-foreground">
                  {loading
                    ? t("common.loading")
                    : tf("problemBank.sectionDelete.archiveExclusiveTitle", {
                        count: exclusiveCount,
                      })}
                </div>
                <div className="text-muted-foreground mt-0.5">
                  {t("problemBank.sectionDelete.archiveExclusiveDesc")}
                </div>
              </div>
            </label>
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" size="sm" onClick={onClose} disabled={deleting}>
            {t("common.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            onClick={() => void handleConfirm()}
            disabled={deleting}
            className="gap-1.5"
          >
            <Trash2 className="size-3.5" />
            {deleting ? t("common.deleting") : t("common.confirmDelete")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
