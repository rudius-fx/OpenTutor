/**
 * 独立题目集（ProblemSet）工坊 API 层（v0.44.0）。
 *
 * 对应后端 `apps/api/routers/problem_sets.py` 与 `POST /api/wrong-answers/{id}/master`。
 */

import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";
import type {
  ExamAnswerInput,
  ExamHistoryItem,
  ExamReport,
  ExamRoundActive,
  GuestExamGradePayload,
} from "./exams";
import type {
  BankPracticeSetResponse,
  PaperKind,
  PaperShieldState,
  QuestionBankItem,
  ShieldOverride,
  ShieldedPaperSummary,
  SourcePriority,
} from "./question-bank";
import type {
  ApplySolutionFixesResponse,
  AuditSolutionsResponse,
  BatchCompleteSolutionsResult,
  SolutionFixItemPayload,
} from "./practice";

export type ProblemSetOrganizationMode = "flat" | "workbook" | "past_papers";
export type ProblemSetSectionType = "chapter" | "paper";
export type ProblemSetVisibility = "private" | "internal_public" | "guest_public";

export interface ProblemSetPaperSectionConfig {
  id?: string;
  title: string;
  question_type: string;
  points_per_question: number;
  target_count?: number | null;
  problem_ids: string[];
}

export interface ProblemSetPaperConfig {
  duration_minutes?: number | null;
  total_points?: number | null;
  year?: number | null;
  source_label?: string | null;
  origin?: string | null;
  legacy_asset_id?: string | null;
  paper_kind?: PaperKind | null;
  exam_shield?: boolean | null;
  sections?: ProblemSetPaperSectionConfig[];
}

export interface ProblemSetSection {
  id: string;
  problem_set_id: string;
  parent_id: string | null;
  section_type: ProblemSetSectionType | string;
  title: string;
  description: string | null;
  order_index: number;
  problem_count: number;
  paper_config: ProblemSetPaperConfig | null;
  paper_shield?: PaperShieldState | null;
  created_at: string;
  updated_at: string;
}

export interface ProblemSetSummary {
  id: string;
  owner_id: string;
  owner_name: string | null;
  title: string;
  description: string | null;
  organization_mode: ProblemSetOrganizationMode | string;
  visibility: ProblemSetVisibility | string;
  is_featured: boolean;
  is_course_default: boolean;
  tags: string[];
  problem_count: number;
  chapter_count: number;
  paper_count: number;
  mounted_course_count: number;
  total_mount_count?: number;
  include_in_today_queue: boolean;
  user_answered_count: number;
  user_wrong_count: number;
  forked_from_id?: string | null;
  forked_from_title?: string | null;
  has_upstream_lineage?: boolean;
  last_synced_at?: string | null;
  can_edit: boolean;
  can_moderate: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProblemSetListResponse {
  total: number;
  items: ProblemSetSummary[];
}

export interface ProblemSetDetail extends ProblemSetSummary {
  can_publish_guest: boolean;
  sections: ProblemSetSection[];
  by_question_type: Record<string, number>;
  by_difficulty: Record<string, number>;
  knowledge_points: string[];
}

export interface ProblemSetCreatePayload {
  title: string;
  description?: string | null;
  organization_mode?: ProblemSetOrganizationMode;
  visibility?: ProblemSetVisibility;
  tags?: string[];
}

export interface ProblemSetUpdatePayload {
  title?: string;
  description?: string | null;
  organization_mode?: ProblemSetOrganizationMode;
  visibility?: ProblemSetVisibility;
  is_featured?: boolean;
  tags?: string[];
}

export interface ProblemSetSectionCreatePayload {
  title: string;
  section_type?: ProblemSetSectionType;
  parent_id?: string | null;
  description?: string | null;
  order_index?: number;
  paper_config?: ProblemSetPaperConfig | null;
}

export interface ProblemSetSectionUpdatePayload {
  title?: string;
  parent_id?: string | null;
  clear_parent?: boolean;
  description?: string | null;
  order_index?: number;
  paper_config?: ProblemSetPaperConfig | null;
}

export interface ProblemSetProblemCreatePayload {
  question_type: string;
  question: string;
  options?: Record<string, string> | null;
  correct_answer?: string | null;
  explanation?: string | null;
  difficulty_layer?: number | null;
  knowledge_points?: string[];
  section_id?: string | null;
  source_priority?: SourcePriority | null;
  source_label?: string | null;
}

export interface ProblemSetProblemUpdatePayload {
  question_type?: string;
  question?: string;
  options?: Record<string, string> | null;
  correct_answer?: string | null;
  explanation?: string | null;
  difficulty_layer?: number | null;
  knowledge_points?: string[];
  section_id?: string | null;
  clear_section?: boolean;
  source_priority?: SourcePriority | null;
  source_label?: string | null;
}

export interface ProblemSetProblemsResponse {
  problem_set_id?: string;
  total: number;
  limit?: number;
  offset?: number;
  exam_protected_hidden_count?: number;
  shielded_papers?: ShieldedPaperSummary[];
  items: (QuestionBankItem & { section_id?: string | null; section_title?: string | null })[];
}

export interface ProblemSetPracticePayload {
  section_id?: string | null;
  question_types?: string[];
  difficulty_layers?: number[];
  knowledge_point?: string | null;
  status?: "all" | "unanswered" | "answered" | "attempted" | "wrong" | "wrong_ever" | "low_accuracy" | "mastered";
  attempt_status?: "all" | "unanswered" | "answered" | "attempted" | "wrong" | "wrong_ever" | "low_accuracy" | "mastered";
  problem_ids?: string[];
  source_priorities?: string[];
  source_labels?: string[];
  q?: string;
  order?: "default" | "random" | "order_index" | "lowest_accuracy" | "difficulty_asc" | "difficulty_desc";
  include_exam_protected?: boolean;
  unlocked_paper_ids?: string[];
  locked_paper_ids?: string[];
  preview_only?: boolean;
  limit?: number;
  shuffle?: boolean;
}

export interface ProblemSetWrongAnswerItem {
  id: string;
  problem_id: string;
  course_id: string | null;
  problem_set_id: string;
  section_id: string | null;
  question: string;
  question_type: string;
  options: Record<string, string> | null;
  user_answer: string;
  correct_answer: string | null;
  explanation: string | null;
  error_category: string | null;
  diagnosis: string | null;
  error_detail: Record<string, unknown> | null;
  knowledge_points: string[];
  review_count: number;
  mastered: boolean;
  created_at: string | null;
}

export async function listProblemSets(params?: {
  scope?: "discover" | "mine";
  mode?: string;
  visibility?: string;
  featured?: boolean;
  q?: string;
  sort_by?: "updated" | "popular" | "problems";
  limit?: number;
  offset?: number;
}): Promise<ProblemSetListResponse> {
  const qs = new URLSearchParams();
  if (params?.scope) qs.set("scope", params.scope);
  if (params?.mode) qs.set("mode", params.mode);
  if (params?.visibility) qs.set("visibility", params.visibility);
  if (params?.featured) qs.set("featured", "true");
  if (params?.q) qs.set("q", params.q);
  if (params?.sort_by) qs.set("sort_by", params.sort_by);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return request(`/problem-sets${query ? `?${query}` : ""}`);
}

export interface UpstreamDiffSectionItem {
  upstream_section_id: string;
  title: string;
  section_type: string;
}

export interface UpstreamDiffProblemItem {
  upstream_problem_id: string;
  question_type: string;
  question_preview: string;
}

export interface UpstreamDiffErrataItem {
  local_problem_id: string;
  upstream_problem_id: string;
  question_preview: string;
  reason?: string;
}

export interface UpstreamDiffResponse {
  problem_set_id: string;
  status:
    | "not_a_fork"
    | "legacy_fork_no_lineage"
    | "upstream_unavailable"
    | "up_to_date"
    | "updates_available";
  forked_from_id: string | null;
  forked_from_title: string | null;
  last_synced_at: string | null;
  new_sections: UpstreamDiffSectionItem[];
  new_problems: UpstreamDiffProblemItem[];
  errata_safe_updates: UpstreamDiffErrataItem[];
  errata_skipped_local_modified: UpstreamDiffErrataItem[];
  existing_paper_changed_count: number;
  existing_paper_changed_titles: string[];
  summary: {
    new_section_count: number;
    new_problem_count: number;
    errata_safe_count: number;
    errata_skipped_count: number;
  };
}

export interface PullUpstreamPayload {
  pull_new_sections?: boolean;
  pull_new_problems?: boolean;
  apply_safe_errata?: boolean;
}

export interface PullUpstreamResponse {
  problem_set_id: string;
  status: string;
  sections_pulled: number;
  problems_pulled: number;
  errata_applied: number;
  errata_skipped_local_modified: number;
  last_synced_at: string | null;
}

export async function getProblemSetUpstreamDiff(setId: string): Promise<UpstreamDiffResponse> {
  return request(`/problem-sets/${setId}/upstream-diff`);
}

export async function pullProblemSetUpstream(
  setId: string,
  payload: PullUpstreamPayload = {},
): Promise<PullUpstreamResponse> {
  return request(`/problem-sets/${setId}/pull-upstream`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface SectionReorderItemPayload {
  id: string;
  parent_id: string | null;
  order_index: number;
}

export async function reorderProblemSetSections(
  setId: string,
  items: SectionReorderItemPayload[],
): Promise<ProblemSetSection[]> {
  return request(`/problem-sets/${setId}/sections/reorder`, {
    method: "PUT",
    body: JSON.stringify({ items }),
  });
}

export async function createProblemSet(
  payload: ProblemSetCreatePayload,
): Promise<ProblemSetDetail> {
  return request("/problem-sets", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getProblemSetDetail(setId: string): Promise<ProblemSetDetail> {
  return request(`/problem-sets/${setId}`);
}

export async function updateProblemSet(
  setId: string,
  payload: ProblemSetUpdatePayload,
): Promise<ProblemSetDetail> {
  return request(`/problem-sets/${setId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteProblemSet(setId: string): Promise<{ status: string; id: string }> {
  return request(`/problem-sets/${setId}`, {
    method: "DELETE",
  });
}

export async function createProblemSetSection(
  setId: string,
  payload: ProblemSetSectionCreatePayload,
): Promise<ProblemSetSection> {
  return request(`/problem-sets/${setId}/sections`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateProblemSetSection(
  setId: string,
  sectionId: string,
  payload: ProblemSetSectionUpdatePayload,
): Promise<ProblemSetSection> {
  return request(`/problem-sets/${setId}/sections/${sectionId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export interface SectionDeletePreview {
  section_id: string;
  section_type: string;
  total_referenced_count: number;
  exclusive_problem_count: number;
}

export async function getProblemSetSectionDeletePreview(
  setId: string,
  sectionId: string,
): Promise<SectionDeletePreview> {
  return request(`/problem-sets/${setId}/sections/${sectionId}/delete-preview`);
}

export async function setProblemSetPaperShieldPreference(
  setId: string,
  sectionId: string,
  shieldOverride: ShieldOverride | null,
): Promise<PaperShieldState> {
  return request(`/problem-sets/${setId}/sections/${sectionId}/shield-preference`, {
    method: "PUT",
    body: JSON.stringify({ shield_override: shieldOverride }),
  });
}

export async function deleteProblemSetSection(
  setId: string,
  sectionId: string,
  options?: { archiveExclusiveProblems?: boolean },
): Promise<{ status: string; id: string; archived_problem_count?: number }> {
  const qs = options?.archiveExclusiveProblems ? "?archive_exclusive_problems=true" : "";
  return request(`/problem-sets/${setId}/sections/${sectionId}${qs}`, {
    method: "DELETE",
  });
}

export async function listProblemSetProblems(
  setId: string,
  params?: {
    section_id?: string;
    question_type?: string;
    difficulty_layer?: number;
    knowledge_point?: string;
    source_priority?: "all" | SourcePriority;
    source_label?: string;
    exam_eligible_only?: boolean;
    status?: string;
    attempt_status?: string;
    missing_solution_only?: boolean;
    unassigned_section_only?: boolean;
    include_exam_protected?: boolean;
    unlocked_paper_ids?: string[];
    locked_paper_ids?: string[];
    sort_by?: "order_index" | "question_type" | "priority" | "difficulty" | "accuracy" | "created_at";
    q?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  },
  options?: { signal?: AbortSignal },
): Promise<ProblemSetProblemsResponse> {
  const qs = new URLSearchParams();
  if (params?.section_id) qs.set("section_id", params.section_id);
  if (params?.question_type) qs.set("question_type", params.question_type);
  if (params?.difficulty_layer != null) qs.set("difficulty_layer", String(params.difficulty_layer));
  if (params?.knowledge_point) qs.set("knowledge_point", params.knowledge_point);
  if (params?.source_priority && params.source_priority !== "all") {
    qs.set("source_priority", params.source_priority);
  }
  if (params?.source_label) qs.set("source_label", params.source_label);
  if (params?.exam_eligible_only) qs.set("exam_eligible_only", "true");
  if (params?.attempt_status) qs.set("attempt_status", params.attempt_status);
  else if (params?.status) qs.set("status", params.status);
  if (params?.missing_solution_only) qs.set("missing_solution_only", "true");
  if (params?.unassigned_section_only) qs.set("unassigned_section_only", "true");
  if (params?.include_exam_protected) qs.set("include_exam_protected", "true");
  for (const pid of params?.unlocked_paper_ids ?? []) {
    qs.append("unlocked_paper_ids", pid);
  }
  for (const pid of params?.locked_paper_ids ?? []) {
    qs.append("locked_paper_ids", pid);
  }
  if (params?.sort_by) qs.set("sort_by", params.sort_by);
  if (params?.q) qs.set("q", params.q);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  const signal = params?.signal ?? options?.signal;
  return request(
    `/problem-sets/${setId}/problems${query ? `?${query}` : ""}`,
    signal ? { signal } : undefined,
  );
}

export interface SetProblemBatchResult {
  updated: number;
  skipped: number;
  problem_ids: string[];
}

export async function batchUpdateProblemSetProblems(
  setId: string,
  payload: {
    problem_ids: string[];
    section_id?: string | null;
    clear_section?: boolean;
    difficulty_layer?: number;
    source_priority?: SourcePriority;
    source_label?: string | null;
    clear_source_label?: boolean;
    add_knowledge_points?: string[];
  },
): Promise<SetProblemBatchResult> {
  return request(`/problem-sets/${setId}/problems/batch-update`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function batchDeleteProblemSetProblems(
  setId: string,
  problemIds: string[],
): Promise<SetProblemBatchResult> {
  return request(`/problem-sets/${setId}/problems/batch-delete`, {
    method: "POST",
    body: JSON.stringify({ problem_ids: problemIds }),
  });
}

export async function batchCompleteProblemSetSolutions(
  setId: string,
  payload?: { problem_ids?: string[]; only_imported?: boolean; max_problems?: number },
): Promise<BatchCompleteSolutionsResult> {
  const res = await apiFetch(`/problem-sets/${setId}/problems/batch-complete-solutions`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function auditProblemSetSolutions(
  setId: string,
  problemIds: string[],
): Promise<AuditSolutionsResponse> {
  const res = await apiFetch(`/problem-sets/${setId}/problems/audit-solutions`, {
    method: "POST",
    body: JSON.stringify({ problem_ids: problemIds }),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function applyProblemSetSolutionFixes(
  setId: string,
  fixes: SolutionFixItemPayload[],
): Promise<ApplySolutionFixesResponse> {
  return request(`/problem-sets/${setId}/problems/apply-solution-fixes`, {
    method: "POST",
    body: JSON.stringify({ fixes }),
  });
}

export interface ProblemTransferPayload {
  mode: "copy" | "move";
  problem_ids: string[];
  target_problem_set_id?: string | null;
  new_set_title?: string | null;
  target_section_id?: string | null;
  source_course_id?: string | null;
  mount_target_to_course?: boolean;
  confirm_detach_papers?: boolean;
}

export interface ProblemTransferResponse {
  mode: "copy" | "move" | string;
  target_problem_set_id: string;
  target_problem_set_title: string;
  transferred_count: number;
  skipped_duplicate_count: number;
  new_problem_ids: string[];
  detached_paper_count: number;
  mounted_to_course: boolean;
}

export async function transferProblems(
  payload: ProblemTransferPayload,
): Promise<ProblemTransferResponse> {
  return request("/problem-sets/problems/transfer", {
    method: "POST",
    body: JSON.stringify(payload),
    silent: true,
  });
}

export async function createProblemSetProblem(
  setId: string,
  payload: ProblemSetProblemCreatePayload,
): Promise<QuestionBankItem> {
  return request(`/problem-sets/${setId}/problems`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateProblemSetProblem(
  setId: string,
  problemId: string,
  payload: ProblemSetProblemUpdatePayload,
): Promise<QuestionBankItem> {
  return request(`/problem-sets/${setId}/problems/${problemId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteProblemSetProblem(
  setId: string,
  problemId: string,
): Promise<{ status: string; id: string }> {
  return request(`/problem-sets/${setId}/problems/${problemId}`, {
    method: "DELETE",
  });
}

export async function buildProblemSetPracticeSet(
  setId: string,
  payload: ProblemSetPracticePayload = {},
): Promise<BankPracticeSetResponse> {
  return request(`/problem-sets/${setId}/practice-set`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateProblemSetPreference(
  setId: string,
  includeInTodayQueue: boolean,
): Promise<{ problem_set_id: string; include_in_today_queue: boolean }> {
  return request(`/problem-sets/${setId}/preference`, {
    method: "PUT",
    body: JSON.stringify({ include_in_today_queue: includeInTodayQueue }),
  });
}

export async function listProblemSetWrongAnswers(
  setId: string,
  params?: { mastered?: boolean; section_id?: string; limit?: number; offset?: number },
): Promise<ProblemSetWrongAnswerItem[]> {
  const qs = new URLSearchParams();
  if (params?.mastered !== undefined) qs.set("mastered", String(params.mastered));
  if (params?.section_id) qs.set("section_id", params.section_id);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return request(`/problem-sets/${setId}/wrong-answers${query ? `?${query}` : ""}`);
}

export async function markWrongAnswerMastered(
  wrongAnswerId: string,
  mastered = true,
): Promise<{ id: string; problem_id: string; mastered: boolean }> {
  return request(`/wrong-answers/${wrongAnswerId}/master`, {
    method: "POST",
    body: JSON.stringify({ mastered }),
  });
}

export async function getActiveProblemSetExam(setId: string): Promise<ExamRoundActive | null> {
  return request(`/problem-sets/${setId}/exams/active`);
}

export async function listProblemSetExamHistory(
  setId: string,
  limit = 20,
): Promise<ExamHistoryItem[]> {
  return request(`/problem-sets/${setId}/exams/history?limit=${limit}`);
}

export async function startProblemSetPaperExam(
  setId: string,
  sectionId: string,
  payload?: { force_restart?: boolean; time_limit_minutes?: number | null },
): Promise<ExamRoundActive> {
  return request(`/problem-sets/${setId}/sections/${sectionId}/exam/start`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export async function gradeGuestProblemSetPaperExam(
  setId: string,
  sectionId: string,
  payload: GuestExamGradePayload,
): Promise<ExamReport> {
  return request(`/problem-sets/${setId}/sections/${sectionId}/exam/grade-guest`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function submitProblemSetExam(
  roundId: string,
  answers: ExamAnswerInput[],
): Promise<ExamReport> {
  return request(`/problem-sets/exams/${roundId}/submit`, {
    method: "POST",
    body: JSON.stringify({ answers }),
  });
}

export async function getProblemSetExamReport(roundId: string): Promise<ExamReport> {
  return request(`/problem-sets/exams/${roundId}/report`);
}

export async function overrideProblemSetExamScores(
  roundId: string,
  overrides: Array<{ problem_id: string; earned_points: number }>,
): Promise<ExamReport> {
  return request(`/problem-sets/exams/${roundId}/scores`, {
    method: "PATCH",
    body: JSON.stringify({ overrides }),
  });
}

export async function abandonProblemSetExam(
  roundId: string,
): Promise<{ id: string; status: string }> {
  return request(`/problem-sets/exams/${roundId}/abandon`, {
    method: "POST",
  });
}

export interface ProblemSetPaperProblemPreview {
  problem_id: string;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  difficulty_layer: number | null;
  source_priority: SourcePriority | string;
  source_label: string | null;
  knowledge_points: string[];
  points: number;
  problem_set_id: string | null;
  section_id: string | null;
  is_archived: boolean;
}

export interface ProblemSetPaperSectionPreview {
  id: string;
  title: string;
  question_type: string;
  points_per_question: number;
  target_count: number | null;
  problem_ids: string[];
  problems: ProblemSetPaperProblemPreview[];
}

export interface ProblemSetPaperDetail {
  section_id: string;
  problem_set_id: string;
  title: string;
  description: string | null;
  duration_minutes: number | null;
  year: number | null;
  source_label: string | null;
  origin: string | null;
  total_questions: number;
  total_points: number;
  sections: ProblemSetPaperSectionPreview[];
  created_at: string;
  updated_at: string;
}

export interface ProblemSetPaperImportResponse {
  section: ProblemSetSection;
  parsed_count: number;
  created_count: number;
  skipped_duplicates: number;
  total_questions: number;
  total_points: number;
  warnings: string[];
  failed_items: Array<{ index: number; reason: string; snippet: string }>;
}

export interface ProblemSetPaperExportResponse {
  section_id: string;
  problem_set_id: string;
  filename: string;
  include_answers: boolean;
  markdown: string;
}

export async function getProblemSetPaperDetail(
  setId: string,
  sectionId: string,
): Promise<ProblemSetPaperDetail> {
  return request(`/problem-sets/${setId}/sections/${sectionId}/paper`);
}

export async function exportProblemSetPaperMarkdown(
  setId: string,
  sectionId: string,
  includeAnswers = false,
): Promise<ProblemSetPaperExportResponse> {
  return request(
    `/problem-sets/${setId}/sections/${sectionId}/export?include_answers=${includeAnswers ? "true" : "false"}`,
  );
}

export async function importProblemSetPaperText(
  setId: string,
  payload: {
    title: string;
    raw_text: string;
    input_format?: "auto" | "json" | "csv" | "text";
    duration_minutes?: number | null;
    year?: number | null;
    source_priority?: SourcePriority;
    source_label?: string | null;
    section_points_by_type?: Record<string, number> | null;
    use_llm_parser?: boolean;
    auto_complete_solutions?: boolean;
  },
): Promise<ProblemSetPaperImportResponse> {
  const res = await apiFetch(`/problem-sets/${setId}/papers/import`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function importProblemSetPaperFile(
  setId: string,
  payload: {
    file: File;
    title: string;
    duration_minutes?: number | null;
    year?: number | null;
    source_priority?: SourcePriority;
    source_label?: string | null;
    section_points_by_type?: Record<string, number> | null;
    use_llm_parser?: boolean;
    auto_complete_solutions?: boolean;
  },
): Promise<ProblemSetPaperImportResponse> {
  const form = new FormData();
  form.append("file", payload.file);
  form.append("title", payload.title);
  if (payload.duration_minutes != null) {
    form.append("duration_minutes", String(payload.duration_minutes));
  }
  if (payload.year != null) {
    form.append("year", String(payload.year));
  }
  if (payload.source_priority) {
    form.append("source_priority", payload.source_priority);
  }
  if (payload.source_label) {
    form.append("source_label", payload.source_label);
  }
  if (payload.section_points_by_type) {
    form.append("section_points_json", JSON.stringify(payload.section_points_by_type));
  }
  form.append("use_llm_parser", String(payload.use_llm_parser ?? true));
  form.append("auto_complete_solutions", String(payload.auto_complete_solutions ?? true));

  const res = await apiFetch(`/problem-sets/${setId}/papers/import-file`, {
    method: "POST",
    body: form,
    includeJsonContentType: false,
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export interface ProblemSetReconcileChaptersPayload {
  allow_create_sections?: boolean;
  mode?: "unassigned_only" | "all";
  problem_ids?: string[];
  use_llm?: boolean;
}

export interface ProblemSetReconcileChaptersResponse {
  sections_created: number;
  problems_assigned: number;
  problems_unchanged: number;
  problems_still_unassigned: number;
  used_llm: boolean;
  created_sections: Array<{
    id: string;
    title: string;
    parent_id: string | null;
  }>;
}

export async function reconcileProblemSetChapters(
  setId: string,
  payload?: ProblemSetReconcileChaptersPayload,
): Promise<ProblemSetReconcileChaptersResponse> {
  const res = await apiFetch(`/problem-sets/${setId}/reconcile-chapters`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export type SectionBatchAction = "delete" | "reparent" | "merge";

export interface SectionBatchActionPayload {
  action: SectionBatchAction;
  section_ids: string[];
  target_parent_id?: string | null;
  target_section_id?: string | null;
}

export interface SectionBatchActionResponse {
  action: SectionBatchAction;
  affected_sections: number;
  reassigned_problems: number;
  target_section_id: string | null;
}

export async function batchManageProblemSetSections(
  setId: string,
  payload: SectionBatchActionPayload,
): Promise<SectionBatchActionResponse> {
  return request(`/problem-sets/${setId}/sections/batch`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function forkProblemSet(
  setId: string,
  payload?: {
    title?: string;
    mount_course_id?: string | null;
    replace_mount?: boolean;
    focus_problem_id?: string | null;
  },
): Promise<{
  problem_set_id: string;
  title: string;
  organization_mode: string;
  visibility: string;
  source_problem_set_id: string;
  copied_sections: number;
  copied_problems: number;
  migrated_bindings: number;
  replaced_old_mount: boolean;
  focused_new_problem_id?: string | null;
}> {
  return request(`/problem-sets/${setId}/fork`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}
