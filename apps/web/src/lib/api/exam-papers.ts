import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";
import type { ExamRoundActive } from "./exams";
import type { PaperKind, PaperShieldState, ShieldOverride, SourcePriority } from "./question-bank";

export type ConceptMode = "any" | "pool" | "quotas";
export type ShortageStrategy = "mark_gap" | "ai_fill" | "allow_reuse";
export type PaperOrigin = "template_generated" | "imported" | "manual";

export interface ConceptQuotaSpec {
  concept_id: string;
  count: number;
}

export interface ExamTemplateSectionSpec {
  id?: string | null;
  title: string;
  question_type: string;
  count: number;
  points_per_question: number;
  source_priorities?: SourcePriority[] | null;
  source_labels?: string[] | null;
  difficulty_layers?: number[] | null;
  concept_mode: ConceptMode;
  concept_ids: string[];
  concept_quotas: ConceptQuotaSpec[];
}

export interface ExamTemplate {
  id: string;
  course_id: string;
  title: string;
  description: string | null;
  duration_minutes: number | null;
  total_questions: number;
  total_points: number;
  sections: ExamTemplateSectionSpec[];
  created_at: string;
  updated_at: string;
}

export interface ExamPaperSectionInput {
  id?: string | null;
  title: string;
  question_type: string;
  points_per_question: number;
  target_count?: number | null;
  concept_ids?: string[];
  problem_ids: string[];
}

export interface ExamPaperProblemPreview {
  problem_id: string;
  question_type: string;
  question: string;
  difficulty_layer: number | null;
  source_priority: SourcePriority;
  source_label: string | null;
  knowledge_points: string[];
  points: number;
  is_archived: boolean;
}

export interface ExamPaperSectionView {
  id: string;
  title: string;
  question_type: string;
  points_per_question: number;
  target_count: number;
  gap_count: number;
  concept_ids: string[];
  problem_ids: string[];
  problems: ExamPaperProblemPreview[];
}

export interface ExamPaperSummary {
  id: string;
  course_id: string;
  title: string;
  origin: PaperOrigin;
  template_id: string | null;
  source_label: string | null;
  source_priority: SourcePriority | null;
  duration_minutes: number | null;
  total_questions: number;
  total_points: number;
  gap_total: number;
  section_count: number;
  paper_kind?: PaperKind | string | null;
  exam_shield?: boolean | null;
  paper_shield?: PaperShieldState | null;
  created_at: string;
  updated_at: string;
}

export interface ExamPaperDetail extends ExamPaperSummary {
  sections: ExamPaperSectionView[];
  warnings: string[];
}

export interface ExamPaperGenerateResponse {
  papers: ExamPaperSummary[];
  generated_ai_problems: number;
  warnings: string[];
}

export interface ExamPaperExportResponse {
  paper_id: string;
  filename: string;
  include_answers: boolean;
  markdown: string;
}

export interface WorkbenchAutofillSectionInput {
  id: string;
  title?: string;
  question_type: string;
  points_per_question: number;
  target_count: number;
  existing_problem_ids: string[];
  source_priorities?: SourcePriority[] | null;
  source_labels?: string[] | null;
  difficulty_layers?: number[] | null;
  concept_mode?: ConceptMode | null;
  concept_ids?: string[] | null;
  concept_quotas?: ConceptQuotaSpec[] | null;
}

export interface WorkbenchAutofillRequest {
  template_id?: string | null;
  problem_set_id?: string | null;
  content_node_ids?: string[] | null;
  unanswered_only?: boolean;
  sections: WorkbenchAutofillSectionInput[];
}

export interface WorkbenchAutofillSectionResult {
  section_id: string;
  added_problems: ExamPaperProblemPreview[];
  remaining_gap: number;
}

export interface WorkbenchAutofillResponse {
  sections: WorkbenchAutofillSectionResult[];
  filled_count: number;
  remaining_gap_total: number;
  warnings: string[];
}

export interface PublishPaperToSetPayload {
  target_problem_set_id?: string | null;
  new_set_title?: string | null;
  new_set_description?: string | null;
  new_set_visibility?: "private" | "internal_public" | "guest_public";
  mount_to_course?: boolean;
  paper_title?: string | null;
  year?: number | null;
  duration_minutes?: number | null;
  source_label?: string | null;
}

export interface PublishDraftPaperToSetPayload extends PublishPaperToSetPayload {
  title: string;
  sections: ExamPaperSectionInput[];
}

export interface PublishPaperToSetResponse {
  problem_set_id: string;
  problem_set_title: string;
  section_id: string;
  paper_title: string;
  cloned_count: number;
  reused_count: number;
  total_questions: number;
  total_points: number;
  mounted_to_course: boolean;
}

export async function listExamTemplates(courseId: string): Promise<ExamTemplate[]> {
  return request(`/exams/${courseId}/templates`);
}

export async function createExamTemplate(
  courseId: string,
  payload: {
    title: string;
    description?: string | null;
    duration_minutes?: number | null;
    sections: ExamTemplateSectionSpec[];
  },
): Promise<ExamTemplate> {
  return request(`/exams/${courseId}/templates`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateExamTemplate(
  templateId: string,
  payload: {
    title?: string;
    description?: string | null;
    duration_minutes?: number | null;
    sections?: ExamTemplateSectionSpec[];
  },
): Promise<ExamTemplate> {
  return request(`/exams/templates/${templateId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteExamTemplate(
  templateId: string,
): Promise<{ id: string; archived: boolean }> {
  return request(`/exams/templates/${templateId}`, {
    method: "DELETE",
  });
}

export async function listExamPapers(courseId: string): Promise<ExamPaperSummary[]> {
  return request(`/exams/${courseId}/papers`);
}

export async function getExamPaper(paperId: string): Promise<ExamPaperDetail> {
  return request(`/exams/papers/${paperId}`);
}

export async function createManualExamPaper(
  courseId: string,
  payload: {
    title: string;
    duration_minutes?: number | null;
    source_label?: string | null;
    source_priority?: SourcePriority | null;
    sections: ExamPaperSectionInput[];
  },
): Promise<ExamPaperDetail> {
  return request(`/exams/${courseId}/papers`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateExamPaper(
  paperId: string,
  payload: {
    title?: string;
    duration_minutes?: number | null;
    source_label?: string | null;
    sections?: ExamPaperSectionInput[];
  },
): Promise<ExamPaperDetail> {
  return request(`/exams/papers/${paperId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteExamPaper(
  paperId: string,
): Promise<{ id: string; archived: boolean }> {
  return request(`/exams/papers/${paperId}`, {
    method: "DELETE",
  });
}

export async function generatePapersFromTemplate(
  courseId: string,
  payload: {
    template_id: string;
    count?: number;
    title_prefix?: string | null;
    shortage_strategy?: ShortageStrategy;
    unanswered_only?: boolean;
  },
): Promise<ExamPaperGenerateResponse> {
  const res = await apiFetch(`/exams/${courseId}/papers/generate`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function fillExamPaperGaps(paperId: string): Promise<ExamPaperDetail> {
  const res = await apiFetch(`/exams/papers/${paperId}/fill-gaps`, {
    method: "POST",
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function importExamPaperText(
  courseId: string,
  payload: {
    title: string;
    raw_text: string;
    input_format?: "auto" | "json" | "csv" | "text";
    duration_minutes?: number | null;
    source_priority?: SourcePriority;
    source_label?: string | null;
    section_points_by_type?: Record<string, number> | null;
    use_llm_parser?: boolean;
    auto_complete_solutions?: boolean;
  },
): Promise<ExamPaperDetail> {
  const res = await apiFetch(`/exams/${courseId}/papers/import`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function importExamPaperFile(
  courseId: string,
  payload: {
    file: File;
    title: string;
    duration_minutes?: number | null;
    source_priority?: SourcePriority;
    source_label?: string | null;
    section_points_by_type?: Record<string, number> | null;
    use_llm_parser?: boolean;
    auto_complete_solutions?: boolean;
  },
): Promise<ExamPaperDetail> {
  const form = new FormData();
  form.append("file", payload.file);
  form.append("title", payload.title);
  if (payload.duration_minutes != null) {
    form.append("duration_minutes", String(payload.duration_minutes));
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

  const res = await apiFetch(`/exams/${courseId}/papers/import-file`, {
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

export async function startExamFromPaper(
  paperId: string,
  payload: { replace_active_exam?: boolean; duration_minutes?: number | null } = {},
): Promise<ExamRoundActive> {
  return request(`/exams/papers/${paperId}/start`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function exportExamPaperMarkdown(
  paperId: string,
  includeAnswers = false,
): Promise<ExamPaperExportResponse> {
  return request(
    `/exams/papers/${paperId}/export?include_answers=${includeAnswers ? "true" : "false"}`,
  );
}

export async function autofillExamPaperWorkbench(
  courseId: string,
  payload: WorkbenchAutofillRequest,
): Promise<WorkbenchAutofillResponse> {
  return request(`/exams/${courseId}/papers/workbench-autofill`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function publishSavedExamPaperToSet(
  paperId: string,
  payload: PublishPaperToSetPayload,
): Promise<PublishPaperToSetResponse> {
  return request(`/exams/papers/${paperId}/publish-to-set`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function publishDraftExamPaperToSet(
  courseId: string,
  payload: PublishDraftPaperToSetPayload,
): Promise<PublishPaperToSetResponse> {
  return request(`/exams/${courseId}/papers/publish-to-set`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}


export async function setCoursePaperShieldPreference(
  paperId: string,
  shieldOverride: ShieldOverride | null,
): Promise<PaperShieldState> {
  return request(`/exams/papers/${paperId}/shield-preference`, {
    method: "PUT",
    body: JSON.stringify({ shield_override: shieldOverride }),
  });
}

export async function startCourseMountedPaperExam(
  courseId: string,
  problemSetId: string,
  sectionId: string,
  payload?: { replace_active_exam?: boolean; duration_minutes?: number | null },
): Promise<ExamRoundActive> {
  return request(`/exams/${courseId}/mounted-papers/${problemSetId}/${sectionId}/start`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}
