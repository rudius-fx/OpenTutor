"use client";

import { useEffect, useState } from "react";
import { Bookmark, Check, ChevronDown, Plus } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  listProblemSets,
  transferProblems,
  type ProblemSetSummary,
} from "@/lib/api";
import { getLastCollectSetId, setLastCollectSetId } from "@/lib/guest-local-store";
import { useT, useTF } from "@/lib/i18n-context";

interface QuickCollectPopoverProps {
  problemId: string;
  disabled?: boolean;
  compact?: boolean;
}

/**
 * R8：刷题与详情抽屉内的轻量「🔖 收入专题题集」控件。
 * 点击主按钮一键收入上次使用的专题题集（或打开选择/新建弹窗）；按题干+选项指纹防重。
 */
export function QuickCollectPopover({
  problemId,
  disabled = false,
  compact = false,
}: QuickCollectPopoverProps) {
  const t = useT();
  const tf = useTF();
  const [open, setOpen] = useState(false);
  const [sets, setSets] = useState<ProblemSetSummary[]>([]);
  const [selectedSetId, setSelectedSetId] = useState<string>("");
  const [newTitle, setNewTitle] = useState("");
  const [creatingNew, setCreatingNew] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [collected, setCollected] = useState(false);

  useEffect(() => {
    setCollected(false);
  }, [problemId]);

  const loadMySets = async () => {
    try {
      const res = await listProblemSets({ scope: "mine", limit: 100 });
      const editable = res.items.filter((s) => s.can_edit && !s.is_course_default);
      setSets(editable);
      const last = getLastCollectSetId();
      if (last && editable.some((s) => s.id === last)) {
        setSelectedSetId(last);
        setCreatingNew(false);
      } else if (editable.length > 0) {
        setSelectedSetId(editable[0].id);
        setCreatingNew(false);
      } else {
        setCreatingNew(true);
      }
    } catch {
      setSets([]);
    }
  };

  const doCollect = async (targetId?: string, createTitle?: string) => {
    setSubmitting(true);
    try {
      const res = await transferProblems({
        mode: "copy",
        problem_ids: [problemId],
        target_problem_set_id: createTitle ? undefined : targetId,
        new_set_title: createTitle ? createTitle.trim() : undefined,
      });
      setLastCollectSetId(res.target_problem_set_id);
      setCollected(true);
      setOpen(false);
      setNewTitle("");
      if (res.skipped_duplicate_count > 0 && res.transferred_count === 0) {
        toast.info(
          tf("problemBank.collect.alreadyExists", { title: res.target_problem_set_title }),
        );
      } else {
        toast.success(
          tf("problemBank.collect.success", { title: res.target_problem_set_title }),
        );
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleQuickClick = async () => {
    const lastId = getLastCollectSetId();
    if (lastId) {
      await doCollect(lastId);
      return;
    }
    setOpen(true);
    void loadMySets();
  };

  const handleOpenPicker = () => {
    setOpen(true);
    void loadMySets();
  };

  return (
    <>
      <div className="inline-flex items-center">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || submitting}
          onClick={() => void handleQuickClick()}
          className={`gap-1 rounded-r-none ${compact ? "h-7 px-2 text-xs" : "h-8 px-2.5 text-xs"}`}
        >
          {collected ? <Check className="size-3.5 text-emerald-600" /> : <Bookmark className="size-3.5" />}
          <span>{collected ? t("problemBank.collect.collected") : t("problemBank.collect.button")}</span>
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || submitting}
          onClick={handleOpenPicker}
          aria-label={t("problemBank.collect.chooseSet")}
          className={`rounded-l-none border-l-0 px-1.5 ${compact ? "h-7" : "h-8"}`}
        >
          <ChevronDown className="size-3.5" />
        </Button>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base">
              <Bookmark className="size-4 text-brand" />
              {t("problemBank.collect.dialogTitle")}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-3 text-xs">
            {sets.length > 0 && (
              <div className="flex gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={!creatingNew ? "default" : "outline"}
                  className="h-7 text-xs flex-1"
                  onClick={() => setCreatingNew(false)}
                >
                  {t("problemBank.transfer.existingSet")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={creatingNew ? "default" : "outline"}
                  className="h-7 text-xs flex-1 gap-1"
                  onClick={() => setCreatingNew(true)}
                >
                  <Plus className="size-3" />
                  {t("problemBank.transfer.newSet")}
                </Button>
              </div>
            )}

            {!creatingNew && sets.length > 0 ? (
              <select
                value={selectedSetId}
                onChange={(e) => setSelectedSetId(e.target.value)}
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
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder={t("problemBank.collect.newSetPlaceholder")}
                className="w-full rounded-lg border border-border bg-background px-2.5 py-2 text-xs"
              />
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" onClick={() => setOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={submitting || (creatingNew ? !newTitle.trim() : !selectedSetId)}
              onClick={() =>
                void doCollect(
                  creatingNew ? undefined : selectedSetId,
                  creatingNew ? newTitle : undefined,
                )
              }
            >
              {submitting ? t("common.saving") : t("problemBank.collect.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
