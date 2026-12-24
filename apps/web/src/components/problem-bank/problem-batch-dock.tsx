"use client";

import { useEffect, useState } from "react";
import {
  ArrowRightLeft,
  ChevronUp,
  Copy,
  Eye,
  EyeOff,
  FolderSync,
  Play,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useT, useTF } from "@/lib/i18n-context";
import { useUiOverlayStore } from "@/store/ui-overlay";
import type { ContentNode, ProblemSetSection, SourcePriority } from "@/lib/api";

function flattenCourseChapters(nodes: ContentNode[], depth = 0): Array<{ id: string; label: string }> {
  const out: Array<{ id: string; label: string }> = [];
  for (const n of nodes) {
    out.push({ id: n.id, label: `${"— ".repeat(depth)}${n.title}` });
    if (n.children?.length) out.push(...flattenCourseChapters(n.children, depth + 1));
  }
  return out;
}

interface ProblemBatchDockProps {
  mode: "course" | "problem_set";
  selectedCount: number;
  canEdit: boolean;
  canMove: boolean;
  isGuest: boolean;
  aiActionsEnabled: boolean;
  busy: boolean;
  courseChapters?: ContentNode[];
  setChapters?: ProblemSetSection[];
  onClear: () => void;
  onPracticeSelected: () => void;
  onCopyToSet: () => void;
  onMoveToSet: () => void;
  onBatchDelete?: () => void;
  onBatchCompleteSolutions?: () => void;
  onBatchAuditSolutions?: () => void;
  onBatchReconcileChapters?: () => void;
  onBatchSetHidden?: (isHidden: boolean) => void;
  onBatchUpdateTarget?: (targetId: string | null) => void;
  onBatchUpdatePriority?: (priority: SourcePriority) => void;
}

export function ProblemBatchDock({
  mode,
  selectedCount,
  canEdit,
  canMove,
  isGuest,
  aiActionsEnabled,
  busy,
  courseChapters = [],
  setChapters = [],
  onClear,
  onPracticeSelected,
  onCopyToSet,
  onMoveToSet,
  onBatchDelete,
  onBatchCompleteSolutions,
  onBatchAuditSolutions,
  onBatchReconcileChapters,
  onBatchSetHidden,
  onBatchUpdateTarget,
  onBatchUpdatePriority,
}: ProblemBatchDockProps) {
  const t = useT();
  const tf = useTF();
  const setBatchDockVisible = useUiOverlayStore((s) => s.setBatchDockVisible);
  const [mobileSheetOpen, setMobileSheetOpen] = useState(false);
  const [targetValue, setTargetValue] = useState("");
  const [prioValue, setPrioValue] = useState<"" | SourcePriority>("");

  const visible = selectedCount > 0;
  useEffect(() => {
    setBatchDockVisible(visible);
    return () => setBatchDockVisible(false);
  }, [visible, setBatchDockVisible]);

  if (!visible) return null;

  const flatCourseChapters = flattenCourseChapters(courseChapters);
  const setChapterList = setChapters.filter((s) => s.section_type === "chapter");

  const handleApplyTarget = () => {
    if (!targetValue || !onBatchUpdateTarget) return;
    onBatchUpdateTarget(targetValue === "__clear__" ? null : targetValue);
    setTargetValue("");
  };

  const handleApplyPrio = () => {
    if (!prioValue || !onBatchUpdatePriority) return;
    onBatchUpdatePriority(prioValue);
    setPrioValue("");
  };

  return (
    <>
      <div
        data-testid="problem-batch-dock"
        className="fixed bottom-4 left-1/2 -translate-x-1/2 z-40 w-[calc(100%-1.5rem)] max-w-4xl rounded-2xl border border-border bg-card/95 backdrop-blur-md shadow-xl px-3.5 py-2.5"
      >
        {/* 移动端收敛态：< md 仅显示 已选 N 题 + 刷已选 + 批量操作 ActionSheet */}
        <div className="flex md:hidden items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-xs font-semibold text-foreground whitespace-nowrap">
              {tf("problemBank.dock.selectedCount", { count: selectedCount })}
            </span>
            <button
              type="button"
              onClick={onClear}
              className="p-1 rounded-md text-muted-foreground hover:bg-muted"
              aria-label={t("problemBank.dock.clear")}
            >
              <X className="size-3.5" />
            </button>
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              disabled={busy}
              onClick={onPracticeSelected}
              className="h-8 gap-1 text-xs"
            >
              <Play className="size-3.5" />
              {t("problemBank.dock.practiceSelected")}
            </Button>
            {!isGuest && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => setMobileSheetOpen(true)}
                className="h-8 gap-1 text-xs"
              >
                {t("problemBank.dock.moreActions")}
                <ChevronUp className="size-3.5" />
              </Button>
            )}
          </div>
        </div>

        {/* 桌面端完整吸底栏 */}
        <div className="hidden md:flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center rounded-full bg-brand/10 text-brand px-2.5 py-0.5 text-xs font-semibold">
              {tf("problemBank.dock.selectedCount", { count: selectedCount })}
            </span>
            <Button
              type="button"
              size="sm"
              disabled={busy}
              onClick={onPracticeSelected}
              className="h-7 gap-1 text-xs"
            >
              <Play className="size-3" />
              {t("problemBank.dock.practiceSelected")}
            </Button>
            {!isGuest && (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={onCopyToSet}
                  className="h-7 gap-1 text-xs"
                >
                  <Copy className="size-3" />
                  {t("problemBank.dock.copyToSet")}
                </Button>
                {canMove && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={onMoveToSet}
                    className="h-7 gap-1 text-xs"
                  >
                    <ArrowRightLeft className="size-3" />
                    {t("problemBank.dock.moveToSet")}
                  </Button>
                )}
              </>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {canEdit && onBatchUpdateTarget && (
              <div className="flex items-center gap-1">
                <select
                  value={targetValue}
                  onChange={(e) => setTargetValue(e.target.value)}
                  className="h-7 rounded-md border border-border bg-background px-2 text-xs max-w-[140px]"
                >
                  <option value="">
                    {mode === "course"
                      ? t("problemBank.dock.assignCourseChapter")
                      : t("problemBank.dock.assignSetSection")}
                  </option>
                  <option value="__clear__">{t("problemBank.dock.clearAssignment")}</option>
                  {mode === "course"
                    ? flatCourseChapters.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.label}
                        </option>
                      ))
                    : setChapterList.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.title}
                        </option>
                      ))}
                </select>
                {targetValue && (
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={handleApplyTarget}
                    className="h-7 px-2 text-xs"
                  >
                    {t("common.apply")}
                  </Button>
                )}
              </div>
            )}

            {canEdit && onBatchUpdatePriority && (
              <div className="flex items-center gap-1">
                <select
                  value={prioValue}
                  onChange={(e) => setPrioValue(e.target.value as "" | SourcePriority)}
                  className="h-7 rounded-md border border-border bg-background px-2 text-xs"
                >
                  <option value="">{t("problemBank.dock.setPriority")}</option>
                  {(["past_exam", "predicted", "mock", "exercise", "ai_generated"] as const).map(
                    (p) => (
                      <option key={p} value={p}>
                        {t(`bank.priority.${p}`)}
                      </option>
                    ),
                  )}
                </select>
                {prioValue && (
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={handleApplyPrio}
                    className="h-7 px-2 text-xs"
                  >
                    {t("common.apply")}
                  </Button>
                )}
              </div>
            )}

            {canEdit && aiActionsEnabled && onBatchCompleteSolutions && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={onBatchCompleteSolutions}
                className="h-7 gap-1 text-xs"
              >
                <Sparkles className="size-3" />
                {t("problemBank.dock.aiComplete")}
              </Button>
            )}

            {canEdit && aiActionsEnabled && onBatchAuditSolutions && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={onBatchAuditSolutions}
                className="h-7 gap-1 text-xs"
              >
                <ShieldCheck className="size-3" />
                {t("problemBank.dock.aiAudit")}
              </Button>
            )}

            {canEdit && aiActionsEnabled && onBatchReconcileChapters && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={onBatchReconcileChapters}
                className="h-7 gap-1 text-xs"
              >
                <FolderSync className="size-3" />
                {t("problemBank.dock.reconcileChapters")}
              </Button>
            )}

            {mode === "course" && canEdit && onBatchSetHidden && (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => onBatchSetHidden(true)}
                  className="h-7 gap-1 text-xs"
                >
                  <EyeOff className="size-3" />
                  {t("bank.action.hideInCourse")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => onBatchSetHidden(false)}
                  className="h-7 gap-1 text-xs"
                >
                  <Eye className="size-3" />
                  {t("bank.action.unhide")}
                </Button>
              </>
            )}

            {canEdit && onBatchDelete && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={onBatchDelete}
                className="h-7 gap-1 text-xs text-destructive hover:text-destructive"
              >
                <Trash2 className="size-3" />
                {t("common.delete")}
              </Button>
            )}

            <button
              type="button"
              onClick={onClear}
              className="p-1 rounded-md text-muted-foreground hover:bg-muted"
              aria-label={t("problemBank.dock.clear")}
            >
              <X className="size-3.5" />
            </button>
          </div>
        </div>
      </div>

      {/* 移动端 ActionSheet 弹窗 */}
      <Dialog open={mobileSheetOpen} onOpenChange={setMobileSheetOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>
              {tf("problemBank.dock.selectedCount", { count: selectedCount })}
            </DialogTitle>
          </DialogHeader>
          <div className="flex flex-col gap-2 py-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="justify-start gap-2"
              onClick={() => {
                setMobileSheetOpen(false);
                onCopyToSet();
              }}
            >
              <Copy className="size-4" />
              {t("problemBank.dock.copyToSet")}
            </Button>
            {canMove && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onMoveToSet();
                }}
              >
                <ArrowRightLeft className="size-4" />
                {t("problemBank.dock.moveToSet")}
              </Button>
            )}
            {canEdit && aiActionsEnabled && onBatchCompleteSolutions && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onBatchCompleteSolutions();
                }}
              >
                <Sparkles className="size-4" />
                {t("problemBank.dock.aiComplete")}
              </Button>
            )}
            {canEdit && aiActionsEnabled && onBatchAuditSolutions && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onBatchAuditSolutions();
                }}
              >
                <ShieldCheck className="size-4" />
                {t("problemBank.dock.aiAudit")}
              </Button>
            )}
            {canEdit && aiActionsEnabled && onBatchReconcileChapters && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onBatchReconcileChapters();
                }}
              >
                <FolderSync className="size-4" />
                {t("problemBank.dock.reconcileChapters")}
              </Button>
            )}
            {mode === "course" && canEdit && onBatchSetHidden && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onBatchSetHidden(true);
                }}
              >
                <EyeOff className="size-4" />
                {t("bank.action.hideInCourse")}
              </Button>
            )}
            {canEdit && onBatchDelete && (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                className="justify-start gap-2"
                onClick={() => {
                  setMobileSheetOpen(false);
                  onBatchDelete();
                }}
              >
                <Trash2 className="size-4" />
                {t("common.delete")}
              </Button>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" onClick={() => setMobileSheetOpen(false)}>
              {t("common.close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
