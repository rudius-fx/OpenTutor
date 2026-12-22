"use client";

import { useMemo, useState } from "react";
import { ArrowLeft, BookUp2, Save } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { useT, useTF } from "@/lib/i18n-context";
import {
  autofillExamPaperWorkbench,
  createManualExamPaper,
  createProblemSetSection,
  updateExamPaper,
  updateProblemSetSection,
  type CourseConceptItem,
  type ExamPaperDetail,
  type ExamPaperSectionInput,
  type ExamTemplate,
  type MountedProblemSetItem,
  type ProblemSetDetail,
  type ProblemSetPaperDetail,
  type PublishPaperToSetResponse,
  type SourceLabelItem,
} from "@/lib/api";
import { PoolPane } from "./pool-pane";
import { PublishToSetDialog } from "./publish-to-set-dialog";
import { StructurePane } from "./structure-pane";
import {
  computeWorkbenchTotals,
  examPreviewToWorkbenchProblem,
  setPreviewToWorkbenchProblem,
  type WorkbenchChapterOption,
  type WorkbenchMode,
  type WorkbenchProblemItem,
  type WorkbenchSectionDraft,
} from "./types";

const CN_NUMS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"];

function nextSectionPrefix(index: number) {
  return index >= 0 && index < CN_NUMS.length ? `${CN_NUMS[index]}、` : `${index + 1}. `;
}

function makeDefaultSections(defaultSectionTitle: string): WorkbenchSectionDraft[] {
  return [
    {
      id: "sec-1",
      title: `一、${defaultSectionTitle}`,
      question_type: "mc",
      points_per_question: 2,
      target_count: null,
      concept_ids: [],
      problems: [],
    },
  ];
}

function initSectionsFromCoursePaper(
  paper: ExamPaperDetail | null | undefined,
  defaultSectionTitle: string,
): WorkbenchSectionDraft[] {
  if (!paper || paper.sections.length === 0) {
    return makeDefaultSections(defaultSectionTitle);
  }
  return paper.sections.map((sec, idx) => ({
    id: sec.id || `sec-${idx + 1}`,
    title: sec.title,
    question_type: sec.question_type || "mc",
    points_per_question: sec.points_per_question || 2,
    target_count: sec.target_count ?? null,
    concept_ids: sec.concept_ids ?? [],
    problems: (sec.problems ?? []).map(examPreviewToWorkbenchProblem),
  }));
}

function initSectionsFromSetPaper(
  paper: ProblemSetPaperDetail | null | undefined,
  defaultSectionTitle: string,
): WorkbenchSectionDraft[] {
  if (!paper || paper.sections.length === 0) {
    return makeDefaultSections(defaultSectionTitle);
  }
  return paper.sections.map((sec, idx) => ({
    id: sec.id || `sec-${idx + 1}`,
    title: sec.title,
    question_type: sec.question_type || "mc",
    points_per_question: sec.points_per_question || 2,
    target_count: sec.target_count ?? null,
    concept_ids: [],
    problems: (sec.problems ?? []).map(setPreviewToWorkbenchProblem),
  }));
}

export interface PaperComposerWorkbenchProps {
  mode: WorkbenchMode;
  courseId?: string;
  problemSet?: ProblemSetDetail;
  initialCoursePaper?: ExamPaperDetail | null;
  initialSetPaper?: ProblemSetPaperDetail | null;
  mountedSets?: MountedProblemSetItem[];
  chapters?: WorkbenchChapterOption[];
  concepts?: CourseConceptItem[];
  templates?: ExamTemplate[];
  sourceLabels?: SourceLabelItem[];
  onSourceLabelsUpdated?: (labels: SourceLabelItem[]) => void;
  onSaved: () => void;
  onClose: () => void;
  onPublishedToSet?: (res: PublishPaperToSetResponse) => void;
}

export function PaperComposerWorkbench({
  mode,
  courseId,
  problemSet,
  initialCoursePaper,
  initialSetPaper,
  mountedSets = [],
  chapters = [],
  concepts = [],
  templates = [],
  sourceLabels = [],
  onSourceLabelsUpdated,
  onSaved,
  onClose,
  onPublishedToSet,
}: PaperComposerWorkbenchProps) {
  const t = useT();
  const tf = useTF();

  const isEditing =
    mode === "course" ? Boolean(initialCoursePaper?.id) : Boolean(initialSetPaper?.section_id);

  const [title, setTitle] = useState(() =>
    mode === "course"
      ? (initialCoursePaper?.title ?? "")
      : (initialSetPaper?.title ?? ""),
  );
  const [durationMinutes, setDurationMinutes] = useState(() => {
    const val =
      mode === "course"
        ? initialCoursePaper?.duration_minutes
        : initialSetPaper?.duration_minutes;
    return val != null ? String(val) : "120";
  });
  const [year, setYear] = useState(() =>
    mode === "problem_set" && initialSetPaper?.year != null
      ? String(initialSetPaper.year)
      : "",
  );
  const [sourceLabel, setSourceLabel] = useState(() =>
    mode === "course"
      ? (initialCoursePaper?.source_label ?? "")
      : (initialSetPaper?.source_label ?? ""),
  );

  const [sections, setSections] = useState<WorkbenchSectionDraft[]>(() =>
    mode === "course"
      ? initSectionsFromCoursePaper(initialCoursePaper, t("exam.manualDefaultSectionTitle"))
      : initSectionsFromSetPaper(initialSetPaper, t("exam.manualDefaultSectionTitle")),
  );
  const [activeSectionId, setActiveSectionId] = useState<string>(
    () => sections[0]?.id ?? "sec-1",
  );
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>(
    () => (mode === "course" ? (initialCoursePaper?.template_id ?? "") : ""),
  );

  const [mobileTab, setMobileTab] = useState<"pool" | "structure">("pool");
  const [saving, setSaving] = useState(false);
  const [autofilling, setAutofilling] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const effectiveActiveSection =
    sections.find((s) => s.id === activeSectionId) ?? sections[0];

  const selectedSectionByProblemId = useMemo(() => {
    const map = new Map<string, { sectionId: string; sectionTitle: string }>();
    for (const sec of sections) {
      for (const prob of sec.problems) {
        map.set(prob.problem_id, { sectionId: sec.id, sectionTitle: sec.title });
      }
    }
    return map;
  }, [sections]);

  const totals = useMemo(() => computeWorkbenchTotals(sections), [sections]);

  const handleAddProblems = (items: WorkbenchProblemItem[]) => {
    if (!effectiveActiveSection || items.length === 0) return;
    setSections((prev) => {
      const existing = new Set<string>();
      for (const s of prev) {
        for (const p of s.problems) existing.add(p.problem_id);
      }
      const fresh = items.filter((it) => !existing.has(it.problem_id));
      if (fresh.length === 0) return prev;
      return prev.map((sec) =>
        sec.id === effectiveActiveSection.id
          ? { ...sec, problems: [...sec.problems, ...fresh] }
          : sec,
      );
    });
  };

  const handleRemoveProblem = (problemId: string) => {
    setSections((prev) =>
      prev.map((sec) => ({
        ...sec,
        problems: sec.problems.filter((p) => p.problem_id !== problemId),
      })),
    );
  };

  const handleAddSection = () => {
    const nextIdx = sections.length;
    const newId = `sec-${Date.now().toString(36)}-${nextIdx + 1}`;
    const newSec: WorkbenchSectionDraft = {
      id: newId,
      title: `${nextSectionPrefix(nextIdx)}${t("exam.manualDefaultSectionTitle")}`,
      question_type: "mc",
      points_per_question: 2,
      target_count: null,
      concept_ids: [],
      problems: [],
    };
    setSections((prev) => [...prev, newSec]);
    setActiveSectionId(newId);
  };

  const handleDeleteSection = (sectionId: string) => {
    setSections((prev) => {
      if (prev.length <= 1) return prev;
      const next = prev.filter((s) => s.id !== sectionId);
      if (activeSectionId === sectionId && next[0]) {
        setActiveSectionId(next[0].id);
      }
      return next;
    });
  };

  const handleMoveSection = (sectionId: string, direction: -1 | 1) => {
    setSections((prev) => {
      const idx = prev.findIndex((s) => s.id === sectionId);
      const target = idx + direction;
      if (idx < 0 || target < 0 || target >= prev.length) return prev;
      const copy = [...prev];
      const [moved] = copy.splice(idx, 1);
      copy.splice(target, 0, moved);
      return copy;
    });
  };

  const handleUpdateSection = (
    sectionId: string,
    patch: Partial<
      Pick<
        WorkbenchSectionDraft,
        "title" | "question_type" | "points_per_question" | "target_count"
      >
    >,
  ) => {
    setSections((prev) =>
      prev.map((sec) => (sec.id === sectionId ? { ...sec, ...patch } : sec)),
    );
  };

  const handleMoveProblemInSection = (
    sectionId: string,
    problemId: string,
    direction: -1 | 1,
  ) => {
    setSections((prev) =>
      prev.map((sec) => {
        if (sec.id !== sectionId) return sec;
        const idx = sec.problems.findIndex((p) => p.problem_id === problemId);
        const target = idx + direction;
        if (idx < 0 || target < 0 || target >= sec.problems.length) return sec;
        const copy = [...sec.problems];
        const [moved] = copy.splice(idx, 1);
        copy.splice(target, 0, moved);
        return { ...sec, problems: copy };
      }),
    );
  };

  const handleTransferProblem = (
    fromSectionId: string,
    toSectionId: string,
    problemId: string,
  ) => {
    if (fromSectionId === toSectionId) return;
    setSections((prev) => {
      let moved: WorkbenchProblemItem | null = null;
      const stripped = prev.map((sec) => {
        if (sec.id !== fromSectionId) return sec;
        const found = sec.problems.find((p) => p.problem_id === problemId) ?? null;
        if (found) moved = found;
        return {
          ...sec,
          problems: sec.problems.filter((p) => p.problem_id !== problemId),
        };
      });
      if (!moved) return prev;
      return stripped.map((sec) =>
        sec.id === toSectionId ? { ...sec, problems: [...sec.problems, moved!] } : sec,
      );
    });
  };

  const runAutofill = async (
    targetSections: WorkbenchSectionDraft[],
    templateIdOverride?: string,
    onlySectionId?: string,
  ) => {
    if (mode !== "course" || !courseId) return;
    const reqSections = targetSections
      .filter((s) => !onlySectionId || s.id === onlySectionId)
      .filter((s) => s.target_count != null && s.target_count > s.problems.length)
      .map((s) => ({
        id: s.id,
        title: s.title,
        question_type: s.question_type,
        points_per_question: s.points_per_question,
        target_count: s.target_count!,
        existing_problem_ids: s.problems.map((p) => p.problem_id),
        concept_ids: s.concept_ids.length > 0 ? s.concept_ids : undefined,
      }));
    if (reqSections.length === 0) return;

    // 传入所有大题已有题 ID 避免跨大题重复（把非目标大题的已有题通过目标=已有透传给 global_used）
    const payloadSections = targetSections.map((s) => {
      const shouldFill =
        (!onlySectionId || s.id === onlySectionId) &&
        s.target_count != null &&
        s.target_count > s.problems.length;
      return {
        id: s.id,
        title: s.title,
        question_type: s.question_type,
        points_per_question: s.points_per_question,
        target_count: shouldFill ? s.target_count! : Math.max(1, s.problems.length),
        existing_problem_ids: s.problems.map((p) => p.problem_id),
        concept_ids: s.concept_ids.length > 0 ? s.concept_ids : undefined,
      };
    });

    setAutofilling(true);
    setError(null);
    try {
      const tplId = templateIdOverride ?? (selectedTemplateId || undefined);
      const res = await autofillExamPaperWorkbench(courseId, {
        template_id: tplId || null,
        sections: payloadSections,
      });
      const addedBySecId = new Map(
        res.sections.map((r) => [r.section_id, r.added_problems.map(examPreviewToWorkbenchProblem)]),
      );
      setSections((prev) =>
        prev.map((sec) => {
          const added = addedBySecId.get(sec.id) ?? [];
          if (added.length === 0) return sec;
          const seen = new Set(sec.problems.map((p) => p.problem_id));
          const unique = added.filter((p) => !seen.has(p.problem_id));
          return { ...sec, problems: [...sec.problems, ...unique] };
        }),
      );
      if (res.filled_count > 0) {
        toast.success(
          tf("exam.workbench.autofillDoneToast", {
            filled: res.filled_count,
            gap: res.remaining_gap_total,
          }),
        );
      } else {
        toast.info(t("exam.workbench.autofillNoMoreToast"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.workbench.autofillFailed"));
    } finally {
      setAutofilling(false);
    }
  };

  const handleApplyTemplate = (templateId: string) => {
    const tpl = templates.find((item) => item.id === templateId);
    if (!tpl) return;
    setSelectedTemplateId(templateId);
    if (!title.trim()) {
      setTitle(tpl.title);
    }
    if (tpl.duration_minutes != null) {
      setDurationMinutes(String(tpl.duration_minutes));
    }
    const nextSections: WorkbenchSectionDraft[] = tpl.sections.map((s, idx) => ({
      id: s.id || `sec-${idx + 1}`,
      title: s.title,
      question_type: s.question_type || "mc",
      points_per_question: s.points_per_question || 2,
      target_count: s.count,
      concept_ids: s.concept_ids ?? [],
      problems: [],
    }));
    setSections(nextSections);
    if (nextSections[0]) {
      setActiveSectionId(nextSections[0].id);
    }
    void runAutofill(nextSections, templateId);
  };

  const buildCourseSectionsInput = (): ExamPaperSectionInput[] =>
    sections.map((sec) => ({
      id: sec.id,
      title: sec.title.trim() || t("exam.manualDefaultSectionTitle"),
      question_type: sec.question_type,
      points_per_question: Number(sec.points_per_question) || 2,
      target_count: sec.target_count ?? Math.max(1, sec.problems.length),
      concept_ids: sec.concept_ids,
      problem_ids: sec.problems.map((p) => p.problem_id),
    }));

  const handleSave = async () => {
    const cleanedTitle = title.trim();
    if (!cleanedTitle) {
      setError(t("exam.workbench.titleRequired"));
      return;
    }
    const parsedDuration = durationMinutes.trim() ? Number(durationMinutes) : null;
    if (parsedDuration != null && (Number.isNaN(parsedDuration) || parsedDuration < 5 || parsedDuration > 600)) {
      setError(t("exam.workbench.durationInvalid"));
      return;
    }

    setSaving(true);
    setError(null);
    try {
      if (mode === "course" && courseId) {
        const secInput = buildCourseSectionsInput();
        if (initialCoursePaper?.id) {
          await updateExamPaper(initialCoursePaper.id, {
            title: cleanedTitle,
            duration_minutes: parsedDuration,
            source_label: sourceLabel.trim() || null,
            sections: secInput,
          });
          toast.success(t("exam.workbench.paperUpdatedToast"));
        } else {
          await createManualExamPaper(courseId, {
            title: cleanedTitle,
            duration_minutes: parsedDuration,
            source_label: sourceLabel.trim() || null,
            sections: secInput,
          });
          toast.success(t("exam.manualPaperCreated"));
        }
      } else if (mode === "problem_set" && problemSet?.id) {
        const parsedYear = year.trim() ? Number(year) : null;
        if (parsedYear != null && (Number.isNaN(parsedYear) || parsedYear < 1990 || parsedYear > 2100)) {
          setError(t("exam.workbench.yearInvalid"));
          setSaving(false);
          return;
        }
        const paperConfig = {
          duration_minutes: parsedDuration,
          year: parsedYear,
          source_label: sourceLabel.trim() || null,
          origin: initialSetPaper?.origin || "manual",
          sections: sections.map((sec) => ({
            id: sec.id,
            title: sec.title.trim() || t("exam.manualDefaultSectionTitle"),
            question_type: sec.question_type,
            points_per_question: Number(sec.points_per_question) || 2,
            target_count: sec.target_count ?? undefined,
            problem_ids: sec.problems.map((p) => p.problem_id),
          })),
        };
        if (initialSetPaper?.section_id) {
          await updateProblemSetSection(problemSet.id, initialSetPaper.section_id, {
            title: cleanedTitle,
            paper_config: paperConfig,
          });
          toast.success(t("exam.workbench.paperUpdatedToast"));
        } else {
          await createProblemSetSection(problemSet.id, {
            title: cleanedTitle,
            section_type: "paper",
            paper_config: paperConfig,
          });
          toast.success(t("exam.manualPaperCreated"));
        }
      }
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("exam.manualPaperFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      data-testid="paper-composer-workbench"
      className="mx-auto w-full max-w-7xl space-y-4 px-4 py-5 sm:px-6"
    >
      {/* 顶部统一操作栏 */}
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border/70 bg-card px-4 py-3">
        <div className="flex items-center gap-3 min-w-0">
          <Button type="button" size="sm" variant="ghost" onClick={onClose} className="gap-1.5">
            <ArrowLeft className="size-4" />
            {t("common.back")}
          </Button>
          <div className="min-w-0">
            <h2 className="truncate text-base font-semibold text-foreground">
              {isEditing
                ? t("exam.workbench.editHeading")
                : t("exam.workbench.createHeading")}
            </h2>
            <p className="text-xs text-muted-foreground">
              {tf("exam.workbench.headerStats", {
                questions: totals.totalQuestions,
                points: totals.totalPoints,
                sections: sections.length,
              })}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {mode === "course" && courseId && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={totals.totalQuestions === 0 || !title.trim()}
              onClick={() => setPublishOpen(true)}
              className="gap-1.5"
            >
              <BookUp2 className="size-3.5" />
              {t("exam.workbench.publishToSetBtn")}
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            disabled={saving || !title.trim()}
            onClick={() => void handleSave()}
            className="gap-1.5"
          >
            <Save className="size-3.5" />
            {saving
              ? t("exam.saving")
              : isEditing
                ? t("exam.workbench.saveChangesBtn")
                : t("exam.confirmManualPaperBtn")}
          </Button>
        </div>
      </header>

      {error && (
        <div className="rounded-xl border border-destructive/40 bg-destructive/10 px-4 py-2.5 text-xs text-destructive">
          {error}
        </div>
      )}

      {/* 移动端双 Tab 切换 */}
      <div className="flex gap-1.5 rounded-xl border border-border/60 bg-muted/30 p-1 lg:hidden">
        <button
          type="button"
          onClick={() => setMobileTab("pool")}
          className={`flex-1 rounded-lg py-2 text-xs font-medium transition-colors ${
            mobileTab === "pool"
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground"
          }`}
        >
          {t("exam.workbench.poolTitle")}
        </button>
        <button
          type="button"
          onClick={() => setMobileTab("structure")}
          className={`flex-1 rounded-lg py-2 text-xs font-medium transition-colors ${
            mobileTab === "structure"
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground"
          }`}
        >
          {tf("exam.workbench.mobileStructureTab", { count: totals.totalQuestions })}
        </button>
      </div>

      {/* 桌面端左右双栏 / 移动端按 Tab 显隐 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-start">
        <div className={`${mobileTab === "pool" ? "block" : "hidden"} lg:block lg:col-span-6`}>
          <PoolPane
            mode={mode}
            courseId={courseId}
            problemSet={problemSet}
            mountedSets={mountedSets}
            chapters={chapters}
            concepts={concepts}
            sourceLabels={sourceLabels}
            activeSectionTitle={effectiveActiveSection?.title ?? ""}
            selectedSectionByProblemId={selectedSectionByProblemId}
            onAddProblems={handleAddProblems}
            onRemoveProblem={handleRemoveProblem}
          />
        </div>

        <div
          className={`${
            mobileTab === "structure" ? "block" : "hidden"
          } lg:block lg:col-span-6 lg:sticky lg:top-4`}
        >
          <StructurePane
            mode={mode}
            courseId={courseId}
            title={title}
            durationMinutes={durationMinutes}
            year={year}
            sourceLabel={sourceLabel}
            sourceLabels={sourceLabels}
            templates={templates}
            selectedTemplateId={selectedTemplateId}
            autofilling={autofilling}
            sections={sections}
            activeSectionId={effectiveActiveSection?.id ?? ""}
            onTitleChange={setTitle}
            onDurationChange={setDurationMinutes}
            onYearChange={setYear}
            onSourceLabelChange={setSourceLabel}
            onSourceLabelsUpdated={onSourceLabelsUpdated}
            onSelectActiveSection={setActiveSectionId}
            onAddSection={handleAddSection}
            onDeleteSection={handleDeleteSection}
            onMoveSection={handleMoveSection}
            onUpdateSection={handleUpdateSection}
            onMoveProblemInSection={handleMoveProblemInSection}
            onTransferProblem={handleTransferProblem}
            onRemoveProblem={handleRemoveProblem}
            onApplyTemplate={mode === "course" ? handleApplyTemplate : undefined}
            onAutofillAllGaps={mode === "course" ? () => void runAutofill(sections) : undefined}
            onAutofillSectionGap={
              mode === "course" ? (secId) => void runAutofill(sections, undefined, secId) : undefined
            }
          />
        </div>
      </div>

      {/* 课程工作台草稿一键另存/发布到真题集 */}
      {mode === "course" && courseId && (
        <PublishToSetDialog
          open={publishOpen}
          onOpenChange={setPublishOpen}
          courseId={courseId}
          defaultPaperTitle={title.trim()}
          defaultDurationMinutes={durationMinutes.trim() ? Number(durationMinutes) : null}
          defaultSourceLabel={sourceLabel.trim() || null}
          draftSections={buildCourseSectionsInput()}
          onPublished={onPublishedToSet}
        />
      )}
    </div>
  );
}
