import { request } from "./client";
import type { SourcePriority } from "./question-bank";

export interface ExamFilterPayload {
  content_node_ids?: string[] | null;
  concept_ids?: string[] | null;
  question_types?: string[] | null;
  difficulty_layers?: number[] | null;
  source_priorities?: SourcePriority[] | null;
  unanswered_only?: boolean;
}

export interface ExamPreviewResponse {
  course_id: string;
  available_count: number;
  by_source_priority: Record<string, number>;
  by_difficulty: Record<string, number>;
  by_question_type: Record<string, number>;
}

export interface ExamStartPayload extends ExamFilterPayload {
  total_count?: number;
  difficulty_quotas?: Record<string, number> | null;
  duration_minutes?: number | null;
  replace_active_exam?: boolean;
}

export interface ExamQuestionItem {
  problem_id: string;
  order_index: number;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  difficulty_layer: number | null;
  source_priority: SourcePriority;
  knowledge_points: string[];
  content_node_id: string | null;
  chapter_title: string | null;
}

export interface ExamRoundActive {
  id: string;
  course_id: string;
  kind: "exam";
  status: "in_progress";
  created_at: string;
  expires_at: string | null;
  time_limit_minutes: number | null;
  remaining_seconds: number | null;
  is_overtime: boolean;
  total_count: number;
  items: ExamQuestionItem[];
}

export interface ExamAnswerInput {
  problem_id: string;
  user_answer: string;
}

export interface ExamReportBreakdownItem {
  key: string;
  total: number;
  correct: number;
  accuracy: number;
}

export interface ExamReportItem {
  problem_id: string;
  order_index: number;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  difficulty_layer: number | null;
  source_priority: SourcePriority;
  knowledge_points: string[];
  user_answer: string | null;
  is_correct: boolean | null;
  answered_at: string | null;
  correct_answer: string | null;
  explanation: string | null;
}

export interface ExamReport {
  id: string;
  course_id: string;
  kind: "exam";
  status: "completed" | "abandoned";
  created_at: string;
  completed_at: string | null;
  expires_at: string | null;
  time_limit_minutes: number | null;
  elapsed_seconds: number | null;
  timed_out: boolean;
  total_count: number;
  answered_count: number;
  correct_count: number;
  accuracy: number;
  by_question_type: ExamReportBreakdownItem[];
  by_difficulty: ExamReportBreakdownItem[];
  by_source_priority: ExamReportBreakdownItem[];
  by_concept: ExamReportBreakdownItem[];
  items: ExamReportItem[];
  warnings: string[];
}

export interface ExamHistoryItem {
  id: string;
  course_id: string;
  status: "completed" | "abandoned";
  created_at: string;
  completed_at: string | null;
  time_limit_minutes: number | null;
  elapsed_seconds: number | null;
  total_count: number;
  answered_count: number;
  correct_count: number;
  accuracy: number;
}

export async function previewExam(
  courseId: string,
  payload: ExamFilterPayload = {},
): Promise<ExamPreviewResponse> {
  return request(`/exams/${courseId}/preview`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function startExam(
  courseId: string,
  payload: ExamStartPayload = {},
): Promise<ExamRoundActive> {
  return request(`/exams/${courseId}/start`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getActiveExam(courseId: string): Promise<ExamRoundActive | null> {
  return request(`/exams/${courseId}/active`);
}

export async function submitExam(
  roundId: string,
  answers: ExamAnswerInput[],
): Promise<ExamReport> {
  return request(`/exams/rounds/${roundId}/submit`, {
    method: "POST",
    body: JSON.stringify({ answers }),
  });
}

export async function listExamHistory(
  courseId: string,
  limit = 20,
): Promise<ExamHistoryItem[]> {
  return request(`/exams/${courseId}/history?limit=${limit}`);
}

export async function getExamReport(roundId: string): Promise<ExamReport> {
  return request(`/exams/rounds/${roundId}`);
}

export async function abandonExam(
  roundId: string,
): Promise<{ id: string; status: string }> {
  return request(`/exams/rounds/${roundId}/abandon`, {
    method: "POST",
  });
}
