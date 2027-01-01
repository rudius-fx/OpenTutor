"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ChevronDown,
  ChevronUp,
  Eye,
  EyeOff,
  GitFork,
  Pause,
  Pencil,
  Play,
  Plus,
  Save,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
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
  applyProblemSrsAction,
  archiveProblem,
  createProblemSetProblem,
  deleteProblemSetProblem,
  forkCourseProblemSet,
  forkProblemSet,
  getProblemDetail,
  updateCourseProblemBinding,
  updateProblem,
  updateProblemSetProblem,
  type ContentNode,
  type ProblemSetSection,
  type QuestionBankItem,
  type QuizProblemDetail,
  type SourceLabelItem,
  type SourcePriority,
} from "@/lib/api";
import { SourceLabelCombobox } from "@/components/shared/source-label-combobox";
import { MarkdownRenderer } from "@/components/shared/markdown-renderer";
import { useT, useTF } from "@/lib/i18n-context";
import { flattenChapters } from "@/lib/content-tree";
import {
  getQuestionTypeLabel,
  normalizeQuestionType,
  PRACTICE_QUESTION_TYPE_ORDER,
} from "@/lib/question-types";
import { useUiOverlayStore } from "@/store/ui-overlay";
import { QuickCollectPopover } from "./quick-collect-popover";

const PRIORITY_OPTIONS: SourcePriority[] = [
  "past_exam",
  "predicted",
  "mock",
  "exercise",
  "ai_generated",
];

export interface ProblemDetailDrawerProps {
  mode: "course" | "problem_set";
  open: boolean;
  /** null + createMode=true 表示新建单题 */
  problemId: string | null;
  createMode?: boolean;
  bankItem?: QuestionBankItem | null;
  courseId?: string;
  problemSetId?: string;
  courseChapters?: ContentNode[];
  setChapters?: ProblemSetSection[];
  sourceLabels?: SourceLabelItem[];
  readOnly?: boolean;
  isGuest?: boolean;
  hasPrev?: boolean;
  hasNext?: boolean;
  onPrev?: () => void;
  onNext?: () => void;
  onSourceLabelsUpdated?: (labels: SourceLabelItem[]) => void;
  onForked?: (newSetId: string, focusedNewProblemId?: string | null) => void;
  /** 单题 AI 核验修复回调（仅当具备编辑权且启用 AI 时传入） */
  onAuditSingleProblem?: (problemId: string) => void;
  /** 递增时强制重新拉取当前同题详情，并保持/展开答案区 */
  refreshNonce?: number;
  /** 审核弹窗等上层 Dialog 打开期间，暂停抽屉的 Escape 与方向键监听 */
  disableEscapeClose?: boolean;
  onClose: () => void;
  onUpdated: () => void;
}

export function ProblemDetailDrawer({
  mode,
  open,
  problemId,
  createMode = false,
  bankItem = null,
  courseId,
  problemSetId,
  courseChapters = [],
  setChapters = [],
  sourceLabels = [],
  readOnly = false,
  isGuest = false,
  hasPrev = false,
  hasNext = false,
  onPrev,
  onNext,
  onSourceLabelsUpdated,
  onForked,
  onAuditSingleProblem,
  refreshNonce = 0,
  disableEscapeClose = false,
  onClose,
  onUpdated,
}: ProblemDetailDrawerProps) {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const openDrawer = useUiOverlayStore((s) => s.openDrawer);
  const closeDrawer = useUiOverlayStore((s) => s.closeDrawer);

  const [detail, setDetail] = useState<QuizProblemDetail | null>(null);
  const [loading, setLoading] = useState(false);
  // D23 铁律：答案与解析默认隐藏，点击才显示（新建态默认显示以便录入）
  const [revealAnswer, setRevealAnswer] = useState(createMode);
  const [isEditing, setIsEditing] = useState(createMode);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [forkConfirmOpen, setForkConfirmOpen] = useState(false);
  const [forking, setForking] = useState(false);

  // 表单草稿
  const [questionType, setQuestionType] = useState<string>("mc");
  const [question, setQuestion] = useState("");
  const [optionEntries, setOptionEntries] = useState<Array<{ key: string; value: string }>>([]);
  const [correctAnswer, setCorrectAnswer] = useState("");
  const [explanation, setExplanation] = useState("");
  const [difficultyLayer, setDifficultyLayer] = useState<number>(2);
  const [sourcePriority, setSourcePriority] = useState<SourcePriority>("exercise");
  const [sourceLabel, setSourceLabel] = useState<string>("");
  const [contentNodeId, setContentNodeId] = useState<string>("");
  const [initialContentNodeId, setInitialContentNodeId] = useState<string>("");
  const [sectionId, setSectionId] = useState<string>("");
  const [localHidden, setLocalHidden] = useState<boolean>(false);
  const [kpInput, setKpInput] = useState("");

  // 协调 CourseSubpageShell 的 ChatFab 避让
  useEffect(() => {
    if (!open) return;
    openDrawer();
    return () => {
      closeDrawer();
    };
  }, [open, openDrawer, closeDrawer]);

  // 键盘上下题切换（非编辑态，且无上层审核弹窗时）
  useEffect(() => {
    if (!open || isEditing || createMode || disableEscapeClose) return;
    const handler = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      if (e.key === "ArrowUp" && hasPrev && onPrev) {
        e.preventDefault();
        onPrev();
      } else if (e.key === "ArrowDown" && hasNext && onNext) {
        e.preventDefault();
        onNext();
      } else if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open, isEditing, createMode, disableEscapeClose, hasPrev, hasNext, onPrev, onNext, onClose]);

  const isExternal = Boolean(bankItem?.is_external);
  const canEditOriginal = !readOnly && (createMode || (bankItem ? bankItem.can_edit !== false : true));
  const canEditCourseBinding = mode === "course" && !readOnly && Boolean(courseId);

  useEffect(() => {
    setLocalHidden(Boolean(bankItem?.is_hidden));
  }, [bankItem?.id, bankItem?.is_hidden]);

  const lastLoadedRef = useRef<{ problemId: string | null; nonce: number }>({
    problemId: null,
    nonce: 0,
  });

  useEffect(() => {
    if (!open) return;
    if (createMode) {
      lastLoadedRef.current = { problemId: null, nonce: refreshNonce };
      setDetail(null);
      setLoading(false);
      setIsEditing(true);
      setRevealAnswer(true);
      setQuestionType("mc");
      setQuestion("");
      setOptionEntries([
        { key: "A", value: "" },
        { key: "B", value: "" },
        { key: "C", value: "" },
        { key: "D", value: "" },
      ]);
      setCorrectAnswer("");
      setExplanation("");
      setDifficultyLayer(2);
      setSourcePriority("exercise");
      setSourceLabel("");
      setSectionId("");
      setContentNodeId("");
      setInitialContentNodeId("");
      setKpInput("");
      return;
    }
    if (!problemId) return;
    const isSameProblemRefresh =
      lastLoadedRef.current.problemId === problemId &&
      lastLoadedRef.current.nonce !== refreshNonce;
    lastLoadedRef.current = { problemId, nonce: refreshNonce };

    let cancelled = false;
    setLoading(true);
    setRevealAnswer(isSameProblemRefresh);
    setIsEditing(false);
    getProblemDetail(problemId)
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        setQuestionType(normalizeQuestionType(res.question_type));
        setQuestion(res.question ?? "");
        const entries = Object.entries(res.options ?? {})
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([key, value]) => ({ key, value: String(value ?? "") }));
        setOptionEntries(entries);
        setCorrectAnswer(res.correct_answer ?? "");
        setExplanation(res.explanation ?? "");
        setDifficultyLayer(res.difficulty_layer ?? 2);
        setSourcePriority(res.source_priority ?? "exercise");
        setSourceLabel(res.source_label ?? "");
        const resolvedChapter = bankItem?.content_node_id ?? res.content_node_id ?? "";
        setContentNodeId(resolvedChapter);
        setInitialContentNodeId(resolvedChapter);
        setSectionId(bankItem?.section_id ?? "");
        setKpInput((res.knowledge_points ?? []).join("、"));
      })
      .catch((err) => {
        if (!cancelled) {
          toast.error(err instanceof Error ? err.message : tRef.current("bank.loadFailed"));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, createMode, problemId, refreshNonce, bankItem?.content_node_id, bankItem?.section_id]);

  const flatChapters = useMemo(() => flattenChapters(courseChapters), [courseChapters]);
  const chapterOptions = useMemo(
    () => setChapters.filter((s) => s.section_type === "chapter"),
    [setChapters],
  );

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !confirmDeleteOpen && !forkConfirmOpen) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, confirmDeleteOpen, forkConfirmOpen, onClose]);

  if (!open) return null;

  const supportsOptions =
    optionEntries.length > 0 || ["mc", "select_all"].includes(normalizeQuestionType(questionType));

  const handleAddOption = () => {
    const used = new Set(optionEntries.map((o) => o.key.toUpperCase()));
    let nextKey = "";
    for (let code = 65; code <= 90; code += 1) {
      const ch = String.fromCharCode(code);
      if (!used.has(ch)) {
        nextKey = ch;
        break;
      }
    }
    if (!nextKey) nextKey = String(optionEntries.length + 1);
    setOptionEntries((prev) => [...prev, { key: nextKey, value: "" }]);
  };

  const handleSave = async () => {
    if (!question.trim()) {
      toast.error(t("problemBank.drawer.questionRequired"));
      return;
    }
    setSaving(true);
    try {
      const kps = kpInput
        .split(/[,，;；、]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const optionsPayload: Record<string, string> | null = supportsOptions
        ? Object.fromEntries(
            optionEntries
              .map((o) => [o.key.trim(), o.value.trim()] as const)
              .filter(([k]) => Boolean(k)),
          )
        : null;

      if (createMode && problemSetId) {
        await createProblemSetProblem(problemSetId, {
          question_type: questionType,
          question: question.trim(),
          options: optionsPayload,
          correct_answer: correctAnswer.trim() || null,
          explanation: explanation.trim() || null,
          difficulty_layer: difficultyLayer,
          knowledge_points: kps,
          section_id: sectionId || null,
          source_priority: sourcePriority,
          source_label: sourceLabel.trim() || null,
        });
        toast.success(t("problemBank.drawer.created"));
        onUpdated();
        onClose();
        return;
      }

      if (!detail) return;
      const chapterChanged = contentNodeId !== initialContentNodeId;
      if (canEditOriginal) {
        if (mode === "problem_set" && problemSetId) {
          await updateProblemSetProblem(problemSetId, detail.id, {
            question_type: questionType,
            question: question.trim(),
            ...(supportsOptions ? { options: optionsPayload } : {}),
            ...(revealAnswer
              ? {
                  correct_answer: correctAnswer,
                  explanation,
                }
              : {}),
            difficulty_layer: difficultyLayer,
            knowledge_points: kps,
            section_id: sectionId || null,
            clear_section: !sectionId,
            source_priority: sourcePriority,
            source_label: sourceLabel.trim() || null,
          });
          const refreshed = await getProblemDetail(detail.id);
          setDetail(refreshed);
        } else {
          const updated = await updateProblem(detail.id, {
            question: question.trim(),
            ...(supportsOptions && optionsPayload ? { options: optionsPayload } : {}),
            ...(revealAnswer
              ? {
                  correct_answer: correctAnswer,
                  explanation,
                }
              : {}),
            difficulty_layer: difficultyLayer,
            source_priority: sourcePriority,
            source_label: sourceLabel.trim() || null,
            ...(!isExternal ? { content_node_id: contentNodeId || null } : {}),
            knowledge_points: kps,
          });
          setDetail(updated);
        }
      }
      if (canEditCourseBinding && courseId && (chapterChanged || !canEditOriginal)) {
        await updateCourseProblemBinding(courseId, detail.id, {
          content_node_id: contentNodeId || null,
          clear_content_node: !contentNodeId,
        });
        setInitialContentNodeId(contentNodeId);
      }
      setIsEditing(false);
      toast.success(t("bank.detail.saved"));
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleHidden = async () => {
    if (!detail || !courseId) return;
    try {
      const next = !localHidden;
      await updateCourseProblemBinding(courseId, detail.id, { is_hidden: next });
      setLocalHidden(next);
      toast.success(next ? t("bank.hiddenSuccess") : t("bank.unhiddenSuccess"));
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    }
  };

  const handleToggleSuspend = async () => {
    if (!detail) return;
    try {
      const nextAction = detail.review_suspended ? "resume" : "suspend";
      const res = await applyProblemSrsAction(detail.id, nextAction);
      setDetail((prev) => (prev ? { ...prev, review_suspended: res.review_suspended } : prev));
      toast.success(
        res.review_suspended ? t("bank.detail.suspendedToast") : t("bank.detail.resumedToast"),
      );
      onUpdated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    }
  };

  const handleConfirmDelete = async () => {
    if (!detail) return;
    setDeleting(true);
    try {
      if (mode === "problem_set" && problemSetId) {
        await deleteProblemSetProblem(problemSetId, detail.id);
      } else {
        await archiveProblem(detail.id);
      }
      toast.success(t("bank.detail.archivedToast"));
      setConfirmDeleteOpen(false);
      onUpdated();
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setDeleting(false);
    }
  };

  const handleConfirmFork = async () => {
    const srcSetId = bankItem?.problem_set_id || problemSetId;
    if (!srcSetId || !detail) return;
    setForking(true);
    try {
      if (mode === "course" && courseId) {
        const res = await forkCourseProblemSet(courseId, srcSetId, {
          replace_mount: true,
          focus_problem_id: detail.id,
        });
        toast.success(tf("problemBank.drawer.forkSuccess", { title: res.title }));
        setForkConfirmOpen(false);
        onUpdated();
        onForked?.(res.problem_set_id, res.focused_new_problem_id);
      } else {
        const res = await forkProblemSet(srcSetId, {
          focus_problem_id: detail.id,
        });
        toast.success(tf("problemBank.drawer.forkSuccess", { title: res.title }));
        setForkConfirmOpen(false);
        onForked?.(res.problem_set_id, res.focused_new_problem_id);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("common.actionFailed"));
    } finally {
      setForking(false);
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-[1px]"
        onClick={onClose}
      >
        <aside
          role="dialog"
          aria-modal="true"
          aria-label={
            createMode
              ? t("problemBank.drawer.createTitle")
              : isEditing
                ? t("bank.detail.editTitle")
                : t("bank.detail.title")
          }
          data-testid="problem-detail-drawer"
          className="w-full max-w-[min(100vw,36rem)] bg-background border-l border-border h-full flex flex-col shadow-2xl"
          onClick={(e) => e.stopPropagation()}
        >
          {/* 顶栏 */}
          <div className="flex items-center justify-between gap-2 px-5 py-3.5 border-b border-border">
            <div className="flex items-center gap-2 min-w-0">
              <h2 className="text-base font-semibold text-foreground truncate">
                {createMode
                  ? t("problemBank.drawer.createTitle")
                  : isEditing
                    ? t("bank.detail.editTitle")
                    : t("bank.detail.title")}
              </h2>
              {!createMode && (hasPrev || hasNext) && (
                <div className="inline-flex items-center rounded-md border border-border overflow-hidden">
                  <button
                    type="button"
                    disabled={!hasPrev}
                    onClick={onPrev}
                    title={t("problemBank.drawer.prev")}
                    className="p-1 text-muted-foreground hover:bg-muted disabled:opacity-30"
                  >
                    <ChevronUp className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={!hasNext}
                    onClick={onNext}
                    title={t("problemBank.drawer.next")}
                    className="p-1 text-muted-foreground hover:bg-muted border-l border-border disabled:opacity-30"
                  >
                    <ChevronDown className="size-3.5" />
                  </button>
                </div>
              )}
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              {!createMode && detail && !isGuest && (
                <QuickCollectPopover problemId={detail.id} compact />
              )}
              {!createMode && detail && !readOnly && (canEditOriginal || canEditCourseBinding) && !isEditing && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="h-7 gap-1 text-xs"
                  onClick={() => setIsEditing(true)}
                >
                  <Pencil className="size-3" />
                  {t("bank.detail.enterEdit")}
                </Button>
              )}
              <button
                type="button"
                onClick={onClose}
                className="p-1.5 rounded-lg hover:bg-muted text-muted-foreground"
                aria-label={t("common.close")}
              >
                <X className="size-4" />
              </button>
            </div>
          </div>

          {/* 正文区 */}
          <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
            {loading ? (
              <div className="py-12 text-center text-sm text-muted-foreground">
                {t("common.loading")}
              </div>
            ) : !createMode && !detail ? (
              <div className="py-12 text-center text-sm text-muted-foreground">
                {t("bank.loadFailed")}
              </div>
            ) : (
              <>
                {/* 只读外部题提示 + 原地一键 Fork */}
                {!createMode && !canEditOriginal && !isGuest && (
                  <div className="rounded-xl border border-amber-300/60 bg-amber-50/70 dark:bg-amber-950/30 dark:border-amber-800/60 px-3.5 py-2.5 flex items-center justify-between gap-3">
                    <div className="text-xs text-amber-900 dark:text-amber-200 space-y-0.5">
                      <div className="font-medium">{t("problemBank.drawer.readOnlyExternalTitle")}</div>
                      <div className="text-[11px] opacity-85">
                        {mode === "course"
                          ? t("problemBank.drawer.readOnlyCourseHint")
                          : t("problemBank.drawer.readOnlySetHint")}
                      </div>
                    </div>
                    {(bankItem?.problem_set_id || problemSetId) && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-7 shrink-0 gap-1 text-xs bg-background"
                        onClick={() => setForkConfirmOpen(true)}
                      >
                        <GitFork className="size-3" />
                        {t("problemBank.drawer.forkToEdit")}
                      </Button>
                    )}
                  </div>
                )}

                {/* 仅本课生效作用域区块（课程模式） */}
                {mode === "course" && !createMode && detail && (
                  <div className="rounded-xl border border-border bg-muted/25 p-3 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                        {t("problemBank.drawer.courseScopeTitle")}
                      </span>
                      {canEditCourseBinding && (
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 px-2 text-xs gap-1"
                          onClick={() => void handleToggleHidden()}
                        >
                          {localHidden ? <Eye className="size-3" /> : <EyeOff className="size-3" />}
                          {localHidden ? t("bank.action.unhide") : t("bank.action.hideInCourse")}
                        </Button>
                      )}
                    </div>
                    <div className="grid grid-cols-1 gap-2">
                      <label className="text-xs text-muted-foreground">
                        {t("bank.detail.chapter")}
                        <select
                          disabled={!canEditCourseBinding || !isEditing}
                          value={contentNodeId}
                          onChange={(e) => setContentNodeId(e.target.value)}
                          className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                        >
                          <option value="">{t("bank.unassignedChapter")}</option>
                          {flatChapters.map((ch) => (
                            <option key={ch.id} value={ch.id}>
                              {ch.label}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                  </div>
                )}

                {/* 原题编辑 / 预览区 */}
                <div className="space-y-3">
                  {mode === "course" && !createMode && (
                    <div className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      {t("problemBank.drawer.originalScopeTitle")}
                    </div>
                  )}

                  {/* 题型 / 难度 / 章节（题目集模式） */}
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                    <label className="text-xs text-muted-foreground">
                      {t("problemBank.drawer.questionType")}
                      <select
                        disabled={!isEditing || !canEditOriginal}
                        value={questionType}
                        onChange={(e) => setQuestionType(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                      >
                        {PRACTICE_QUESTION_TYPE_ORDER.map((qt) => (
                          <option key={qt} value={qt}>
                            {getQuestionTypeLabel(qt, t)}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label className="text-xs text-muted-foreground">
                      {t("bank.detail.difficulty")}
                      <select
                        disabled={!isEditing || !canEditOriginal}
                        value={difficultyLayer}
                        onChange={(e) => setDifficultyLayer(Number(e.target.value))}
                        className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                      >
                        <option value={1}>L1 · {t("bank.difficulty.1")}</option>
                        <option value={2}>L2 · {t("bank.difficulty.2")}</option>
                        <option value={3}>L3 · {t("bank.difficulty.3")}</option>
                      </select>
                    </label>

                    {mode === "problem_set" && (
                      <label className="text-xs text-muted-foreground col-span-2 sm:col-span-1">
                        {t("problemBank.drawer.setSection")}
                        <select
                          disabled={!isEditing || !canEditOriginal}
                          value={sectionId}
                          onChange={(e) => setSectionId(e.target.value)}
                          className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                        >
                          <option value="">{t("problemBank.unassignedSection")}</option>
                          {chapterOptions.map((sec) => (
                            <option key={sec.id} value={sec.id}>
                              {sec.title}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                  </div>

                  {/* 来源优先级 + 来源标签 */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <label className="text-xs text-muted-foreground">
                      {t("bank.detail.priority")}
                      <select
                        disabled={!isEditing || !canEditOriginal}
                        value={sourcePriority}
                        onChange={(e) => setSourcePriority(e.target.value as SourcePriority)}
                        className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                      >
                        {PRIORITY_OPTIONS.map((prio) => (
                          <option key={prio} value={prio}>
                            {t(`bank.priority.${prio}`)}
                          </option>
                        ))}
                      </select>
                    </label>

                    <div className="text-xs text-muted-foreground">
                      <span className="block mb-1">{t("bank.detail.sourceLabel")}</span>
                      {mode === "course" && courseId && isEditing && canEditOriginal ? (
                        <SourceLabelCombobox
                          courseId={courseId}
                          value={sourceLabel}
                          labels={sourceLabels}
                          onChange={setSourceLabel}
                          onLabelsUpdated={onSourceLabelsUpdated}
                        />
                      ) : (
                        <input
                          type="text"
                          disabled={!isEditing || !canEditOriginal}
                          value={sourceLabel}
                          onChange={(e) => setSourceLabel(e.target.value)}
                          placeholder={t("bank.detail.sourceLabelPlaceholder")}
                          className="w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                        />
                      )}
                    </div>
                  </div>

                  {/* 知识点 */}
                  <label className="block text-xs text-muted-foreground">
                    {t("bank.detail.knowledgePoints")}
                    <input
                      type="text"
                      disabled={!isEditing || !canEditOriginal}
                      value={kpInput}
                      onChange={(e) => setKpInput(e.target.value)}
                      placeholder={t("bank.detail.kpPlaceholder")}
                      className="mt-1 w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground disabled:opacity-70"
                    />
                  </label>

                  {/* 题干（支持 LaTeX 预览） */}
                  <div className="space-y-1.5">
                    <div className="text-xs font-medium text-muted-foreground">
                      {t("bank.detail.question")}
                    </div>
                    {isEditing && canEditOriginal ? (
                      <>
                        <textarea
                          rows={5}
                          value={question}
                          onChange={(e) => setQuestion(e.target.value)}
                          placeholder={t("problemBank.drawer.questionPlaceholder")}
                          className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-brand"
                        />
                        {question.trim() && (
                          <div className="rounded-lg border border-border/70 bg-muted/20 px-3.5 py-2.5 text-sm">
                            <div className="text-[10px] text-muted-foreground mb-1">
                              {t("problemBank.drawer.latexPreview")}
                            </div>
                            <MarkdownRenderer content={question} />
                          </div>
                        )}
                      </>
                    ) : (
                      <div className="rounded-xl border border-border bg-card p-4 text-sm text-foreground">
                        <MarkdownRenderer content={question} />
                      </div>
                    )}
                  </div>

                  {/* 动态选项 A–Z */}
                  {supportsOptions && (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-medium text-muted-foreground">
                          {t("bank.detail.options")}
                        </span>
                        {isEditing && canEditOriginal && (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-6 px-2 text-xs gap-1"
                            onClick={handleAddOption}
                          >
                            <Plus className="size-3" />
                            {t("bank.detail.addOption")}
                          </Button>
                        )}
                      </div>
                      <div className="space-y-1.5">
                        {optionEntries.map((entry, idx) => (
                          <div key={`${entry.key}-${idx}`} className="flex items-start gap-2">
                            <span className="mt-1.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md bg-muted text-xs font-semibold text-foreground">
                              {entry.key}
                            </span>
                            {isEditing && canEditOriginal ? (
                              <>
                                <input
                                  type="text"
                                  value={entry.value}
                                  onChange={(e) =>
                                    setOptionEntries((prev) =>
                                      prev.map((it, i) =>
                                        i === idx ? { ...it, value: e.target.value } : it,
                                      ),
                                    )
                                  }
                                  className="flex-1 rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs text-foreground"
                                />
                                <button
                                  type="button"
                                  onClick={() =>
                                    setOptionEntries((prev) => prev.filter((_, i) => i !== idx))
                                  }
                                  className="mt-1 p-1 text-muted-foreground hover:text-destructive"
                                  aria-label={t("common.delete")}
                                >
                                  <Trash2 className="size-3.5" />
                                </button>
                              </>
                            ) : (
                              <div className="flex-1 rounded-lg border border-border/70 bg-card/60 px-2.5 py-1.5 text-sm">
                                <MarkdownRenderer content={entry.value} />
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* D23 参考答案与解析（默认折叠防剧透） */}
                  <div className="rounded-xl border border-border bg-card/50 p-3.5 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-medium text-foreground">
                        {t("bank.detail.answerAndExplanation")}
                      </span>
                      <div className="flex items-center gap-1">
                        {!createMode && problemId && canEditOriginal && onAuditSingleProblem && (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={isEditing}
                            title={isEditing ? t("problemBank.audit.disabledWhileEditing") : undefined}
                            className="h-7 px-2 text-xs gap-1"
                            onClick={() => onAuditSingleProblem(problemId)}
                          >
                            <ShieldCheck className="size-3.5 text-brand" />
                            {t("problemBank.audit.singleBtn")}
                          </Button>
                        )}
                        {!createMode && (
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            className="h-7 px-2 text-xs gap-1"
                            onClick={() => setRevealAnswer((prev) => !prev)}
                          >
                            {revealAnswer ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                            {revealAnswer ? t("bank.detail.hideAnswer") : t("bank.detail.revealAnswer")}
                          </Button>
                        )}
                      </div>
                    </div>

                    {revealAnswer ? (
                      <div className="space-y-3">
                        <div>
                          <div className="text-[11px] font-medium text-muted-foreground mb-1.5">
                            {t("bank.detail.correctAnswer")}
                          </div>
                          {isEditing && canEditOriginal ? (
                            <div className="space-y-1.5">
                              <textarea
                                rows={4}
                                value={correctAnswer}
                                onChange={(e) => setCorrectAnswer(e.target.value)}
                                className="w-full rounded-lg border border-border bg-background px-3 py-2 text-xs leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-brand"
                              />
                              {correctAnswer.trim() && (
                                <div className="rounded-lg border border-emerald-200/70 dark:border-emerald-900/50 bg-emerald-50/40 dark:bg-emerald-950/20 px-3 py-2 text-xs">
                                  <div className="text-[10px] text-muted-foreground mb-1">
                                    {t("problemBank.drawer.latexPreview")}
                                  </div>
                                  <MarkdownRenderer content={correctAnswer} compact />
                                </div>
                              )}
                            </div>
                          ) : (
                            <div className="rounded-lg bg-emerald-50/60 dark:bg-emerald-950/30 border border-emerald-200/70 dark:border-emerald-900/50 border-l-2 border-l-emerald-500 px-3.5 py-2.5 text-sm text-foreground">
                              <MarkdownRenderer content={correctAnswer || t("bank.detail.noAnswer")} />
                            </div>
                          )}
                        </div>
                        <div>
                          <div className="text-[11px] font-medium text-muted-foreground mb-1.5">
                            {t("bank.detail.explanation")}
                          </div>
                          {isEditing && canEditOriginal ? (
                            <div className="space-y-1.5">
                              <textarea
                                rows={5}
                                value={explanation}
                                onChange={(e) => setExplanation(e.target.value)}
                                className="w-full rounded-lg border border-border bg-background px-3 py-2 text-xs leading-relaxed text-foreground focus:outline-none focus:ring-1 focus:ring-brand"
                              />
                              {explanation.trim() && (
                                <div className="rounded-lg border border-border/70 bg-muted/20 px-3 py-2 text-xs">
                                  <div className="text-[10px] text-muted-foreground mb-1">
                                    {t("problemBank.drawer.latexPreview")}
                                  </div>
                                  <MarkdownRenderer content={explanation} compact />
                                </div>
                              )}
                            </div>
                          ) : (
                            <div className="rounded-lg border border-border/70 border-l-2 border-l-brand/50 bg-background px-3.5 py-2.5 text-sm text-foreground">
                              <MarkdownRenderer content={explanation || t("bank.detail.noExplanation")} />
                            </div>
                          )}
                        </div>
                      </div>
                    ) : (
                      <p className="text-xs text-muted-foreground">{t("bank.detail.answerHiddenHint")}</p>
                    )}
                  </div>
                </div>
              </>
            )}
          </div>

          {/* 底部操作条 */}
          <div className="flex items-center justify-between gap-2 px-5 py-3 border-t border-border bg-background">
            <div className="flex items-center gap-1.5">
              {!createMode && detail && !isGuest && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-8 text-xs gap-1"
                  onClick={() => void handleToggleSuspend()}
                >
                  {detail.review_suspended ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
                  {detail.review_suspended ? t("bank.detail.resumeReview") : t("bank.detail.suspendReview")}
                </Button>
              )}
              {!createMode && detail && canEditOriginal && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-8 text-xs text-destructive hover:text-destructive gap-1"
                  onClick={() => setConfirmDeleteOpen(true)}
                >
                  <Trash2 className="size-3.5" />
                  {t("common.delete")}
                </Button>
              )}
            </div>

            <div className="flex items-center gap-2">
              {isEditing ? (
                <>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={saving}
                    onClick={() => (createMode ? onClose() : setIsEditing(false))}
                  >
                    {t("common.cancel")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    disabled={saving}
                    onClick={() => void handleSave()}
                    className="gap-1.5"
                  >
                    <Save className="size-3.5" />
                    {saving ? t("common.saving") : t("common.save")}
                  </Button>
                </>
              ) : (
                <Button type="button" size="sm" variant="outline" onClick={onClose}>
                  {t("common.close")}
                </Button>
              )}
            </div>
          </div>
        </aside>
      </div>

      {/* 删除二次确认 */}
      <Dialog open={confirmDeleteOpen} onOpenChange={setConfirmDeleteOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>{t("problemBank.drawer.deleteConfirmTitle")}</DialogTitle>
            <DialogDescription>{t("problemBank.drawer.deleteConfirmDesc")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setConfirmDeleteOpen(false)}
              disabled={deleting}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              onClick={() => void handleConfirmDelete()}
              disabled={deleting}
            >
              {deleting ? t("common.deleting") : t("common.confirmDelete")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 原地一键 Fork 确认（明确说明将替换本课挂载） */}
      <Dialog open={forkConfirmOpen} onOpenChange={setForkConfirmOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <GitFork className="size-4 text-brand" />
              {t("problemBank.drawer.forkConfirmTitle")}
            </DialogTitle>
            <DialogDescription>
              {mode === "course"
                ? t("problemBank.drawer.forkConfirmCourseDesc")
                : t("problemBank.drawer.forkConfirmSetDesc")}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setForkConfirmOpen(false)}
              disabled={forking}
            >
              {t("common.cancel")}
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => void handleConfirmFork()}
              disabled={forking}
              className="gap-1.5"
            >
              <GitFork className="size-3.5" />
              {forking ? t("common.saving") : t("problemBank.drawer.forkConfirmAction")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
