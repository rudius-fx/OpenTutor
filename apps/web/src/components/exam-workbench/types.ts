import type {
  ExamPaperProblemPreview,
  ProblemSetPaperProblemPreview,
  QuestionBankItem,
  SourcePriority,
} from "@/lib/api";

export type WorkbenchMode = "course" | "problem_set";

export interface WorkbenchChapterOption {
  id: string;
  title: string;
  depth: number;
}

export interface WorkbenchProblemItem {
  problem_id: string;
  question_type: string;
  question: string;
  difficulty_layer: number | null;
  source_priority: SourcePriority | string;
  source_label: string | null;
  knowledge_points: string[];
  problem_set_title?: string | null;
  section_title?: string | null;
  chapter_title?: string | null;
}

export interface WorkbenchSectionDraft {
  id: string;
  title: string;
  question_type: string;
  points_per_question: number;
  target_count: number | null;
  concept_ids: string[];
  problems: WorkbenchProblemItem[];
}

export function bankItemToWorkbenchProblem(item: QuestionBankItem): WorkbenchProblemItem {
  return {
    problem_id: item.id,
    question_type: item.question_type,
    question: item.question,
    difficulty_layer: item.difficulty_layer ?? 2,
    source_priority: item.source_priority ?? "exercise",
    source_label: item.source_label ?? null,
    knowledge_points: item.knowledge_points ?? [],
    problem_set_title: item.problem_set_title ?? null,
    section_title: item.section_title ?? null,
    chapter_title: item.chapter_title ?? null,
  };
}

export function examPreviewToWorkbenchProblem(
  item: ExamPaperProblemPreview,
): WorkbenchProblemItem {
  return {
    problem_id: item.problem_id,
    question_type: item.question_type,
    question: item.question,
    difficulty_layer: item.difficulty_layer ?? 2,
    source_priority: item.source_priority ?? "exercise",
    source_label: item.source_label ?? null,
    knowledge_points: item.knowledge_points ?? [],
  };
}

export function setPreviewToWorkbenchProblem(
  item: ProblemSetPaperProblemPreview,
): WorkbenchProblemItem {
  return {
    problem_id: item.problem_id,
    question_type: item.question_type,
    question: item.question,
    difficulty_layer: item.difficulty_layer ?? 2,
    source_priority: item.source_priority ?? "exercise",
    source_label: item.source_label ?? null,
    knowledge_points: item.knowledge_points ?? [],
  };
}

export function computeWorkbenchTotals(sections: WorkbenchSectionDraft[]) {
  let totalQuestions = 0;
  let totalPoints = 0;
  let totalGaps = 0;
  for (const sec of sections) {
    const count = sec.problems.length;
    totalQuestions += count;
    totalPoints += count * (Number(sec.points_per_question) || 0);
    if (sec.target_count != null && sec.target_count > count) {
      totalGaps += sec.target_count - count;
    }
  }
  return {
    totalQuestions,
    totalPoints: Math.round(totalPoints * 100) / 100,
    totalGaps,
  };
}

export function downloadMarkdownFile(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
