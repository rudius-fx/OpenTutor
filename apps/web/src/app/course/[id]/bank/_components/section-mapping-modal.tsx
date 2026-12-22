"use client";

import { useEffect, useMemo, useState } from "react";
import { FolderTree, Loader2, Sparkles } from "lucide-react";
import { toast } from "sonner";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import {
  initCourseChaptersFromProblemSet,
  mapProblemSetSectionsToCourseChapters,
  type ContentNode,
  type MountedProblemSetItem,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface SectionMappingModalProps {
  open: boolean;
  courseId: string;
  mountedSet: MountedProblemSetItem | null;
  contentTree: ContentNode[];
  onOpenChange: (open: boolean) => void;
  onApplied: () => Promise<void> | void;
}

function flattenChapters(nodes: ContentNode[], depth = 0): Array<{ id: string; label: string }> {
  const out: Array<{ id: string; label: string }> = [];
  for (const n of nodes) {
    const prefix = depth > 0 ? `${"—".repeat(Math.min(depth, 3))} ` : "";
    out.push({ id: n.id, label: `${prefix}${n.title}` });
    if (n.children && n.children.length > 0) {
      out.push(...flattenChapters(n.children, depth + 1));
    }
  }
  return out;
}

export function SectionMappingModal({
  open,
  courseId,
  mountedSet,
  contentTree,
  onOpenChange,
  onApplied,
}: SectionMappingModalProps) {
  const t = useT();
  const tf = useTF();
  const [selections, setSelections] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [initializing, setInitializing] = useState(false);

  const chapterSections = useMemo(
    () => (mountedSet?.sections ?? []).filter((s) => s.section_type === "chapter"),
    [mountedSet],
  );
  const courseChapters = useMemo(() => flattenChapters(contentTree), [contentTree]);

  useEffect(() => {
    if (!open || !mountedSet) return;
    const init: Record<string, string> = {};
    for (const sec of mountedSet.sections) {
      if (sec.section_type === "chapter") {
        init[sec.id] = sec.mapped_content_node_id ?? "";
      }
    }
    setSelections(init);
  }, [open, mountedSet]);

  if (!mountedSet) return null;

  const handleInitChapters = async () => {
    setInitializing(true);
    try {
      const res = await initCourseChaptersFromProblemSet(courseId, mountedSet.problem_set_id);
      toast.success(
        tf("courseMount.initChaptersSuccess", {
          created: res.created_nodes,
          reused: res.reused_nodes,
          mapped: res.mapped_problems,
        }),
      );
      await onApplied();
      onOpenChange(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("courseMount.actionFailed"));
    } finally {
      setInitializing(false);
    }
  };

  const handleSave = async () => {
    if (chapterSections.length === 0) return;
    setSaving(true);
    try {
      const mappings = chapterSections.map((sec) => ({
        section_id: sec.id,
        content_node_id: selections[sec.id] ? selections[sec.id] : null,
      }));
      const res = await mapProblemSetSectionsToCourseChapters(
        courseId,
        mountedSet.problem_set_id,
        { mappings, overwrite_existing: true },
      );
      toast.success(
        tf("courseMount.mapSectionsSuccess", {
          sections: res.section_count,
          problems: res.updated_count,
        }),
      );
      await onApplied();
      onOpenChange(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("courseMount.actionFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl max-h-[82vh] flex flex-col">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <FolderTree className="size-4 text-brand" />
            {tf("courseMount.sectionMappingTitle", { title: mountedSet.title })}
          </DialogTitle>
          <DialogDescription className="text-xs">
            {t("courseMount.sectionMappingDesc")}
          </DialogDescription>
        </DialogHeader>

        {/* 一键按练习册目录初始化课程章节 */}
        <div className="rounded-xl border border-brand/30 bg-brand-muted/30 p-3 flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs text-foreground space-y-0.5 flex-1 min-w-[200px]">
            <p className="font-medium">{t("courseMount.initChaptersTitle")}</p>
            <p className="text-[11px] text-muted-foreground">
              {t("courseMount.initChaptersHint")}
            </p>
          </div>
          <Button
            type="button"
            size="xs"
            disabled={initializing || saving || chapterSections.length === 0}
            data-testid="init-chapters-from-set-btn"
            onClick={() => void handleInitChapters()}
            className="gap-1 shrink-0"
          >
            {initializing ? (
              <Loader2 className="size-3 animate-spin" />
            ) : (
              <Sparkles className="size-3" />
            )}
            {t("courseMount.initChaptersBtn")}
          </Button>
        </div>

        <div className="flex-1 overflow-y-auto space-y-2 pr-1">
          {chapterSections.length === 0 ? (
            <p className="text-xs text-muted-foreground py-6 text-center">
              {t("courseMount.noChapterSections")}
            </p>
          ) : (
            chapterSections.map((sec) => (
              <div
                key={sec.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-background px-3 py-2 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="font-medium text-foreground truncate">{sec.title}</div>
                  <div className="text-[11px] text-muted-foreground">
                    {tf("workshop.problemCount", { count: sec.problem_count })}
                  </div>
                </div>
                <select
                  aria-label={sec.title}
                  value={selections[sec.id] ?? ""}
                  onChange={(e) =>
                    setSelections((prev) => ({ ...prev, [sec.id]: e.target.value }))
                  }
                  className="w-52 rounded-md border border-border bg-card px-2 py-1 text-xs outline-none focus:border-brand"
                >
                  <option value="">{t("courseMount.unmappedOption")}</option>
                  {courseChapters.map((ch) => (
                    <option key={ch.id} value={ch.id}>
                      {ch.label}
                    </option>
                  ))}
                </select>
              </div>
            ))
          )}
        </div>

        <DialogFooter className="gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={saving || initializing}
            onClick={() => onOpenChange(false)}
          >
            {t("general.cancel")}
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={saving || initializing || chapterSections.length === 0}
            data-testid="save-section-mappings-btn"
            onClick={() => void handleSave()}
          >
            {saving ? (
              <>
                <Loader2 className="size-3.5 animate-spin mr-1" />
                {t("common.saving")}
              </>
            ) : (
              t("courseMount.saveMappingBtn")
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
