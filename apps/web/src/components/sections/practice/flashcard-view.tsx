"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { FolderSync, ListChecks, Pencil, RefreshCw, Sparkles, Trash2, Upload } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import {
  archiveFlashcard,
  generateFlashcards,
  getConceptFlashcardCoverage,
  getDueFlashcards,
  getLectorOrderedFlashcards,
  importApkgFlashcards,
  listGeneratedFlashcardBatches,
  reconcileCourseChapters,
  reviewFlashcard,
  saveGeneratedFlashcards,
  syncFlashcardsByConcepts,
  type ConceptFlashcardCoverageResponse,
  type Flashcard,
  type FlashcardRef,
  type LectorFlashcard,
} from "@/lib/api";
import { useBatchManager } from "@/hooks/use-batch-manager";
import { useWorkspaceStore } from "@/store/workspace";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { AiFeatureBlocked } from "@/components/shared/ai-feature-blocked";
import { BlockSkeleton } from "@/components/shared/block-skeleton";
import { FlashcardCard } from "./flashcard-card";
import { FlashcardEditDialog } from "./flashcard-edit-dialog";
import { FlashcardManageDialog } from "./flashcard-manage-dialog";
import { useFlashcardPersistence } from "./use-quiz-persistence";
import { toast } from "sonner";

interface FlashcardViewProps {
  courseId: string;
  aiActionsEnabled?: boolean;
  canEditCourse?: boolean;
  contentNodeId?: string;
  includeDescendants?: boolean;
}

function cardRefKey(batchId?: string, cardIndex?: number): string | null {
  if (!batchId || cardIndex === undefined) return null;
  return `${batchId}:${cardIndex}`;
}

export function FlashcardView({
  courseId,
  aiActionsEnabled = true,
  canEditCourse = true,
  contentNodeId,
  includeDescendants = true,
}: FlashcardViewProps) {
  const t = useT();
  const loadFailedLabel = t("flashcard.loadFailed");
  const reviewFailedLabel = t("flashcard.reviewFailed");
  const refreshKey = useWorkspaceStore((s) => s.sectionRefreshKey["practice"]);
  const scopeKey = contentNodeId
    ? `${courseId}_${contentNodeId}_${includeDescendants ? "tree" : "self"}`
    : courseId;

  const { saving, loadBatches } = useBatchManager({
    courseId,
    refreshSection: "practice",
    listFn: listGeneratedFlashcardBatches,
  });

  const [cards, setCards] = useState<(Flashcard | LectorFlashcard)[]>([]);
  const [index, setIndex] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [importingApkg, setImportingApkg] = useState(false);
  const apkgInputRef = useRef<HTMLInputElement | null>(null);
  const [retryingSave, setRetryingSave] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [reviewed, setReviewed] = useState(0);
  const [dueCount, setDueCount] = useState(0);
  const [useLector, setUseLector] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  const [unassignedOnly, setUnassignedOnly] = useState(false);
  const [reconcilingChapters, setReconcilingChapters] = useState(false);
  const [conceptCoverage, setConceptCoverage] = useState<ConceptFlashcardCoverageResponse | null>(null);
  const [syncingByConcepts, setSyncingByConcepts] = useState(false);

  // Edit / Delete / Batch manage states
  const [editOpen, setEditOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<FlashcardRef | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);

  const restoredRef = useRef(false);
  const requestIdRef = useRef(0);
  const prevScopeKeyRef = useRef(scopeKey);
  const { save, load, clear } = useFlashcardPersistence(scopeKey);

  // Reset ephemeral state whenever the active scope changes
  useEffect(() => {
    if (prevScopeKeyRef.current === scopeKey) return;
    prevScopeKeyRef.current = scopeKey;
    restoredRef.current = false;
    setCards([]);
    setIndex(0);
    setReviewed(0);
    setFlipped(false);
    setSaveFailed(false);
    setLoadError(null);
    setDueCount(0);
    setUnassignedOnly(false);
    setConceptCoverage(null);
  }, [scopeKey]);

  const refreshConceptCoverage = useCallback(async () => {
    try {
      const cov = await getConceptFlashcardCoverage(
        courseId,
        contentNodeId ? { contentNodeId, includeDescendants } : undefined,
      );
      setConceptCoverage(cov);
    } catch {
      // 覆盖率属于辅助信息，失败时静默降级不阻塞刷卡
    }
  }, [courseId, contentNodeId, includeDescendants]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const cov = await getConceptFlashcardCoverage(
          courseId,
          contentNodeId ? { contentNodeId, includeDescendants } : undefined,
        );
        if (!cancelled) {
          setConceptCoverage(cov);
        }
      } catch {
        // 静默降级
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [courseId, contentNodeId, includeDescendants, refreshKey, retryCount]);

  useEffect(() => {
    let cancelled = false;
    const reqId = ++requestIdRef.current;
    const scopeOpts = contentNodeId
      ? { contentNodeId, includeDescendants }
      : unassignedOnly
        ? { unassignedOnly: true }
        : undefined;

    setLoading(true);
    setLoadError(null);

    (async () => {
      const applyCards = (
        nextCards: (Flashcard | LectorFlashcard)[],
        nextDueCount: number,
        isLector: boolean,
      ) => {
        if (cancelled || reqId !== requestIdRef.current) return;
        setCards(nextCards);
        setDueCount(nextDueCount);
        setUseLector(isLector);
        if (!restoredRef.current) {
          restoredRef.current = true;
          const saved = load();
          if (saved && saved.index < nextCards.length) {
            setIndex(saved.index);
            setReviewed(saved.reviewedCount);
          } else {
            setIndex(0);
            setReviewed(0);
          }
        } else {
          setIndex(0);
          setReviewed(0);
        }
        setFlipped(false);
      };

      try {
        const lector = scopeOpts
          ? await getLectorOrderedFlashcards(courseId, scopeOpts)
          : await getLectorOrderedFlashcards(courseId);
        if (cancelled || reqId !== requestIdRef.current) return;
        if (lector.cards.length > 0) {
          applyCards(lector.cards, lector.count, true);
        } else {
          const due = scopeOpts
            ? await getDueFlashcards(courseId, scopeOpts)
            : await getDueFlashcards(courseId);
          applyCards(due.cards, due.due_count, false);
        }
      } catch {
        try {
          const due = scopeOpts
            ? await getDueFlashcards(courseId, scopeOpts)
            : await getDueFlashcards(courseId);
          applyCards(due.cards, due.due_count, false);
        } catch {
          if (!cancelled && reqId === requestIdRef.current) {
            setCards([]);
            setDueCount(0);
            setLoadError(loadFailedLabel);
          }
        }
      } finally {
        if (!cancelled && reqId === requestIdRef.current) {
          setLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [courseId, contentNodeId, includeDescendants, unassignedOnly, refreshKey, retryCount, loadFailedLabel]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleReconcileChapters = useCallback(async () => {
    if (reconcilingChapters) return;
    setReconcilingChapters(true);
    try {
      const report = await reconcileCourseChapters(courseId, {
        mode: "unassigned_only",
        useLlm: true,
      });
      toast.success(
        t("quiz.chapter.reconcileDone")
          .replace("{problems}", String(report.problems_assigned))
          .replace("{cards}", String(report.flashcards_assigned)),
      );
      restoredRef.current = false;
      setRetryCount((c) => c + 1);
    } catch (error) {
      toast.error((error as Error).message || t("quiz.chapter.reconcileFailed"));
    } finally {
      setReconcilingChapters(false);
    }
  }, [courseId, reconcilingChapters, t]);

  const handleSyncByConcepts = useCallback(async () => {
    if (syncingByConcepts || !aiActionsEnabled) return;
    setSyncingByConcepts(true);
    try {
      const mode = useWorkspaceStore.getState().spaceLayout.mode ?? undefined;
      const result = await syncFlashcardsByConcepts({
        course_id: courseId,
        content_node_id: contentNodeId,
        include_descendants: includeDescendants,
        mode,
      });
      if (result.status === "no_concepts") {
        toast.warning(t("flashcard.syncByConceptsNoConcepts"));
      } else if (result.status === "up_to_date") {
        toast.success(t("flashcard.syncByConceptsUpToDate"));
      } else if (result.cards.length > 0) {
        if (unassignedOnly) {
          setUnassignedOnly(false);
        }
        setCards((prev) => {
          const remaining = prev.slice(index);
          return [...result.cards, ...remaining];
        });
        setDueCount((prev) => Math.max(prev, 0) + result.cards.length);
        setIndex(0);
        setFlipped(false);
        setReviewed(0);
        void loadBatches?.();
        if (result.remaining_missing_concepts > 0) {
          toast.success(
            t("flashcard.syncByConceptsDoneRemaining")
              .replace("{concepts}", String(result.generated_concepts.length))
              .replace("{cards}", String(result.created_count))
              .replace("{remaining}", String(result.remaining_missing_concepts)),
          );
        } else {
          toast.success(
            t("flashcard.syncByConceptsDone")
              .replace("{concepts}", String(result.generated_concepts.length))
              .replace("{cards}", String(result.created_count)),
          );
        }
      }
      void refreshConceptCoverage();
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.syncByConceptsFailed"));
    } finally {
      setSyncingByConcepts(false);
    }
  }, [
    aiActionsEnabled,
    contentNodeId,
    courseId,
    includeDescendants,
    index,
    loadBatches,
    refreshConceptCoverage,
    syncingByConcepts,
    t,
    unassignedOnly,
  ]);

  const handleGenerate = useCallback(async () => {
    setLoading(true);
    setSaveFailed(false);
    try {
      const mode = useWorkspaceStore.getState().spaceLayout.mode ?? undefined;
      const data = await generateFlashcards(courseId, 5, mode, contentNodeId);
      let nextCards: (Flashcard | LectorFlashcard)[] = data.cards;
      let persisted = false;
      if (data.cards.length > 0) {
        try {
          const saved = await saveGeneratedFlashcards(
            courseId,
            data.cards,
            t("flashcard.defaultSetTitle"),
            undefined,
            contentNodeId,
            "auto",
          );
          nextCards = data.cards.map((card, idx) => ({
            ...card,
            content_node_id: card.content_node_id ?? null,
            batch_id: saved.batch_id,
            card_index: idx,
          }));
          persisted = true;
          void loadBatches?.();
        } catch {
          setSaveFailed(true);
        }
      }
      if (nextCards.length > 0) {
        setCards((prev) => {
          const remaining = prev.slice(index);
          return [...nextCards, ...remaining];
        });
        setDueCount((prev) => Math.max(prev, 0) + nextCards.length);
        setIndex(0);
        setFlipped(false);
        setReviewed(0);
        clear();
      }
      if (data.cards.length > 0 && persisted) {
        toast.success(t("flashcard.generateAndSaveSuccess").replace("{count}", String(data.cards.length)));
      } else if (data.cards.length > 0 && !persisted) {
        toast.warning(t("flashcard.autoSaveFailed"));
      } else {
        toast.success(t("flashcard.generateSuccess").replace("{count}", String(data.count)));
      }
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.generateFailed"));
    } finally {
      setLoading(false);
    }
  }, [clear, contentNodeId, courseId, index, loadBatches, t]);

  const handleRetrySave = useCallback(async () => {
    const draftCards = cards.filter((c) => !c.batch_id);
    if (draftCards.length === 0 || retryingSave) return;
    setRetryingSave(true);
    try {
      const saved = await saveGeneratedFlashcards(
        courseId,
        draftCards,
        t("flashcard.defaultSetTitle"),
        undefined,
        contentNodeId,
        "auto",
      );
      let draftIdx = 0;
      setCards((prev) =>
        prev.map((card) => {
          if (card.batch_id) return card;
          const assignedIndex = draftIdx++;
          return {
            ...card,
            content_node_id: card.content_node_id ?? null,
            batch_id: saved.batch_id,
            card_index: assignedIndex,
          };
        }),
      );
      setSaveFailed(false);
      void loadBatches?.();
      toast.success(t("flashcard.saveSuccess"));
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.autoSaveFailed"));
    } finally {
      setRetryingSave(false);
    }
  }, [cards, contentNodeId, courseId, loadBatches, retryingSave, t]);

  const handleFlip = useCallback(() => {
    if (!submitting) setFlipped((value) => !value);
  }, [submitting]);

  const handleRate = useCallback(
    async (value: number) => {
      const card = cards[index];
      if (!card || submitting) return;
      setSubmitting(true);
      try {
        const cardIndex = "card_index" in card ? card.card_index : undefined;
        await reviewFlashcard(card, value, card.batch_id, cardIndex);
      } catch {
        setReviewError(reviewFailedLabel);
        setTimeout(() => setReviewError(null), 3000);
      }
      setSubmitting(false);
      setFlipped(false);
      const newReviewed = reviewed + 1;
      const newIndex = index + 1;
      setReviewed(newReviewed);
      setIndex(newIndex);
      if (newIndex >= cards.length) {
        clear();
      } else {
        save({ index: newIndex, reviewedCount: newReviewed });
      }
    },
    [cards, index, reviewed, submitting, reviewFailedLabel, save, clear],
  );

  const handleCardEdited = useCallback((updated: Flashcard) => {
    const targetKey = cardRefKey(updated.batch_id, updated.card_index);
    if (!targetKey) return;
    setCards((prev) =>
      prev.map((item) =>
        cardRefKey(item.batch_id, item.card_index) === targetKey
          ? {
              ...item,
              front: updated.front,
              back: updated.back,
              difficulty: updated.difficulty,
            }
          : item,
      ),
    );
  }, []);

  const applyArchivedRefs = useCallback(
    (archivedRefs: FlashcardRef[]) => {
      if (archivedRefs.length === 0) return;
      const removedSet = new Set(archivedRefs.map((ref) => `${ref.batch_id}:${ref.card_index}`));
      const isRemoved = (c: Flashcard | LectorFlashcard) => {
        const key = cardRefKey(c.batch_id, c.card_index);
        return key !== null && removedSet.has(key);
      };

      const removedBefore = cards.slice(0, index).filter(isRemoved).length;
      const removedTotal = cards.filter(isRemoved).length;
      const nextCards = cards.filter((c) => !isRemoved(c));
      const nextReviewed = Math.max(0, Math.min(reviewed - removedBefore, nextCards.length));
      const nextIndex = Math.max(0, Math.min(index - removedBefore, nextCards.length));

      setCards(nextCards);
      setReviewed(nextReviewed);
      setIndex(nextIndex);
      setFlipped(false);
      setDueCount((prev) => Math.max(0, prev - removedTotal));

      if (nextCards.length === 0 || nextIndex >= nextCards.length) {
        clear();
      } else {
        save({ index: nextIndex, reviewedCount: nextReviewed });
      }
    },
    [cards, clear, index, reviewed, save],
  );

  const handleConfirmDelete = useCallback(async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    try {
      await archiveFlashcard(deleteTarget.batch_id, deleteTarget.card_index);
      applyArchivedRefs([deleteTarget]);
      toast.success(t("flashcard.delete.success"));
      setDeleteTarget(null);
    } catch (error) {
      toast.error((error as Error).message || t("flashcard.delete.failed"));
    } finally {
      setDeleting(false);
    }
  }, [applyArchivedRefs, deleteTarget, deleting, t]);

  // Keyboard shortcuts: 1-4 for ratings, arrow keys for quick rate when card is flipped
  // Blocked whenever any management modal is open or focus is inside an input/textarea/select
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (editOpen || deleteTarget !== null || manageOpen) return;
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLSelectElement
      ) {
        return;
      }

      if (flipped && !submitting) {
        const key = parseInt(e.key, 10);
        if (key >= 1 && key <= 4) {
          e.preventDefault();
          void handleRate(key);
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          void handleRate(1); // Again
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          void handleRate(3); // Good
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [deleteTarget, editOpen, flipped, handleRate, manageOpen, submitting]);

  const handleImportApkgChange = useCallback(
    async (event: ChangeEvent<HTMLInputElement>) => {
      const file = event.target.files?.[0];
      event.target.value = "";
      if (!file || importingApkg) return;
      setImportingApkg(true);
      try {
        const res = await importApkgFlashcards(courseId, file, { contentNodeId });
        toast.success(
          t("flashcard.importApkgSuccess")
            .replace("{count}", String(res.saved))
            .replace("{title}", res.title),
        );
        void loadBatches();
        setRetryCount((c) => c + 1);
      } catch (error) {
        toast.error((error as Error).message || t("flashcard.importApkgFailed"));
      } finally {
        setImportingApkg(false);
      }
    },
    [contentNodeId, courseId, importingApkg, loadBatches, t],
  );

  const hasPersistedCards = cards.some((c) => Boolean(c.batch_id) && c.card_index !== undefined);
  const generateLabel = contentNodeId ? t("flashcard.generateChapter") : t("flashcard.generate");
  const generateShortLabel = contentNodeId ? t("flashcard.generateChapterShort") : t("flashcard.generateMore");
  const hasScopedConcepts = Boolean(conceptCoverage && conceptCoverage.total_concepts > 0);
  const missingConceptCount = conceptCoverage?.missing_concepts ?? 0;
  const conceptSyncButtonLabel = syncingByConcepts
    ? t("flashcard.syncByConceptsRunning")
    : missingConceptCount > 0
      ? t("flashcard.syncByConceptsMissing").replace("{count}", String(missingConceptCount))
      : t("flashcard.syncByConceptsCovered");
  const conceptSyncDisabled =
    !aiActionsEnabled || syncingByConcepts || submitting || !hasScopedConcepts || missingConceptCount === 0;

  const courseChapterBar = !contentNodeId ? (
    <div
      className="flex flex-wrap items-center gap-1 px-3 py-1.5 border-b border-border/50 bg-muted/15 shrink-0 w-full"
      data-testid="flashcard-filter-bar"
    >
      <button
        type="button"
        onClick={() => setUnassignedOnly(false)}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          !unassignedOnly
            ? "bg-primary text-primary-foreground font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="flashcard-filter-all"
      >
        {t("quiz.source.all")}
      </button>
      <button
        type="button"
        onClick={() => setUnassignedOnly(true)}
        className={`h-6 px-2 rounded-md text-[11px] transition-colors ${
          unassignedOnly
            ? "bg-primary text-primary-foreground font-medium"
            : "text-muted-foreground hover:bg-muted"
        }`}
        data-testid="flashcard-filter-unassigned"
      >
        {t("flashcard.chapter.unassignedFilter")}
      </button>
      {canEditCourse ? (
      <div className="ml-auto flex items-center gap-1">
        <input
          ref={apkgInputRef}
          type="file"
          accept=".apkg"
          className="hidden"
          data-testid="flashcard-import-apkg-input"
          onChange={(e) => void handleImportApkgChange(e)}
        />
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-6 px-2 text-[11px] text-muted-foreground hover:text-foreground"
          disabled={importingApkg || submitting}
          title={t("flashcard.importApkg")}
          data-testid="flashcard-import-apkg-btn"
          onClick={() => apkgInputRef.current?.click()}
        >
          <Upload className="size-3 mr-1" />
          {importingApkg ? t("flashcard.importingApkg") : t("flashcard.importApkg")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-6 px-2 text-[11px] text-muted-foreground hover:text-foreground"
          disabled={reconcilingChapters || submitting}
          title={t("quiz.chapter.reconcileAction")}
          data-testid="flashcard-reconcile-chapters-btn"
          onClick={() => void handleReconcileChapters()}
        >
          <FolderSync className={`size-3 mr-1 ${reconcilingChapters ? "animate-spin" : ""}`} />
          {t("quiz.chapter.reconcileAction")}
        </Button>
      </div>
      ) : null}
    </div>
  ) : null;

  if (loading) {
    return <BlockSkeleton type="flashcards" />;
  }

  if (cards.length === 0) {
    return (
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
        {courseChapterBar}
        <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
          {dueCount > 0 ? (
            <Badge variant="destructive" className="mb-3">
              {t("flashcard.cardsDueToday").replace("{count}", String(dueCount))}
            </Badge>
          ) : null}
          <h3 className="text-sm font-medium mb-1">{t("flashcard.title")}</h3>
          {loadError ? (
            <div role="alert" className="text-center space-y-2">
              <p className="text-sm text-destructive">{loadError}</p>
              <button
                type="button"
                onClick={() => {
                  setLoadError(null);
                  setRetryCount((c) => c + 1);
                }}
                className="text-xs text-brand hover:underline"
              >
                {t("common.retry")}
              </button>
            </div>
          ) : unassignedOnly && !contentNodeId ? (
            <>
              <p className="text-xs text-muted-foreground max-w-xs">
                {t("flashcard.chapter.emptyUnassigned")}
              </p>
              <Button
                className="mt-3"
                size="sm"
                variant="outline"
                data-testid="flashcard-filter-reset-btn"
                onClick={() => setUnassignedOnly(false)}
              >
                {t("quiz.filter.reset")}
              </Button>
            </>
          ) : (
            <>
              <p className="text-xs text-muted-foreground max-w-xs">
                {contentNodeId ? t("flashcard.emptyChapter") : t("flashcard.empty")}
              </p>
              {canEditCourse && !aiActionsEnabled ? <AiFeatureBlocked compact className="mt-3 w-full max-w-sm text-left" /> : null}
              {canEditCourse ? (
              <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                {hasScopedConcepts ? (
                  <Button
                    size="sm"
                    data-testid="flashcard-sync-concepts-btn"
                    onClick={() => void handleSyncByConcepts()}
                    disabled={conceptSyncDisabled}
                  >
                    <Sparkles className="size-3.5 mr-1" />
                    {conceptSyncButtonLabel}
                  </Button>
                ) : null}
                <Button
                  size="sm"
                  variant={hasScopedConcepts ? "outline" : "default"}
                  onClick={() => void handleGenerate()}
                  disabled={!aiActionsEnabled || syncingByConcepts}
                >
                  {generateLabel}
                </Button>
              </div>
              ) : null}
            </>
          )}
        </div>
      </div>
    );
  }

  if (index >= cards.length) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-center gap-3">
        <h3 className="text-sm font-medium">{t("flashcard.title")}</h3>
        <p className="text-xs text-muted-foreground">
          {t("flashcard.allDone").replace("{reviewed}", String(reviewed)).replace("{total}", String(cards.length))}
        </p>
        <div className="flex flex-wrap items-center justify-center gap-2 mt-1">
          {canEditCourse && aiActionsEnabled ? (
            <Button size="sm" onClick={() => void handleGenerate()}>
              + {generateShortLabel}
            </Button>
          ) : null}
          {canEditCourse && hasPersistedCards ? (
            <Button size="sm" variant="outline" onClick={() => setManageOpen(true)}>
              {t("flashcard.manage.action")}
            </Button>
          ) : null}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              restoredRef.current = false;
              setRetryCount((c) => c + 1);
            }}
          >
            <RefreshCw className="size-3.5 mr-1" />
            {t("flashcard.reloadDue")}
          </Button>
        </div>

        <FlashcardManageDialog
          open={manageOpen}
          cards={cards}
          onOpenChange={setManageOpen}
          onBatchArchived={applyArchivedRefs}
        />
      </div>
    );
  }

  const card = cards[index];
  const hasDraftCards = cards.some((c) => !c.batch_id);
  const cardCanMutate = Boolean(card.batch_id) && card.card_index !== undefined;

  return (
    <div
      role="region"
      aria-label={t("flashcard.title")}
      className="flex-1 min-h-0 flex flex-col overflow-hidden"
    >
      {courseChapterBar}
      <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin flex flex-col items-center justify-center gap-5 p-5">
      <div className="flex w-full max-w-md items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Badge variant="outline">
            {t("flashcard.reviewedCount").replace("{reviewed}", String(reviewed)).replace("{total}", String(cards.length))}
          </Badge>
          {useLector && (card as LectorFlashcard).lector_reason && (card as LectorFlashcard).lector_reason !== "due" ? (
            <Badge variant="secondary" className="text-[10px]">
              {(card as LectorFlashcard).lector_reason}
            </Badge>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          {canEditCourse && cardCanMutate ? (
            <>
              <button
                type="button"
                onClick={() => setEditOpen(true)}
                disabled={submitting}
                title={t("flashcard.edit.action")}
                aria-label={t("flashcard.edit.action")}
                data-testid="flashcard-edit-btn"
                className="rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors disabled:opacity-40"
              >
                <Pencil className="size-3.5" />
              </button>
              <button
                type="button"
                onClick={() =>
                  setDeleteTarget({
                    batch_id: card.batch_id!,
                    card_index: card.card_index!,
                  })
                }
                disabled={submitting}
                title={t("flashcard.delete.action")}
                aria-label={t("flashcard.delete.action")}
                data-testid="flashcard-delete-btn"
                className="rounded-md p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive transition-colors disabled:opacity-40"
              >
                <Trash2 className="size-3.5" />
              </button>
            </>
          ) : null}
          {canEditCourse && hasPersistedCards ? (
            <button
              type="button"
              onClick={() => setManageOpen(true)}
              disabled={submitting}
              title={t("flashcard.manage.action")}
              aria-label={t("flashcard.manage.action")}
              data-testid="flashcard-manage-btn"
              className="rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors disabled:opacity-40"
            >
              <ListChecks className="size-3.5" />
            </button>
          ) : null}
          {canEditCourse && (saveFailed || hasDraftCards) ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => void handleRetrySave()}
              disabled={saving || retryingSave || submitting}
            >
              {retryingSave ? "..." : t("flashcard.retrySave")}
            </Button>
          ) : null}
          {canEditCourse && hasScopedConcepts ? (
            <Button
              size="sm"
              variant="outline"
              className="h-7 px-2 text-xs"
              data-testid="flashcard-sync-concepts-btn"
              onClick={() => void handleSyncByConcepts()}
              disabled={conceptSyncDisabled}
            >
              <Sparkles className="size-3 mr-1" />
              {conceptSyncButtonLabel}
            </Button>
          ) : null}
          {canEditCourse && aiActionsEnabled ? (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 px-2 text-xs"
              onClick={() => void handleGenerate()}
              disabled={saving || retryingSave || submitting || syncingByConcepts}
            >
              + {generateShortLabel}
            </Button>
          ) : null}
        </div>
      </div>

      <FlashcardCard
        card={card}
        flipped={flipped}
        submitting={submitting}
        reviewError={reviewError}
        onFlip={handleFlip}
        onRate={handleRate}
        t={t}
      />

      <FlashcardEditDialog
        open={editOpen}
        card={card}
        onOpenChange={setEditOpen}
        onSaved={handleCardEdited}
      />

      <FlashcardManageDialog
        open={manageOpen}
        cards={cards}
        onOpenChange={setManageOpen}
        onBatchArchived={applyArchivedRefs}
      />

      <Dialog open={deleteTarget !== null} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <DialogContent data-testid="flashcard-delete-dialog">
          <DialogHeader>
            <DialogTitle>{t("flashcard.delete.confirmTitle")}</DialogTitle>
            <DialogDescription>{t("flashcard.delete.confirmDesc")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteTarget(null)} disabled={deleting}>
              {t("general.cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              data-testid="flashcard-delete-confirm-btn"
              onClick={() => void handleConfirmDelete()}
              disabled={deleting}
            >
              {deleting ? t("quiz.delete.deleting") : t("quiz.delete.confirmAction")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      </div>
    </div>
  );
}
