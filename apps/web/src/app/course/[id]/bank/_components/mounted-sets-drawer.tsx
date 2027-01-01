"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ExternalLink,
  FolderTree,
  GitFork,
  Layers,
  Loader2,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  forkCourseProblemSet,
  listCourseProblemSets,
  listProblemSets,
  mountProblemSetToCourse,
  unmountProblemSetFromCourse,
  type MountedProblemSetItem,
  type ProblemSetSummary,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

interface MountedSetsDrawerProps {
  open: boolean;
  courseId: string;
  mountedSets: MountedProblemSetItem[];
  onClose: () => void;
  onRefresh: () => Promise<void> | void;
  onOpenSectionMapping: (mounted: MountedProblemSetItem) => void;
}

const MODE_LABEL_KEYS: Record<string, string> = {
  flat: "workshop.mode.flat",
  workbook: "workshop.mode.workbook",
  past_papers: "workshop.mode.past_papers",
};

export function MountedSetsDrawer({
  open,
  courseId,
  mountedSets,
  onClose,
  onRefresh,
  onOpenSectionMapping,
}: MountedSetsDrawerProps) {
  const t = useT();
  const tf = useTF();
  const [tab, setTab] = useState<"mounted" | "browse">("mounted");
  const [browseScope, setBrowseScope] = useState<"discover" | "mine">("discover");
  const [searchQuery, setSearchQuery] = useState("");
  const [browseItems, setBrowseItems] = useState<ProblemSetSummary[]>([]);
  const [loadingBrowse, setLoadingBrowse] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [localMounted, setLocalMounted] = useState<MountedProblemSetItem[]>(mountedSets);

  useEffect(() => {
    setLocalMounted(mountedSets);
  }, [mountedSets]);

  const reloadLocalMounted = useCallback(async () => {
    try {
      const next = await listCourseProblemSets(courseId);
      setLocalMounted(next);
    } catch {
      // ignore
    }
  }, [courseId]);

  const loadBrowse = useCallback(async () => {
    setLoadingBrowse(true);
    try {
      const res = await listProblemSets({
        scope: browseScope,
        q: searchQuery.trim() || undefined,
        limit: 40,
      });
      setBrowseItems(res.items ?? []);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.loadFailed"));
    } finally {
      setLoadingBrowse(false);
    }
  }, [browseScope, searchQuery, t]);

  useEffect(() => {
    if (!open || tab !== "browse") return;
    const timer = setTimeout(() => {
      void loadBrowse();
    }, 150);
    return () => clearTimeout(timer);
  }, [open, tab, loadBrowse]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const mountedSetIds = new Set(localMounted.map((m) => m.problem_set_id));

  const handleMount = async (ps: ProblemSetSummary) => {
    setBusyId(ps.id);
    try {
      await mountProblemSetToCourse(courseId, ps.id);
      toast.success(tf("courseMount.mountedToast", { title: ps.title }));
      await reloadLocalMounted();
      await onRefresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("courseMount.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleUnmount = async (item: MountedProblemSetItem) => {
    if (item.is_default) return;
    setBusyId(item.problem_set_id);
    try {
      await unmountProblemSetFromCourse(courseId, item.problem_set_id);
      toast.success(tf("courseMount.unmountedToast", { title: item.title }));
      await reloadLocalMounted();
      await onRefresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("courseMount.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleFork = async (item: MountedProblemSetItem) => {
    setBusyId(item.problem_set_id);
    try {
      const res = await forkCourseProblemSet(courseId, item.problem_set_id, {
        replace_mount: !item.is_default,
      });
      toast.success(
        tf("courseMount.forkSuccessToast", {
          title: res.title,
          count: res.copied_problems,
        }),
      );
      await reloadLocalMounted();
      await onRefresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("courseMount.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end" data-testid="mounted-sets-drawer">
      <div
        className="fixed inset-0 bg-black/35 backdrop-blur-[1px]"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside className="relative z-10 flex h-full w-full max-w-lg flex-col border-l border-border bg-card shadow-xl">
        <header className="flex items-center justify-between gap-2 border-b border-border px-5 py-4">
          <div className="flex items-center gap-2 min-w-0">
            <Layers className="size-4 text-brand shrink-0" />
            <h2 className="text-sm font-semibold text-foreground truncate">
              {t("courseMount.drawerTitle")}
            </h2>
          </div>
          <Button variant="ghost" size="icon-xs" onClick={onClose} aria-label={t("general.close")}>
            <X className="size-4" />
          </Button>
        </header>

        {/* Tab 切换 */}
        <div className="flex items-center gap-1 border-b border-border px-5 py-2.5 text-xs">
          <button
            type="button"
            data-testid="mounted-sets-tab-mounted"
            onClick={() => setTab("mounted")}
            className={`rounded-lg px-3 py-1.5 font-medium transition-colors ${
              tab === "mounted"
                ? "bg-brand-muted text-brand"
                : "text-muted-foreground hover:text-foreground hover:bg-muted/60"
            }`}
          >
            {tf("courseMount.tabMounted", { count: localMounted.length })}
          </button>
          <button
            type="button"
            data-testid="mounted-sets-tab-browse"
            onClick={() => setTab("browse")}
            className={`rounded-lg px-3 py-1.5 font-medium transition-colors ${
              tab === "browse"
                ? "bg-brand-muted text-brand"
                : "text-muted-foreground hover:text-foreground hover:bg-muted/60"
            }`}
          >
            {t("courseMount.tabBrowse")}
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-3">
          {tab === "mounted" ? (
            localMounted.length === 0 ? (
              <p className="text-xs text-muted-foreground text-center py-8">
                {t("courseMount.emptyMounted")}
              </p>
            ) : (
              localMounted.map((item) => {
                const isBusy = busyId === item.problem_set_id;
                const canMapChapters =
                  !item.is_unavailable &&
                  item.organization_mode !== "past_papers" &&
                  item.chapter_section_count > 0;
                return (
                  <div
                    key={item.mount_id}
                    data-testid={`mounted-set-card-${item.problem_set_id}`}
                    className={`rounded-xl border p-3.5 space-y-2.5 ${
                      item.is_unavailable
                        ? "border-destructive/40 bg-destructive/5"
                        : "border-border bg-background"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-sm font-semibold text-foreground truncate">
                            {item.title}
                          </span>
                          {item.is_default && (
                            <Badge variant="outline" className="text-[10px] border-brand/40 text-brand">
                              {t("courseMount.defaultBadge")}
                            </Badge>
                          )}
                          <Badge variant="outline" className="text-[10px]">
                            {t(MODE_LABEL_KEYS[item.organization_mode] ?? "workshop.mode.flat")}
                          </Badge>
                        </div>
                        {item.owner_name && !item.is_owner && (
                          <p className="text-[11px] text-muted-foreground">
                            {tf("courseMount.byAuthor", { author: item.owner_name })}
                          </p>
                        )}
                      </div>
                      {!item.is_unavailable && (
                        <Link
                          href={`/sets/${item.problem_set_id}?fromCourse=${encodeURIComponent(courseId)}`}
                          className="inline-flex items-center gap-1 text-[11px] text-brand hover:underline shrink-0"
                        >
                          {t("courseMount.openInWorkshop")}
                          <ExternalLink className="size-3" />
                        </Link>
                      )}
                    </div>

                    {item.is_unavailable ? (
                      <div className="flex items-center gap-1.5 text-xs text-destructive">
                        <AlertTriangle className="size-3.5 shrink-0" />
                        <span>{t("courseMount.unavailableWarning")}</span>
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                        <span>{tf("workshop.problemCount", { count: item.active_problem_count })}</span>
                        <span>
                          {tf("courseMount.mappedProgress", {
                            mapped: item.mapped_problem_count,
                            total: item.active_problem_count,
                          })}
                        </span>
                        {item.hidden_problem_count > 0 && (
                          <span>
                            {tf("courseMount.hiddenCount", { count: item.hidden_problem_count })}
                          </span>
                        )}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      {canMapChapters && (
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          disabled={isBusy}
                          data-testid={`mounted-set-map-btn-${item.problem_set_id}`}
                          onClick={() => onOpenSectionMapping(item)}
                          className="gap-1"
                        >
                          <FolderTree className="size-3" />
                          {t("courseMount.mapSectionsBtn")}
                        </Button>
                      )}
                      {!item.is_unavailable && !item.is_default && (
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          disabled={isBusy}
                          data-testid={`mounted-set-fork-btn-${item.problem_set_id}`}
                          onClick={() => void handleFork(item)}
                          className="gap-1"
                        >
                          {isBusy ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <GitFork className="size-3" />
                          )}
                          {t("courseMount.forkPrivateBtn")}
                        </Button>
                      )}
                      {!item.is_default && (
                        <Button
                          type="button"
                          size="xs"
                          variant="ghost"
                          disabled={isBusy}
                          data-testid={`mounted-set-unmount-btn-${item.problem_set_id}`}
                          onClick={() => void handleUnmount(item)}
                          className="gap-1 text-muted-foreground hover:text-destructive"
                        >
                          <Trash2 className="size-3" />
                          {t("courseMount.unmountBtn")}
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })
            )
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex rounded-lg border border-border p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setBrowseScope("discover")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      browseScope === "discover"
                        ? "bg-brand text-brand-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {t("workshop.tabDiscover")}
                  </button>
                  <button
                    type="button"
                    onClick={() => setBrowseScope("mine")}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      browseScope === "mine"
                        ? "bg-brand text-brand-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {t("workshop.tabMine")}
                  </button>
                </div>
                <div className="relative flex-1 min-w-[160px]">
                  <Search className="size-3.5 text-muted-foreground absolute left-2.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder={t("workshop.searchPlaceholder")}
                    className="w-full rounded-lg border border-border bg-background pl-8 pr-3 py-1.5 text-xs outline-none focus:border-brand"
                  />
                </div>
              </div>

              {loadingBrowse ? (
                <div className="flex items-center justify-center py-10 text-xs text-muted-foreground gap-2">
                  <Loader2 className="size-4 animate-spin" />
                  {t("common.loading")}
                </div>
              ) : browseItems.length === 0 ? (
                <p className="text-xs text-muted-foreground text-center py-8">
                  {t("workshop.empty")}
                </p>
              ) : (
                browseItems.map((ps) => {
                  const alreadyMounted = mountedSetIds.has(ps.id);
                  const isBusy = busyId === ps.id;
                  return (
                    <div
                      key={ps.id}
                      className="rounded-xl border border-border bg-background p-3.5 flex items-start justify-between gap-3"
                    >
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-sm font-medium text-foreground truncate">
                            {ps.title}
                          </span>
                          <Badge variant="outline" className="text-[10px]">
                            {t(MODE_LABEL_KEYS[ps.organization_mode] ?? "workshop.mode.flat")}
                          </Badge>
                        </div>
                        {ps.description && (
                          <p className="text-xs text-muted-foreground line-clamp-2">
                            {ps.description}
                          </p>
                        )}
                        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                          <span>{tf("workshop.problemCount", { count: ps.problem_count })}</span>
                          {ps.owner_name && <span>· {ps.owner_name}</span>}
                        </div>
                      </div>
                      <Button
                        type="button"
                        size="xs"
                        variant={alreadyMounted ? "outline" : "default"}
                        disabled={alreadyMounted || isBusy}
                        data-testid={`mount-set-btn-${ps.id}`}
                        onClick={() => void handleMount(ps)}
                        className="shrink-0 gap-1"
                      >
                        {isBusy ? (
                          <Loader2 className="size-3 animate-spin" />
                        ) : (
                          <Plus className="size-3" />
                        )}
                        {alreadyMounted ? t("courseMount.alreadyMounted") : t("courseMount.mountBtn")}
                      </Button>
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
