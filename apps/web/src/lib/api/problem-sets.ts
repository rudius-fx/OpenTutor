/**
 * 独立题目集（ProblemSet）工坊 API 层（v0.44.0）。
 *
 * 对应后端 `apps/api/routers/problem_sets.py` 与 `POST /api/wrong-answers/{id}/master`。
 */

import { request } from "./client";
import type {
  ExamAnswerInput,
  ExamHistoryItem,
  ExamReport,
  ExamRoundActive,
  GuestExamGradePayload,
} from "./exams";
import type { BankPracticeSetResponse, QuestionBankItem } from "./question-bank";

export type ProblemSetOrganizationMode = "flat" | "workbook" | "past_papers";
export type ProblemSetSectionType = "chapter" | "paper";
export type ProblemSetVisibility = "private" | "internal_public" | "guest_public";

export interface ProblemSetPaperSectionConfig {
  id?: string;
  title: string;
  question_type: string;
  points_per_question: number;
  problem_ids: string[];
}

export interface ProblemSetPaperConfig {
  duration_minutes?: number | null;
  total_points?: number | null;
  year?: number | null;
  source_label?: string | null;
  origin?: string | null;
  legacy_asset_id?: string | null;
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
  include_in_today_queue: boolean;
  user_answered_count: number;
  user_wrong_count: number;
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
}

export interface ProblemSetProblemsResponse {
  total: number;
  items: (QuestionBankItem & { section_id?: string | null; section_title?: string | null })[];
}

export interface ProblemSetPracticePayload {
  section_id?: string | null;
  question_types?: string[];
  difficulty_layers?: number[];
  knowledge_point?: string | null;
  status?: "all" | "unanswered" | "answered" | "wrong" | "mastered";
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
  limit?: number;
  offset?: number;
}): Promise<ProblemSetListResponse> {
  const qs = new URLSearchParams();
  if (params?.scope) qs.set("scope", params.scope);
  if (params?.mode) qs.set("mode", params.mode);
  if (params?.visibility) qs.set("visibility", params.visibility);
  if (params?.featured) qs.set("featured", "true");
  if (params?.q) qs.set("q", params.q);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return request(`/problem-sets${query ? `?${query}` : ""}`);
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

export async function deleteProblemSetSection(
  setId: string,
  sectionId: string,
): Promise<{ status: string; id: string }> {
  return request(`/problem-sets/${setId}/sections/${sectionId}`, {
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
    status?: string;
    q?: string;
    limit?: number;
    offset?: number;
  },
): Promise<ProblemSetProblemsResponse> {
  const qs = new URLSearchParams();
  if (params?.section_id) qs.set("section_id", params.section_id);
  if (params?.question_type) qs.set("question_type", params.question_type);
  if (params?.difficulty_layer != null) qs.set("difficulty_layer", String(params.difficulty_layer));
  if (params?.knowledge_point) qs.set("knowledge_point", params.knowledge_point);
  if (params?.status) qs.set("status", params.status);
  if (params?.q) qs.set("q", params.q);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  if (params?.offset != null) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return request(`/problem-sets/${setId}/problems${query ? `?${query}` : ""}`);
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

export async function forkProblemSet(
  setId: string,
  payload?: { title?: string; mount_course_id?: string | null; replace_mount?: boolean },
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
}> {
  return request(`/problem-sets/${setId}/fork`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}
