"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ArrowRightLeft, Copy, Plus } from "lucide-react";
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
  ApiError,
  listProblemSets,
  transferProblems,
  type ProblemSetSummary,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface AffectedPaperInfo {
  section_id: string;
  title: string;
  affected_count: number;
}

interface ProblemTransferDialogProps {
  open: boolean;
  mode: "copy" | "move";
  problemIds: string[];
  excludeSetId?: string;
  sourceCourseId?: string;
  onClose: () => void;
  onCompleted: () => void;
}

export function ProblemTransferDialog({
  open,
  mode,
  problemIds,
  excludeSetId,
  sourceCourseId,
  onClose,
  onCompleted,
}: ProblemTransferDialogProps) {
  const t = useT();
  const tf = useTF();
  const [sets, setSets] = useState<ProblemSetSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [useNewSet, setUseNewSet] = useState(false);
  const [targetSetId, setTargetSetId] = useState("");
  const [newSetTitle, setNewSetTitle] = useState("");
  const [mountToCourse, setMountToCourse] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [affectedPapers, setAffectedPapers] = useState<AffectedPaperInfo[] | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setAffectedPapers(null);
    setErrorMsg(null);
    setNewSetTitle("");
    setMountToCourse(Boolean(sourceCourseId));
    setLoading(true);
    void listProblemSets({ scope: "mine", limit: 100 })
      .then((res) => {
        const editable = res.items.filter(
          (s) => s.can_edit && (!excludeSetId || s.id !== excludeSetId),
        );
        setSets(editable);
        if (editable.length > 0) {
          setUseNewSet(false);
          setTargetSetId(editable[0].id);
        } else {
          setUseNewSet(true);
          setTargetSetId("");
        }
      })
      .catch(() => {
        setSets([]);
        setUseNewSet(true);
      })
      .finally(() => setLoading(false));
  }, [open, excludeSetId, sourceCourseId]);

  const submitTransfer = async (confirmDetach: boolean) => {
    setSubmitting(true);
    setErrorMsg(null);
    try {
      const res = await transferProblems({
        mode,
        problem_ids: problemIds,
        target_problem_set_id: useNewSet ? undefined : targetSetId,
        new_set_title: useNewSet ? newSetTitle.trim() : undefined,
        source_course_id: sourceCourseId,
        mount_target_to_course: Boolean(sourceCourseId && mountToCourse),
        confirm_detach_papers: confirmDetach,
      });
      toast.success(
        tf(
          mode === "move"
            ? "problemBank.transfer.moveSuccess"
            : "problemBank.transfer.copySuccess",
          {
            count: res.transferred_count,
            skipped: res.skipped_duplicate_count,
            title: res.target_problem_set_title,
          },
        ),
      );
      onCompleted();
      onClose();
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        err.details?.requires_paper_detach_confirmation &&
        Array.isArray(err.details.affected_papers)
      ) {
        setAffectedPapers(err.details.affected_papers as AffectedPaperInfo[]);
      } else {
        setErrorMsg(err instanceof Error ? err.message : t("common.actionFailed"));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {mode === "move" ? (
              <ArrowRightLeft className="size-4 text-brand" />
            ) : (
              <Copy className="size-4 text-brand" />
            )}
            {mode === "move"
              ? tf("problemBank.transfer.moveTitle", { count: problemIds.length })
              : tf("problemBank.transfer.copyTitle", { count: problemIds.length })}
          </DialogTitle>
          <DialogDescription>
            {mode === "move"
              ? t("problemBank.transfer.moveDesc")
              : t("problemBank.transfer.copyDesc")}
          </DialogDescription>
        </DialogHeader>

        {affectedPapers ? (
          <div className="space-y-3 rounded-xl border border-amber-300/80 bg-amber-50/70 p-3 text-xs dark:border-amber-800 dark:bg-amber-950/30">
            <div className="flex items-start gap-2 text-amber-900 dark:text-amber-200">
              <AlertTriangle className="size-4 shrink-0 mt-0.5 text-amber-600" />
              <div className="space-y-1">
                <div className="font-medium">{t("problemBank.transfer.detachConfirmTitle")}</div>
                <p className="text-muted-foreground">
                  {t("problemBank.transfer.detachConfirmDesc")}
                </p>
              </div>
            </div>
            <ul className="space-y-1 pl-6 list-disc text-foreground">
              {affectedPapers.map((ap) => (
                <li key={ap.section_id}>
                  {tf("problemBank.transfer.affectedPaperItem", {
                    title: ap.title,
                    count: ap.affected_count,
                  })}
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <div className="space-y-3 text-xs">
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                variant={!useNewSet ? "default" : "outline"}
                className="h-7 text-xs flex-1"
                disabled={sets.length === 0}
                onClick={() => setUseNewSet(false)}
              >
                {t("problemBank.transfer.existingSet")}
              </Button>
              <Button
                type="button"
                size="sm"
                variant={useNewSet ? "default" : "outline"}
                className="h-7 text-xs flex-1 gap-1"
                onClick={() => setUseNewSet(true)}
              >
                <Plus className="size-3" />
                {t("problemBank.transfer.newSet")}
              </Button>
            </div>

            {loading ? (
              <div className="py-3 text-center text-muted-foreground">{t("common.loading")}</div>
            ) : !useNewSet ? (
              <select
                value={targetSetId}
                onChange={(e) => setTargetSetId(e.target.value)}
                className="w-full rounded-lg border border-border bg-background px-2.5 py-2 text-xs"
              >
                {sets.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} ({s.problem_count})
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                value={newSetTitle}
                onChange={(e) => setNewSetTitle(e.target.value)}
                placeholder={t("problemBank.transfer.newSetPlaceholder")}
                className="w-full rounded-lg border border-border bg-background px-2.5 py-2 text-xs"
              />
            )}

            {sourceCourseId && (
              <label className="flex items-center gap-2 pt-1 text-foreground cursor-pointer">
                <input
                  type="checkbox"
                  checked={mountToCourse}
                  onChange={(e) => setMountToCourse(e.target.checked)}
                />
                <span>{t("problemBank.transfer.mountTargetToCourse")}</span>
              </label>
            )}
          </div>
        )}

        {errorMsg && (
          <div className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
            {errorMsg}
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" size="sm" onClick={onClose} disabled={submitting}>
            {t("common.cancel")}
          </Button>
          {affectedPapers ? (
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={submitting}
              onClick={() => void submitTransfer(true)}
            >
              {submitting ? t("common.saving") : t("problemBank.transfer.confirmDetachMove")}
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              disabled={submitting || (useNewSet ? !newSetTitle.trim() : !targetSetId)}
              onClick={() => void submitTransfer(false)}
            >
              {submitting
                ? t("common.saving")
                : mode === "move"
                  ? t("problemBank.transfer.confirmMove")
                  : t("problemBank.transfer.confirmCopy")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
