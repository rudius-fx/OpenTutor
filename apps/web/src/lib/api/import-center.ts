import { apiFetch } from "./fetch";
import { parseApiError } from "./client";
import type { PaperKind, SourcePriority } from "./question-bank";

export type UnifiedImportSourceRole = "auto" | "questions" | "answers" | "mixed" | "outline";
export type UnifiedImportMode = "bank" | "single_paper" | "multi_paper";

export interface UnifiedImportSourceSpec {
  source_id: string;
  role?: UnifiedImportSourceRole;
  page_start?: number | null;
  page_end?: number | null;
  max_pages?: number;
  use_vision_ocr?: boolean;
  paper_group_id?: string | null;
}

export interface UnifiedImportInlineTextSpec {
  title: string;
  content: string;
  role?: UnifiedImportSourceRole;
  paper_group_id?: string | null;
}

export interface UnifiedImportPaperGroupSpec {
  group_id: string;
  title: string;
  paper_kind?: PaperKind;
  exam_shield?: boolean | null;
  duration_minutes?: number;
  year?: number | null;
}

export interface ImportCenterConfig {
  default_llm_concurrency: number;
  max_llm_concurrency: number;
}

export type UnifiedImportTargetMode = "course_default" | "new_set" | "existing_set";

export interface UnifiedImportCreatePayload {
  course_id?: string | null;
  target_problem_set_id?: string | null;
  sources: UnifiedImportSourceSpec[];
  inline_texts?: UnifiedImportInlineTextSpec[];
  import_mode?: UnifiedImportMode;
  paper_groups?: UnifiedImportPaperGroupSpec[];
  extract_outline?: boolean;
  extract_problems?: boolean;
  extract_answers?: boolean;
  extract_flashcards?: boolean;
  reorder_by_file?: boolean;
  use_llm_parser?: boolean;
  skip_duplicates?: boolean;
  auto_complete_solutions?: boolean;
  source_priority?: SourcePriority;
  source_label?: string | null;
  llm_concurrency?: number;
}

export type UnifiedImportSectionChapterStrategy = "from_files" | "ai_reorganize" | "none";

export interface UnifiedImportChapterHintStats {
  total: number;
  with_hint: number;
  without_hint: number;
}

export interface UnifiedImportApplyPayload {
  apply_chapters?: boolean;
  create_new_chapters?: boolean;
  reorder_by_file?: boolean | null;
  apply_problems?: boolean;
  apply_flashcards?: boolean;
  skip_duplicates?: boolean | null;
  auto_complete_solutions?: boolean | null;
  source_priority?: SourcePriority | null;
  source_label?: string | null;
  target_mode?: UnifiedImportTargetMode;
  target_problem_set_id?: string | null;
  target_section_id?: string | null;
  target_content_node_id?: string | null;
  new_set_title?: string | null;
  new_set_description?: string | null;
  new_set_organization_mode?: "flat" | "workbook" | "past_papers";
  new_set_visibility?: "private" | "internal_public" | "guest_public";
  create_sections_from_chapters?: boolean;
  section_chapter_strategy?: UnifiedImportSectionChapterStrategy;
  mount_to_course?: boolean;
  import_mode?: UnifiedImportMode | null;
  paper_groups?: UnifiedImportPaperGroupSpec[] | null;
  single_paper_config?: UnifiedImportPaperGroupSpec | null;
}

export interface ChapterAlignmentItem {
  file_title: string;
  normalized_key: string;
  action: "match" | "create";
  matched_node_id: string | null;
  matched_node_title: string | null;
  confidence: number;
  parent_id: string | null;
  parent_title?: string | null;
  level: number;
  aliases?: string[];
  insert_after_node_id: string | null;
  insert_before_node_id: string | null;
}

export interface ChapterAlignmentPlan {
  reorder_by_file: boolean;
  matched_count: number;
  new_count: number;
  existing_count: number;
  items: ChapterAlignmentItem[];
}

/** 判定新建章节数是否异常膨胀（用于自动保护复选框与审核面板告警条，保持两处一致）。 */
export function isSuspiciousChapterExplosion(
  chapterPlan: ChapterAlignmentPlan | null | undefined,
): boolean {
  if (!chapterPlan || chapterPlan.matched_count !== 0) return false;
  const hasHierarchy = (chapterPlan.items ?? []).some((it) => (it.level ?? 0) > 0);
  if (!hasHierarchy && chapterPlan.new_count > 30) return true;
  if (chapterPlan.existing_count === 0 && hasHierarchy) {
    return chapterPlan.new_count > 100;
  }
  return chapterPlan.new_count > 60;
}

export interface QAMatchReport {
  total_problems: number;
  total_answers: number;
  matched_count: number;
  matched_by_chapter_and_no: number;
  matched_by_unique_no: number;
  matched_by_llm_semantic?: number;
  unmatched_problems: number;
  unmatched_answers: number;
  already_had_answer: number;
}

export interface QAVerificationFlaggedSample {
  question_no?: string | null;
  question?: string | null;
  matched_answer?: string | null;
  reason?: string | null;
}

export interface QAVerificationReport {
  status: "passed" | "warning" | "skipped";
  sampled_count: number;
  passed_count: number;
  pass_rate: number | null;
  flagged_samples: QAVerificationFlaggedSample[];
  message?: string;
}

export interface UnifiedImportSourceSummary {
  source_id: string;
  filename: string;
  role: string;
  parser_engine?: "mineru" | "vlm_markdown" | "text";
  chapters_found: number;
  problems_found: number;
  answers_found: number;
}

export interface UnifiedImportProblemPreview {
  index: number;
  question_no?: string | null;
  chapter_hint?: string | null;
  question_type: string;
  question: string;
  correct_answer?: string | null;
  has_explanation: boolean;
  qa_match_strategy?: string | null;
}

export interface UnifiedImportCreatedPaperItem {
  id: string;
  title: string;
  problem_count: number;
  total_points: number;
  paper_kind?: PaperKind | null;
  exam_shield?: boolean;
}

export interface UnifiedImportApplyResult {
  chapters_created: number;
  chapters_matched: number;
  chapters_reordered: boolean;
  problems_created: number;
  problems_skipped_duplicates: number;
  flashcards_created: number;
  problem_set_id?: string | null;
  problem_set_title?: string | null;
  sections_created?: number;
  mounted_to_course?: boolean;
  created_paper_sections?: UnifiedImportCreatedPaperItem[];
  created_course_papers?: UnifiedImportCreatedPaperItem[];
  section_chapter_strategy?: UnifiedImportSectionChapterStrategy;
  ai_chapter_reconcile?: {
    status: "ok" | "failed";
    sections_created?: number;
    problems_assigned?: number;
    problems_unchanged?: number;
    problems_still_unassigned?: number;
    error?: string;
  } | null;
  warnings?: string[];
}

export interface UnifiedImportPauseInfo {
  stage: string;
  category: string;
  status_code?: number | null;
  message: string;
  detail?: string | null;
  paused_at?: string | null;
  saved_problems_count: number;
  saved_answers_count: number;
}

export interface UnifiedImportDiagnosticSummaryItem {
  code: string;
  count: number;
}

export interface UnifiedImportDiagnosticItem {
  index: number;
  question_no?: string | null;
  chapter_hint?: string | null;
  sub_group?: string | null;
  question_type: string;
  question: string;
  severity: "warning" | "info";
  reason_code: string;
  detail: string;
}

export interface UnifiedImportDiagnosticLog {
  total_issues: number;
  truncated: boolean;
  summary_by_reason: UnifiedImportDiagnosticSummaryItem[];
  items: UnifiedImportDiagnosticItem[];
}

export interface UnifiedImportJobResponse {
  job_id: string;
  course_id: string | null;
  target_problem_set_id?: string | null;
  center_task_id?: string | null;
  status: "running" | "paused" | "ready_for_review" | "applying" | "applied" | "failed" | "cancelled";
  phase: string;
  completed_steps: number;
  total_steps: number;
  error?: string | null;
  options: Record<string, unknown>;
  sources_summary: UnifiedImportSourceSummary[];
  chapter_plan?: ChapterAlignmentPlan | null;
  chapter_hint_stats?: UnifiedImportChapterHintStats | null;
  qa_match_report?: QAMatchReport | null;
  qa_verification?: QAVerificationReport | null;
  pause_info?: UnifiedImportPauseInfo | null;
  diagnostic_log?: UnifiedImportDiagnosticLog | null;
  problem_count: number;
  preview_duplicates_skipped?: number;
  problem_previews: UnifiedImportProblemPreview[];
  flashcard_count: number;
  warnings: string[];
  apply_result?: UnifiedImportApplyResult | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export async function getImportCenterConfig(): Promise<ImportCenterConfig> {
  const res = await apiFetch("/import-center/config", {
    method: "GET",
    timeoutMs: 10_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function startUnifiedImportJob(
  payload: UnifiedImportCreatePayload,
): Promise<UnifiedImportJobResponse> {
  const res = await apiFetch("/import-center/jobs", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 30_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function getUnifiedImportJob(
  jobId: string,
  signal?: AbortSignal,
): Promise<UnifiedImportJobResponse> {
  const res = await apiFetch(`/import-center/jobs/${jobId}`, {
    method: "GET",
    timeoutMs: 15_000,
    signal,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function applyUnifiedImportJob(
  jobId: string,
  payload: UnifiedImportApplyPayload = {},
): Promise<UnifiedImportJobResponse> {
  const timeoutMs = payload.section_chapter_strategy === "ai_reorganize" ? 300_000 : 120_000;
  const res = await apiFetch(`/import-center/jobs/${jobId}/apply`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function resumeUnifiedImportJob(
  jobId: string,
  mode: "retry_llm" | "fallback_rules",
  llmConcurrency?: number,
): Promise<UnifiedImportJobResponse> {
  const payload =
    llmConcurrency !== undefined ? { mode, llm_concurrency: llmConcurrency } : { mode };
  const res = await apiFetch(`/import-center/jobs/${jobId}/resume`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 30_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function cancelUnifiedImportJob(
  jobId: string,
): Promise<UnifiedImportJobResponse> {
  const res = await apiFetch(`/import-center/jobs/${jobId}/cancel`, {
    method: "POST",
    timeoutMs: 15_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}
