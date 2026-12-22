"use client";

import { useEffect, useState } from "react";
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
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";
import {
  listProblemSets,
  publishDraftExamPaperToSet,
  publishSavedExamPaperToSet,
  type ExamPaperSectionInput,
  type ProblemSetSummary,
  type PublishPaperToSetResponse,
} from "@/lib/api";

export interface PublishToSetDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  courseId: string;
  savedPaperId?: string | null;
  defaultPaperTitle: string;
  defaultDurationMinutes?: number | null;
  defaultSourceLabel?: string | null;
  draftSections?: ExamPaperSectionInput[];
  onPublished?: (res: PublishPaperToSetResponse) => void;
}

export function PublishToSetDialog({
  open,
  onOpenChange,
  courseId,
  savedPaperId,
  defaultPaperTitle,
  defaultDurationMinutes,
  defaultSourceLabel,
  draftSections,
  onPublished,
}: PublishToSetDialogProps) {
  const t = useT();
  const tf = useTF();
  const { isAdmin } = useAuthRole();

  const [targetType, setTargetType] = useState<"existing" | "new">("new");
  const [myPastPaperSets, setMyPastPaperSets] = useState<ProblemSetSummary[]>([]);
  const [loadingSets, setLoadingSets] = useState(false);

  const [targetSetId, setTargetSetId] = useState("");
  const [newSetTitle, setNewSetTitle] = useState("");
  const [newSetDescription, setNewSetDescription] = useState("");
  const [newSetVisibility, setNewSetVisibility] = useState<
    "private" | "internal_public" | "guest_public"
  >("private");

  const [paperTitle, setPaperTitle] = useState(defaultPaperTitle);
  const [durationMinutes, setDurationMinutes] = useState(
    defaultDurationMinutes != null ? String(defaultDurationMinutes) : "120",
  );
  const [year, setYear] = useState("");
  const [sourceLabel, setSourceLabel] = useState(defaultSourceLabel ?? "");
  const [mountToCourse, setMountToCourse] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setPaperTitle(defaultPaperTitle);
    setDurationMinutes(defaultDurationMinutes != null ? String(defaultDurationMinutes) : "120");
    setSourceLabel(defaultSourceLabel ?? "");
    setError(null);
    setLoadingSets(true);
    void listProblemSets({ scope: "mine", mode: "past_papers", limit: 100 })
      .then((res) => {
        const editable = res.items.filter((s) => s.can_edit);
        setMyPastPaperSets(editable);
        if (editable.length > 0) {
          setTargetType("existing");
          setTargetSetId((prev) => prev || editable[0].id);
        } else {
          setTargetType("new");
        }
      })
      .catch(() => {
        setMyPastPaperSets([]);
        setTargetType("new");
      })
      .finally(() => setLoadingSets(false));
  }, [defaultDurationMinutes, defaultPaperTitle, defaultSourceLabel, open]);

  const handleSubmit = async () => {
    if (!paperTitle.trim()) return;
    if (targetType === "existing" && !targetSetId) return;
    if (targetType === "new" && !newSetTitle.trim()) return;

    setSubmitting(true);
    setError(null);
    try {
      const parsedDuration = durationMinutes.trim() ? Number(durationMinutes) : null;
      const parsedYear = year.trim() ? Number(year) : null;
      const commonPayload = {
        target_problem_set_id: targetType === "existing" ? targetSetId : null,
        new_set_title: targetType === "new" ? newSetTitle.trim() : null,
        new_set_description:
          targetType === "new" && newSetDescription.trim() ? newSetDescription.trim() : null,
        new_set_visibility: targetType === "new" ? newSetVisibility : "private",
        mount_to_course: mountToCourse,
        paper_title: paperTitle.trim(),
        year: parsedYear && !Number.isNaN(parsedYear) ? parsedYear : null,
        duration_minutes:
          parsedDuration && !Number.isNaN(parsedDuration) ? parsedDuration : null,
        source_label: sourceLabel.trim() || null,
      };

      let res: PublishPaperToSetResponse;
      if (savedPaperId) {
        res = await publishSavedExamPaperToSet(savedPaperId, commonPayload);
      } else {
        res = await publishDraftExamPaperToSet(courseId, {
          ...commonPayload,
          title: paperTitle.trim(),
          sections: draftSections ?? [],
        });
      }

      toast.success(
        tf("exam.workbench.publishSuccessToast", {
          setTitle: res.problem_set_title,
          count: res.total_questions,
        }),
      );
      onOpenChange(false);
      onPublished?.(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.workbench.publishFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("exam.workbench.publishDialogTitle")}</DialogTitle>
          <DialogDescription>{t("exam.workbench.publishDialogDesc")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4 text-xs">
          {error && (
            <div className="rounded-xl border border-destructive/40 bg-destructive/10 px-3 py-2 text-destructive">
              {error}
            </div>
          )}

          {/* 目标模式切换 */}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={loadingSets || myPastPaperSets.length === 0}
              onClick={() => setTargetType("existing")}
              className={`flex-1 rounded-xl border px-3 py-2 text-xs font-medium transition-colors ${
                targetType === "existing"
                  ? "border-brand bg-brand/10 text-brand"
                  : "border-border text-muted-foreground disabled:opacity-50"
              }`}
            >
              {t("exam.workbench.publishTargetExisting")}
            </button>
            <button
              type="button"
              onClick={() => setTargetType("new")}
              className={`flex-1 rounded-xl border px-3 py-2 text-xs font-medium transition-colors ${
                targetType === "new"
                  ? "border-brand bg-brand/10 text-brand"
                  : "border-border text-muted-foreground"
              }`}
            >
              {t("exam.workbench.publishTargetNew")}
            </button>
          </div>

          {targetType === "existing" ? (
            <label className="block space-y-1">
              <span className="text-muted-foreground">{t("exam.workbench.selectPastPaperSet")}</span>
              <select
                value={targetSetId}
                onChange={(e) => setTargetSetId(e.target.value)}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              >
                {myPastPaperSets.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} ({s.paper_count})
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <div className="space-y-2.5">
              <label className="block space-y-1">
                <span className="text-muted-foreground">{t("exam.workbench.newSetTitleLabel")}</span>
                <input
                  type="text"
                  value={newSetTitle}
                  onChange={(e) => setNewSetTitle(e.target.value)}
                  placeholder={t("exam.workbench.newSetTitlePlaceholder")}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-muted-foreground">{t("workshop.fieldDescription")}</span>
                <input
                  type="text"
                  value={newSetDescription}
                  onChange={(e) => setNewSetDescription(e.target.value)}
                  placeholder={t("workshop.descriptionPlaceholder")}
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-muted-foreground">{t("workshop.fieldVisibility")}</span>
                <select
                  value={newSetVisibility}
                  onChange={(e) =>
                    setNewSetVisibility(
                      e.target.value as "private" | "internal_public" | "guest_public",
                    )
                  }
                  className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
                >
                  <option value="private">{t("workshop.visibility.private")}</option>
                  <option value="internal_public">{t("workshop.visibility.internal_public")}</option>
                  {isAdmin && (
                    <option value="guest_public">{t("workshop.visibility.guest_public")}</option>
                  )}
                </select>
              </label>
            </div>
          )}

          {/* 套卷元数据 */}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 border-t border-border/50 pt-3">
            <label className="space-y-1 sm:col-span-2">
              <span className="text-muted-foreground">{t("exam.paperTitleLabel")}</span>
              <input
                type="text"
                value={paperTitle}
                onChange={(e) => setPaperTitle(e.target.value)}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("workshop.paperYearLabel")}</span>
              <input
                type="number"
                min={1990}
                max={2100}
                value={year}
                onChange={(e) => setYear(e.target.value)}
                placeholder="2025"
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-muted-foreground">{t("exam.durationLabel")}</span>
              <input
                type="number"
                min={5}
                max={600}
                value={durationMinutes}
                onChange={(e) => setDurationMinutes(e.target.value)}
                className="h-9 w-full rounded-xl border border-border bg-background px-3 text-xs text-foreground"
              />
            </label>
          </div>

          <label className="inline-flex items-center gap-2 text-xs text-foreground cursor-pointer">
            <input
              type="checkbox"
              checked={mountToCourse}
              onChange={(e) => setMountToCourse(e.target.checked)}
            />
            {t("exam.workbench.mountAfterPublish")}
          </label>
        </div>

        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            {t("common.cancel")}
          </Button>
          <Button
            type="button"
            disabled={
              submitting ||
              !paperTitle.trim() ||
              (targetType === "existing" ? !targetSetId : !newSetTitle.trim())
            }
            onClick={() => void handleSubmit()}
          >
            {submitting ? t("exam.saving") : t("exam.workbench.confirmPublishBtn")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
