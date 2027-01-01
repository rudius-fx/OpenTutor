/**
 * 独立题库 API 层（v0.15.0：D14 / D15 / D16 / D23）。
 *
 * 对应后端 `apps/api/routers/question_bank.py`。
 */

import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";
import type { NoteCoverage, QuizRoundDetail } from "./practice";

export type SourcePriority =
  | "past_exam"
  | "predicted"
  | "mock"
  | "exercise"
  | "ai_generated";

export type BankStatus = "in_bank" | "staging";

export type PaperKind = "past_exam" | "mock" | "practice";
export type ShieldOverride = "lock" | "unlock";

export interface PaperShieldState {
  target_type: "section" | "course_paper" | string;
  target_id: string;
  paper_kind: PaperKind | string;
  default_shield: boolean;
  effective_shield: boolean;
  reason: string;
  user_override: ShieldOverride | null;
  completed_at: string | null;
}

export interface ShieldedPaperSummary {
  paper_id: string;
  target_type: "section" | "course_paper" | string;
  title: string;
  problem_set_id: string | null;
  hidden_count: number;
  paper_kind: PaperKind | string;
  reason: string;
}

export interface QuestionBankItem {
  id: string;
  course_id: string | null;
  problem_set_id?: string | null;
  problem_set_title?: string | null;
  section_id?: string | null;
  section_title?: string | null;
  is_external?: boolean;
  can_edit?: boolean;
  is_hidden?: boolean;
  content_node_id: string | null;
  chapter_title: string | null;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  difficulty_layer: number;
  knowledge_points: string[];
  source: string | null;
  source_category: "imported" | "ai_generated";
  source_priority: SourcePriority;
  source_label?: string | null;
  source_weight: number;
  bank_status: BankStatus;
  is_daily_eligible: boolean;
  is_exam_protected?: boolean;
  protected_paper_ids?: string[];
  protected_paper_titles?: string[];
  has_answer: boolean;
  has_explanation: boolean;
  is_unclassified: boolean;
  review_suspended: boolean;
  note_coverage: NoteCoverage | null;
  total_attempts: number;
  correct_attempts: number;
  accuracy: number | null;
  created_at: string | null;
}

export interface QuestionBankListResponse {
  course_id: string;
  total: number;
  limit: number;
  offset: number;
  exam_protected_hidden_count?: number;
  shielded_papers?: ShieldedPaperSummary[];
  items: QuestionBankItem[];
}

export interface QuestionBankSummaryBySet {
  problem_set_id: string;
  title: string;
  count: number;
  is_default: boolean;
  is_external: boolean;
}

export interface QuestionBankSummary {
  course_id: string;
  total_in_bank: number;
  staging_ai_count: number;
  hidden_count?: number;
  unclassified_count: number;
  missing_solution_count: number;
  by_type: Record<string, number>;
  by_difficulty: Record<string, number>;
  by_priority: Record<string, number>;
  by_problem_set?: QuestionBankSummaryBySet[];
  difficulty_structure: Record<string, number>;
}

export interface AlignConceptsResult {
  course_id: string;
  dry_run?: boolean;
  total_problems?: number;
  already_aligned?: number;
  aligned?: number;
  unmatched?: number;
  wrong_answers_updated?: number;
}

export interface PullForConceptResponse {
  course_id: string;
  concept_id: string;
  concept_name: string;
  difficulty_structure: Record<string, number>;
  available_unanswered: Record<string, number>;
  selected_count: number;
  generated_count: number;
  missing_by_difficulty: Record<string, number>;
  problem_ids: string[];
  round: QuizRoundDetail | null;
  warnings: string[];
}

export interface SourceLabelItem {
  label: string;
  count: number;
}

export async function listSourceLabels(
  courseId: string,
): Promise<{ course_id: string; labels: SourceLabelItem[] }> {
  return request(`/question-bank/${courseId}/source-labels`);
}

export async function createSourceLabel(
  courseId: string,
  label: string,
): Promise<{ label: string; created: boolean; labels: SourceLabelItem[] }> {
  return request(`/question-bank/${courseId}/source-labels`, {
    method: "POST",
    body: JSON.stringify({ label }),
  });
}

export async function getQuestionBankSummary(courseId: string): Promise<QuestionBankSummary> {
  return request(`/question-bank/${courseId}/summary`);
}

export async function listQuestionBank(
  courseId: string,
  params?: {
    problemSetId?: string;
    sectionId?: string;
    includeHidden?: boolean;
    hiddenOnly?: boolean;
    contentNodeId?: string;
    includeDescendants?: boolean;
    unassignedChapterOnly?: boolean;
    concept?: string;
    questionType?: string;
    difficultyLayer?: number;
    sourcePriority?: "all" | SourcePriority;
    sourceLabel?: string;
    attemptStatus?: "all" | "unanswered" | "wrong_ever" | "attempted";
    examEligibleOnly?: boolean;
    unclassifiedOnly?: boolean;
    missingSolutionOnly?: boolean;
    includeStaging?: boolean;
    includeExamProtected?: boolean;
    unlockedPaperIds?: string[];
    lockedPaperIds?: string[];
    q?: string;
    sortBy?: "question_type" | "priority" | "difficulty" | "accuracy" | "created_at";
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  },
  options?: { signal?: AbortSignal },
): Promise<QuestionBankListResponse> {
  const search = new URLSearchParams();
  if (params?.problemSetId) search.set("problem_set_id", params.problemSetId);
  if (params?.sectionId) search.set("section_id", params.sectionId);
  if (params?.includeHidden) search.set("include_hidden", "true");
  if (params?.hiddenOnly) search.set("hidden_only", "true");
  if (params?.contentNodeId) search.set("content_node_id", params.contentNodeId);
  if (params?.includeDescendants !== undefined) {
    search.set("include_descendants", String(params.includeDescendants));
  }
  if (params?.unassignedChapterOnly) {
    search.set("unassigned_chapter_only", "true");
  }
  if (params?.concept) search.set("concept", params.concept);
  if (params?.questionType && params.questionType !== "all") {
    search.set("question_type", params.questionType);
  }
  if (params?.difficultyLayer != null) {
    search.set("difficulty_layer", String(params.difficultyLayer));
  }
  if (params?.sourcePriority && params.sourcePriority !== "all") {
    search.set("source_priority", params.sourcePriority);
  }
  if (params?.sourceLabel && params.sourceLabel.trim()) {
    search.set("source_label", params.sourceLabel.trim());
  }
  if (params?.attemptStatus && params.attemptStatus !== "all") {
    search.set("attempt_status", params.attemptStatus);
  }
  if (params?.examEligibleOnly) search.set("exam_eligible_only", "true");
  if (params?.unclassifiedOnly) search.set("unclassified_only", "true");
  if (params?.missingSolutionOnly) search.set("missing_solution_only", "true");
  if (params?.includeStaging) search.set("include_staging", "true");
  if (params?.includeExamProtected) search.set("include_exam_protected", "true");
  for (const pid of params?.unlockedPaperIds ?? []) {
    search.append("unlocked_paper_ids", pid);
  }
  for (const pid of params?.lockedPaperIds ?? []) {
    search.append("locked_paper_ids", pid);
  }
  if (params?.q && params.q.trim()) search.set("q", params.q.trim());
  if (params?.sortBy) search.set("sort_by", params.sortBy);
  if (params?.limit != null) search.set("limit", String(params.limit));
  if (params?.offset != null) search.set("offset", String(params.offset));
  const qs = search.toString();
  const signal = params?.signal ?? options?.signal;
  return request(
    `/question-bank/${courseId}${qs ? `?${qs}` : ""}`,
    signal ? { signal } : undefined,
  );
}

export interface BatchUpdateBankProblemsPayload {
  problem_ids: string[];
  content_node_id?: string | null;
  clear_content_node?: boolean;
  source_priority?: SourcePriority;
  source_label?: string | null;
}

export interface BatchUpdateBankProblemsResponse {
  updated_count: number;
  updated_ids: string[];
  skipped_count: number;
  skipped_external_count?: number;
}

export async function batchUpdateQuestionBankProblems(
  courseId: string,
  payload: BatchUpdateBankProblemsPayload,
): Promise<BatchUpdateBankProblemsResponse> {
  return request(`/question-bank/${courseId}/batch-update`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function setCourseProblemsVisibility(
  courseId: string,
  problemIds: string[],
  isHidden: boolean,
): Promise<{ updated_count: number; updated_ids: string[]; skipped_count: number; is_hidden: boolean }> {
  return request(`/question-bank/${courseId}/visibility`, {
    method: "POST",
    body: JSON.stringify({ problem_ids: problemIds, is_hidden: isHidden }),
  });
}

export async function updateCourseProblemBinding(
  courseId: string,
  problemId: string,
  payload: {
    content_node_id?: string | null;
    clear_content_node?: boolean;
    is_hidden?: boolean;
  },
): Promise<{ course_id: string; problem_id: string; content_node_id: string | null; is_hidden: boolean }> {
  return request(`/question-bank/${courseId}/problems/${problemId}/binding`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function alignQuestionBankConcepts(courseId: string): Promise<AlignConceptsResult> {
  const res = await apiFetch(`/question-bank/${courseId}/align-concepts`, {
    method: "POST",
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function pullProblemsForConcept(
  courseId: string,
  payload: {
    concept_id: string;
    auto_generate_missing?: boolean;
    start_round?: boolean;
    replace_active_round?: boolean;
    type_order?: string[];
  },
): Promise<PullForConceptResponse> {
  const res = await apiFetch(`/question-bank/${courseId}/pull-for-concept`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export type BankAttemptStatus =
  | "all"
  | "unanswered"
  | "wrong_ever"
  | "low_accuracy"
  | "attempted";

export type BankPracticeOrder =
  | "default"
  | "random"
  | "lowest_accuracy"
  | "difficulty_asc"
  | "difficulty_desc";

export interface BankPracticeSetRequest {
  problem_set_id?: string;
  content_node_ids?: string[];
  include_descendants?: boolean;
  concepts?: string[];
  question_types?: string[];
  difficulty_layers?: Array<1 | 2 | 3>;
  source_priorities?: SourcePriority[];
  source_labels?: string[];
  problem_ids?: string[];
  attempt_status?: BankAttemptStatus;
  accuracy_threshold?: number;
  include_staging?: boolean;
  exclude_ungradable?: boolean;
  include_exam_protected?: boolean;
  unlocked_paper_ids?: string[];
  locked_paper_ids?: string[];
  q?: string;
  order?: BankPracticeOrder;
  limit?: number;
  preview_only?: boolean;
}

export interface BankPracticeSetResponse {
  course_id: string | null;
  problem_set_id?: string | null;
  total_matched: number;
  excluded_ungradable_count: number;
  excluded_exam_protected_count?: number;
  selected_count: number;
  items: QuestionBankItem[];
}

export async function buildQuestionBankPracticeSet(
  courseId: string,
  payload: BankPracticeSetRequest,
): Promise<BankPracticeSetResponse> {
  return request(`/question-bank/${courseId}/practice-set`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
