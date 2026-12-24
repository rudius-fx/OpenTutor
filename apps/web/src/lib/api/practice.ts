import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";

import type { GeneratedBatchSummaryBase, JsonObject, SavedGeneratedAsset } from "./client";
import type { SourcePriority } from "./question-bank";
import type { components } from "./schema";

// ── Wrong Answers ──

interface WrongAnswerDetail {
  category?: string;
  confidence?: number;
  evidence?: string;
  related_concept?: string;
  diagnosis?: string;
  original_correct?: boolean;
  clean_correct?: boolean;
  diagnostic_problem_id?: string;
}

interface RetryWrongAnswerResult {
  is_correct: boolean;
  correct_answer: string | null;
  explanation: string | null;
}

export interface DerivedQuestionResult {
  problem_id: string;
  original_problem_id?: string;
  question: string;
  question_type: string;
  options: Record<string, string> | null;
  correct_answer: string | null;
  explanation: string | null;
  is_diagnostic?: boolean;
  simplifications_made?: string[];
  core_concept_preserved?: string;
}

interface WrongAnswerDiagnosisResult {
  diagnosis?: string;
  original_correct?: boolean;
  clean_correct?: boolean | null;
  interpretation?: string;
  status?: string;
  diagnostic_problem_id?: string;
  message?: string;
}

export interface WrongAnswerStats {
  total: number;
  mastered: number;
  unmastered: number;
  by_category: Record<string, number>;
  by_diagnosis: Record<string, number>;
}

export interface WrongAnswer {
  id: string;
  problem_id: string;
  content_node_id?: string | null;
  question: string | null;
  question_type: string | null;
  options: Record<string, string> | null;
  user_answer: string;
  correct_answer: string | null;
  explanation: string | null;
  error_category: string | null;
  diagnosis: string | null;
  error_detail: WrongAnswerDetail | null;
  knowledge_points: string[] | null;
  review_count: number;
  mastered: boolean;
  created_at?: string | null;
}

export async function listWrongAnswers(
  courseId: string,
  params?: {
    mastered?: boolean;
    error_category?: string;
    contentNodeId?: string;
    includeDescendants?: boolean;
  },
): Promise<WrongAnswer[]> {
  const search = new URLSearchParams();
  if (params?.mastered !== undefined) search.set("mastered", String(params.mastered));
  if (params?.error_category) search.set("error_category", params.error_category);
  if (params?.contentNodeId) search.set("content_node_id", params.contentNodeId);
  if (params?.includeDescendants !== undefined) {
    search.set("include_descendants", String(params.includeDescendants));
  }
  const qs = search.toString();
  return request(`/wrong-answers/${courseId}${qs ? `?${qs}` : ""}`);
}

export async function retryWrongAnswer(id: string, userAnswer: string) {
  return request<RetryWrongAnswerResult>(
    `/wrong-answers/${id}/retry`,
    { method: "POST", body: JSON.stringify({ user_answer: userAnswer }) },
  );
}

export async function deriveQuestion(id: string) {
  return request<DerivedQuestionResult>(
    `/wrong-answers/${id}/derive`,
    { method: "POST" },
  );
}

export async function diagnoseWrongAnswer(id: string): Promise<WrongAnswerDiagnosisResult> {
  return request(`/wrong-answers/${id}/diagnose`, {
    method: "POST",
  });
}

export async function getWrongAnswerStats(
  courseId: string,
  params?: {
    contentNodeId?: string;
    includeDescendants?: boolean;
  },
): Promise<WrongAnswerStats> {
  const search = new URLSearchParams();
  if (params?.contentNodeId) search.set("content_node_id", params.contentNodeId);
  if (params?.includeDescendants !== undefined) {
    search.set("include_descendants", String(params.includeDescendants));
  }
  const qs = search.toString();
  return request(`/wrong-answers/${courseId}/stats${qs ? `?${qs}` : ""}`);
}

// ── Quiz ──

export type NoteCoverage = components["schemas"]["NoteCoverageResponse"];
export type ProblemSourceCategory = "imported" | "ai_generated";
export type CoverageFilterStatus = "covered" | "uncovered" | "out_of_scope" | "missing_note" | "unchecked";
export type UserDecidableCoverageStatus = "covered" | "out_of_scope" | "missing_note";

export interface QuizProblem {
  id: string;
  content_node_id?: string | null;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  order_index: number;
  difficulty_layer?: number | null;
  problem_metadata?: Record<string, unknown> | null;
  source?: string | null;
  source_category?: ProblemSourceCategory;
  source_priority?: "past_exam" | "predicted" | "mock" | "exercise" | "ai_generated";
  bank_status?: "in_bank" | "staging";
  source_weight?: number;
  has_explanation?: boolean;
  review_suspended?: boolean;
  note_coverage?: NoteCoverage | null;
}

export interface QuizProblemDetail extends QuizProblem {
  correct_answer: string | null;
  explanation: string | null;
  knowledge_points?: string[] | null;
  source_label?: string | null;
}

export type ImportProblemItemPayload = components["schemas"]["ImportProblemItem"];
export type ImportProblemsPayload = components["schemas"]["ImportProblemsRequest"];
export type ImportProblemsResult = components["schemas"]["ImportProblemsResponse"];
export type GenerateExplanationResult = components["schemas"]["GenerateExplanationResponse"];
export type UpdateCoverageResult = components["schemas"]["UpdateCoverageResponse"];
export type CheckCoverageResult = components["schemas"]["CheckCoverageResponse"];
export type ChapterAssignmentMode = "auto" | "fixed";
export type ReconcileChaptersResult = components["schemas"]["ReconcileChaptersResponse"];
export type BatchCompleteSolutionsResult = components["schemas"]["BatchCompleteSolutionsResponse"];
export type ProblemSrsAction = "easy" | "suspend" | "resume";
export type ProblemSrsActionResult = components["schemas"]["ProblemSrsActionResponse"];

export interface UpdateProblemPayload {
  question?: string;
  options?: Record<string, string> | null;
  correct_answer?: string | null;
  explanation?: string | null;
  difficulty_layer?: number;
  content_node_id?: string | null;
  source_priority?: "past_exam" | "predicted" | "mock" | "exercise" | "ai_generated";
  source_label?: string | null;
  knowledge_points?: string[];
}

export interface GeneratedQuizBatchSummary {
  batch_id: GeneratedBatchSummaryBase["batch_id"];
  title: GeneratedBatchSummaryBase["title"];
  current_version: GeneratedBatchSummaryBase["current_version"];
  problem_count: number;
  is_active: GeneratedBatchSummaryBase["is_active"];
  updated_at: GeneratedBatchSummaryBase["updated_at"];
}

export interface GeneratedAssetBatchSummary extends GeneratedBatchSummaryBase {
  asset_count: number;
  preview: JsonObject;
}

export interface PrerequisiteGap {
  concept: string;
  concept_id: string;
  mastery: number;
  gap_severity: number;
}

export type QuizRoundKind = "quiz" | "exam";
export type QuizRoundStatus = "in_progress" | "completed" | "abandoned";

export interface QuizRoundItem {
  problem_id: string;
  order_index: number;
  user_answer?: string | null;
  is_correct?: boolean | null;
  answered_at?: string | null;
}

export interface QuizRoundProgress {
  round_id: string;
  status: QuizRoundStatus;
  total_count: number;
  answered_count: number;
  correct_count: number;
  completed_at?: string | null;
}

export interface QuizRoundDetail {
  id: string;
  course_id: string;
  content_node_id?: string | null;
  kind: QuizRoundKind;
  status: QuizRoundStatus;
  created_at?: string | null;
  completed_at?: string | null;
  expires_at?: string | null;
  total_count: number;
  answered_count: number;
  correct_count: number;
  items: QuizRoundItem[];
}

export interface QuizRoundSummary {
  id: string;
  course_id: string;
  content_node_id?: string | null;
  kind: QuizRoundKind;
  status: QuizRoundStatus;
  created_at?: string | null;
  completed_at?: string | null;
  total_count: number;
  answered_count: number;
  correct_count: number;
}

export interface QuizRoundAbandonResult {
  id: string;
  status: QuizRoundStatus;
}

export interface JudgePoint {
  id: string;
  label: string;
  hit: boolean;
  note?: string;
}

export interface AnswerResult {
  is_correct: boolean;
  correct_answer: string | null;
  explanation: string | null;
  explanation_cached?: boolean | null;
  grading_feedback?: string | null;
  result_score?: number | null;
  quality_score?: number | null;
  judge_points?: JudgePoint[] | null;
  judge_mode?: string | null;
  prerequisite_gaps?: PrerequisiteGap[] | null;
  round_progress?: QuizRoundProgress | null;
  warnings?: string[];
}

export interface QuizNodeFailure {
  node_id?: string | null;
  title: string;
  reason: string;
  discarded_count: number;
  errors: string[];
}

export interface ExtractQuizResult {
  status: string;
  problems_created: number;
  validated_count: number;
  repaired_count: number;
  discarded_count: number;
  node_failures: QuizNodeFailure[];
  warnings: string[];
}

export interface SavedGeneratedQuizBatch {
  saved: number;
  problem_ids: string[];
  batch_id: string;
  version: number;
  replaced: boolean;
  discarded_count?: number;
  warnings?: string[];
}

export async function extractQuiz(
  courseId: string,
  contentNodeId?: string,
  mode?: string,
  difficulty?: "easy" | "medium" | "hard",
): Promise<ExtractQuizResult> {
  const res = await apiFetch("/quiz/extract", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId,
      content_node_id: contentNodeId,
      mode,
      difficulty,
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function listProblems(
  courseId: string,
  options?: {
    limit?: number;
    offset?: number;
    contentNodeId?: string;
    includeDescendants?: boolean;
    unassignedOnly?: boolean;
    source?: "all" | ProblemSourceCategory;
    coverageStatus?: "all" | CoverageFilterStatus;
  },
): Promise<QuizProblem[]> {
  const search = new URLSearchParams();
  if (options?.limit != null) search.set("limit", String(options.limit));
  if (options?.offset != null) search.set("offset", String(options.offset));
  if (options?.contentNodeId) search.set("content_node_id", options.contentNodeId);
  if (options?.includeDescendants !== undefined) {
    search.set("include_descendants", String(options.includeDescendants));
  }
  if (options?.unassignedOnly === true) {
    search.set("unassigned_only", "true");
  }
  if (options?.source && options.source !== "all") {
    search.set("source", options.source);
  }
  if (options?.coverageStatus && options.coverageStatus !== "all") {
    search.set("coverage_status", options.coverageStatus);
  }
  const qs = search.toString();
  return request(`/quiz/${courseId}${qs ? `?${qs}` : ""}`);
}

export async function importQuizProblems(
  payload: ImportProblemsPayload,
): Promise<ImportProblemsResult> {
  const res = await apiFetch("/quiz/import", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function importQuizFile(
  courseId: string,
  file: File,
  options?: {
    contentNodeId?: string;
    assignmentMode?: ChapterAssignmentMode;
    skipDuplicates?: boolean;
    dryRun?: boolean;
    checkCoverage?: boolean;
    useLlmParser?: boolean;
    autoCompleteSolutions?: boolean;
  },
): Promise<ImportProblemsResult> {
  const form = new FormData();
  form.append("course_id", courseId);
  form.append("file", file);
  if (options?.contentNodeId) form.append("content_node_id", options.contentNodeId);
  if (options?.assignmentMode) form.append("assignment_mode", options.assignmentMode);
  if (options?.skipDuplicates !== undefined) form.append("skip_duplicates", String(options.skipDuplicates));
  if (options?.dryRun !== undefined) form.append("dry_run", String(options.dryRun));
  if (options?.checkCoverage !== undefined) form.append("check_coverage", String(options.checkCoverage));
  if (options?.useLlmParser !== undefined) form.append("use_llm_parser", String(options.useLlmParser));
  if (options?.autoCompleteSolutions !== undefined) {
    form.append("auto_complete_solutions", String(options.autoCompleteSolutions));
  }

  const res = await apiFetch("/quiz/import-file", {
    method: "POST",
    includeJsonContentType: false,
    body: form,
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export type ImportJobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface ImportJobStatusResponse {
  job_id: string;
  course_id?: string | null;
  status: ImportJobStatus;
  total_chunks: number;
  completed_chunks: number;
  failed_chunks: number;
  parsed_count: number;
  parser_used?: string | null;
  error?: string | null;
  result?: ImportProblemsResult | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export async function startQuizImportJob(
  payload: ImportProblemsPayload,
): Promise<ImportJobStatusResponse> {
  const res = await apiFetch("/quiz/import-jobs", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 30_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function startQuizFileImportJob(
  courseId: string,
  file: File,
  options?: {
    contentNodeId?: string;
    assignmentMode?: ChapterAssignmentMode;
    skipDuplicates?: boolean;
    checkCoverage?: boolean;
    useLlmParser?: boolean;
    autoCompleteSolutions?: boolean;
    sourcePriority?: string;
    sourceLabel?: string;
  },
): Promise<ImportJobStatusResponse> {
  const form = new FormData();
  form.append("course_id", courseId);
  form.append("file", file);
  if (options?.contentNodeId) form.append("content_node_id", options.contentNodeId);
  if (options?.assignmentMode) form.append("assignment_mode", options.assignmentMode);
  if (options?.skipDuplicates !== undefined) form.append("skip_duplicates", String(options.skipDuplicates));
  if (options?.checkCoverage !== undefined) form.append("check_coverage", String(options.checkCoverage));
  if (options?.useLlmParser !== undefined) form.append("use_llm_parser", String(options.useLlmParser));
  if (options?.autoCompleteSolutions !== undefined) {
    form.append("auto_complete_solutions", String(options.autoCompleteSolutions));
  }
  if (options?.sourcePriority) form.append("source_priority", options.sourcePriority);
  if (options?.sourceLabel) form.append("source_label", options.sourceLabel);

  const res = await apiFetch("/quiz/import-jobs/file", {
    method: "POST",
    includeJsonContentType: false,
    body: form,
    timeoutMs: 60_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

/** 轮询异步导入任务状态：直接走 apiFetch（短超时 + 无全局 toast），由调用方做宽容重试。 */
export async function getQuizImportJob(
  jobId: string,
  signal?: AbortSignal,
): Promise<ImportJobStatusResponse> {
  const res = await apiFetch(`/quiz/import-jobs/${jobId}`, {
    method: "GET",
    timeoutMs: 15_000,
    signal,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export interface ImportSourceJobPayload {
  course_id: string;
  source_id: string;
  content_node_id?: string | null;
  assignment_mode?: ChapterAssignmentMode;
  skip_duplicates?: boolean;
  check_coverage?: boolean;
  use_llm_parser?: boolean;
  auto_complete_solutions?: boolean;
  source_priority?: SourcePriority;
  source_label?: string | null;
  page_start?: number | null;
  page_end?: number | null;
  max_pages?: number;
  use_vision_ocr?: boolean;
}

export async function startQuizSourceImportJob(
  payload: ImportSourceJobPayload,
): Promise<ImportJobStatusResponse> {
  const res = await apiFetch("/quiz/import-jobs/from-source", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 30_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function cancelQuizImportJob(jobId: string): Promise<ImportJobStatusResponse> {
  const res = await apiFetch(`/quiz/import-jobs/${jobId}/cancel`, {
    method: "POST",
    timeoutMs: 15_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function generateProblemExplanation(
  problemId: string,
  force = false,
): Promise<GenerateExplanationResult> {
  return request(`/quiz/problems/${problemId}/explanation`, {
    method: "POST",
    body: JSON.stringify({ force }),
  });
}

export async function updateProblemCoverage(
  problemId: string,
  status: UserDecidableCoverageStatus,
  note?: string,
): Promise<UpdateCoverageResult> {
  return request(`/quiz/problems/${problemId}/coverage`, {
    method: "PATCH",
    body: JSON.stringify({ status, note }),
  });
}

export interface ProblemSrsActionOptions {
  context?: "course" | "problem_set";
  courseId?: string;
  problemSetId?: string;
}

export async function applyProblemSrsAction(
  problemId: string,
  action: ProblemSrsAction,
  options?: ProblemSrsActionOptions,
): Promise<ProblemSrsActionResult> {
  const payload: Record<string, unknown> = { action };
  if (options?.context) payload.context = options.context;
  if (options?.courseId) payload.course_id = options.courseId;
  if (options?.problemSetId) payload.problem_set_id = options.problemSetId;
  return request(`/quiz/problems/${problemId}/srs-action`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function checkCourseNoteCoverage(
  courseId: string,
  options?: {
    problemIds?: string[];
    onlyImported?: boolean;
    includeOutOfScope?: boolean;
    useLlm?: boolean;
  },
): Promise<CheckCoverageResult> {
  const res = await apiFetch(`/quiz/${courseId}/check-note-coverage`, {
    method: "POST",
    body: JSON.stringify({
      problem_ids: options?.problemIds,
      only_imported: options?.onlyImported ?? true,
      include_out_of_scope: options?.includeOutOfScope ?? false,
      use_llm: options?.useLlm ?? true,
    }),
    timeoutMs: 90_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function reconcileCourseChapters(
  courseId: string,
  options?: {
    mode?: "unassigned_only" | "reclassify_auto";
    useLlm?: boolean;
    problemIds?: string[];
    overrideManual?: boolean;
  },
): Promise<ReconcileChaptersResult> {
  const payload: Record<string, unknown> = {
    mode: options?.mode ?? "unassigned_only",
    use_llm: options?.useLlm ?? true,
  };
  if (options?.problemIds !== undefined) {
    payload.problem_ids = options.problemIds;
  }
  if (options?.overrideManual !== undefined) {
    payload.override_manual = options.overrideManual;
  }
  const res = await apiFetch(`/quiz/${courseId}/reconcile-chapters`, {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function batchCompleteCourseSolutions(
  courseId: string,
  options?: {
    problemIds?: string[];
    onlyImported?: boolean;
    maxProblems?: number;
  },
): Promise<BatchCompleteSolutionsResult> {
  const res = await apiFetch(`/quiz/${courseId}/batch-complete-solutions`, {
    method: "POST",
    body: JSON.stringify({
      problem_ids: options?.problemIds,
      only_imported: options?.onlyImported ?? false,
      max_problems: options?.maxProblems ?? 100,
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export type AuditSolutionStatus = "ok" | "needs_fix" | "uncertain";

export interface AuditSolutionItem {
  problem_id: string;
  question_type: string;
  question: string;
  options: Record<string, string> | null;
  current_correct_answer: string | null;
  current_explanation: string | null;
  status: AuditSolutionStatus;
  issues: string[];
  suggested_correct_answer: string | null;
  suggested_explanation: string | null;
  answer_changed: boolean;
  explanation_changed: boolean;
}

export interface AuditSolutionsResponse {
  checked_count: number;
  ok_count: number;
  needs_fix_count: number;
  uncertain_count: number;
  skipped_external_count: number;
  llm_calls: number;
  warnings: string[];
  items: AuditSolutionItem[];
}

export interface SolutionFixItemPayload {
  problem_id: string;
  apply_answer: boolean;
  correct_answer?: string | null;
  answer_edited?: boolean;
  apply_explanation: boolean;
  explanation?: string | null;
  explanation_edited?: boolean;
}

export interface ApplySolutionFixesResponse {
  updated_count: number;
  skipped_count: number;
  updated_ids: string[];
  errors: string[];
}

export async function auditCourseSolutions(
  courseId: string,
  problemIds: string[],
): Promise<AuditSolutionsResponse> {
  const res = await apiFetch(`/quiz/${courseId}/audit-solutions`, {
    method: "POST",
    body: JSON.stringify({ problem_ids: problemIds }),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function applyCourseSolutionFixes(
  courseId: string,
  fixes: SolutionFixItemPayload[],
): Promise<ApplySolutionFixesResponse> {
  return request(`/quiz/${courseId}/apply-solution-fixes`, {
    method: "POST",
    body: JSON.stringify({ fixes }),
  });
}

export async function getProblemDetail(problemId: string): Promise<QuizProblemDetail> {
  return request(`/quiz/problems/${problemId}`);
}

export async function updateProblem(
  problemId: string,
  body: UpdateProblemPayload,
): Promise<QuizProblemDetail> {
  return request(`/quiz/problems/${problemId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function archiveProblem(
  problemId: string,
): Promise<{ archived: boolean; problem_id: string }> {
  return request(`/quiz/problems/${problemId}`, {
    method: "DELETE",
  });
}

export async function batchArchiveProblems(
  problemIds: string[],
): Promise<{ archived_count: number; problem_ids: string[] }> {
  return request("/quiz/problems/batch-archive", {
    method: "POST",
    body: JSON.stringify({ problem_ids: problemIds }),
  });
}

export async function listGeneratedQuizBatches(courseId: string): Promise<GeneratedQuizBatchSummary[]> {
  return request(`/quiz/${courseId}/generated-batches`);
}

export async function saveGeneratedQuiz(
  courseId: string,
  rawContent: string,
  title?: string,
  replaceBatchId?: string,
): Promise<SavedGeneratedQuizBatch> {
  const res = await apiFetch("/quiz/save-generated", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId,
      raw_content: rawContent,
      title,
      replace_batch_id: replaceBatchId,
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export interface ExecutionEvidencePayload {
  source?: "cli" | "web_paste";
  runner?: string;
  runtime?: string;
  command?: string;
  passed: number;
  total: number;
  exit_code?: number;
  duration_ms?: number;
  stdout?: string;
  stderr?: string;
}

export interface ProblemCodeResult {
  problem_id: string;
  code: string;
}

export async function getProblemCode(problemId: string): Promise<ProblemCodeResult> {
  return request(`/quiz/problems/${problemId}/code`, {
    method: "POST",
  });
}

export async function submitAnswer(
  problemId: string,
  answer: string,
  answerTimeMs?: number,
  roundId?: string,
  options?: {
    executionEvidence?: ExecutionEvidencePayload;
    context?: "course" | "problem_set";
    courseId?: string;
    problemSetId?: string;
  },
): Promise<AnswerResult> {
  const payload: Record<string, unknown> = {
    problem_id: problemId,
    user_answer: answer,
    answer_time_ms: answerTimeMs,
  };
  if (roundId) {
    payload.round_id = roundId;
  }
  if (options?.executionEvidence) {
    payload.execution_evidence = options.executionEvidence;
  }
  if (options?.context) {
    payload.context = options.context;
  }
  if (options?.courseId) {
    payload.course_id = options.courseId;
  }
  if (options?.problemSetId) {
    payload.problem_set_id = options.problemSetId;
  }
  return request("/quiz/submit", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function startQuizRound(payload: {
  course_id: string;
  kind?: QuizRoundKind;
  content_node_id?: string | null;
  problem_ids?: string[];
  limit?: number;
}): Promise<QuizRoundDetail> {
  return request("/quiz/rounds", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getActiveQuizRound(
  courseId: string,
  kind: QuizRoundKind = "quiz",
): Promise<QuizRoundDetail | null> {
  const qs = new URLSearchParams({ course_id: courseId, kind }).toString();
  return request(`/quiz/rounds/active?${qs}`);
}

export async function listPastQuizRounds(
  courseId: string,
  options?: { kind?: QuizRoundKind; limit?: number },
): Promise<QuizRoundSummary[]> {
  const search = new URLSearchParams({ course_id: courseId });
  if (options?.kind) search.set("kind", options.kind);
  if (options?.limit != null) search.set("limit", String(options.limit));
  return request(`/quiz/rounds/history?${search.toString()}`);
}

export async function abandonQuizRound(roundId: string): Promise<QuizRoundAbandonResult> {
  return request(`/quiz/rounds/${roundId}/abandon`, {
    method: "POST",
  });
}

// ── Flashcards ──

interface FlashcardFsrsState {
  difficulty: number;
  stability: number;
  reps: number;
  lapses: number;
  state: string;
  due: string | null;
  last_review?: string | null;
}

interface FlashcardReviewResult {
  card: Flashcard;
  next_review: string | null;
}

export interface DueFlashcardsResult {
  cards: Flashcard[];
  due_count: number;
  total_batches: number;
}

export interface Flashcard {
  id: string;
  front: string;
  back: string;
  difficulty: string;
  fsrs: FlashcardFsrsState;
  course_id?: string;
  content_node_id?: string | null;
  batch_id?: string;
  card_index?: number;
  is_archived?: boolean;
}

// 以下闪卡管理契约直接由 FastAPI OpenAPI（src/lib/api/schema.d.ts）衍生
export type UpdateFlashcardPayload = components["schemas"]["UpdateFlashcardRequest"];
export type FlashcardRef = components["schemas"]["CardRef"];
export type ArchiveFlashcardResponse = components["schemas"]["FlashcardArchiveResponse"];
export type BatchArchiveFlashcardsResponse = components["schemas"]["BatchArchiveCardsResponse"];

export async function generateFlashcards(
  courseId: string,
  count: number = 5,
  mode?: string,
  contentNodeId?: string,
): Promise<{ cards: Flashcard[]; count: number }> {
  const res = await apiFetch("/flashcards/generate", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId,
      count,
      mode,
      ...(contentNodeId ? { content_node_id: contentNodeId } : {}),
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function saveGeneratedFlashcards(
  courseId: string,
  cards: Flashcard[],
  title?: string,
  replaceBatchId?: string,
  contentNodeId?: string,
  assignmentMode?: ChapterAssignmentMode,
): Promise<SavedGeneratedAsset> {
  const res = await apiFetch("/flashcards/generated/save", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId,
      cards,
      title,
      replace_batch_id: replaceBatchId,
      ...(contentNodeId ? { content_node_id: contentNodeId } : {}),
      ...(assignmentMode ? { assignment_mode: assignmentMode } : {}),
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function listGeneratedFlashcardBatches(courseId: string): Promise<GeneratedAssetBatchSummary[]> {
  return request(`/flashcards/generated/${courseId}`);
}

export async function reviewFlashcard(
  card: Flashcard,
  rating: number,
  metaOrBatchId?: { batchId?: string; cardIndex?: number } | string | null,
  cardIndexArg?: number | null,
): Promise<FlashcardReviewResult> {
  const isMeta = typeof metaOrBatchId === "object" && metaOrBatchId !== null;
  const batch_id = isMeta ? (metaOrBatchId.batchId ?? card.batch_id) : (metaOrBatchId ?? card.batch_id);
  const card_index = isMeta ? (metaOrBatchId.cardIndex ?? card.card_index) : (cardIndexArg ?? card.card_index);
  return request("/flashcards/review", {
    method: "POST",
    body: JSON.stringify({
      card,
      rating,
      batch_id: batch_id ?? null,
      card_index: card_index ?? null,
    }),
  });
}

export interface ImportApkgFlashcardsResult {
  batch_id: string;
  saved: number;
  title: string;
  warnings: string[];
}

export async function importApkgFlashcards(
  courseId: string,
  file: File,
  options?: { contentNodeId?: string; title?: string },
): Promise<ImportApkgFlashcardsResult> {
  const form = new FormData();
  form.append("course_id", courseId);
  form.append("file", file);
  if (options?.contentNodeId) form.append("content_node_id", options.contentNodeId);
  if (options?.title) form.append("title", options.title);

  const res = await apiFetch("/flashcards/import-apkg", {
    method: "POST",
    includeJsonContentType: false,
    body: form,
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function getDueFlashcards(
  courseId: string,
  options?: { contentNodeId?: string; includeDescendants?: boolean; unassignedOnly?: boolean },
): Promise<DueFlashcardsResult> {
  const search = new URLSearchParams();
  if (options?.contentNodeId) search.set("content_node_id", options.contentNodeId);
  if (options?.includeDescendants !== undefined) {
    search.set("include_descendants", String(options.includeDescendants));
  }
  if (options?.unassignedOnly === true) {
    search.set("unassigned_only", "true");
  }
  const qs = search.toString();
  const suffix = qs ? `?${qs}` : "";
  return request(`/flashcards/due/${courseId}${suffix}`);
}

export interface LectorFlashcard extends Flashcard {
  card_index?: number;
  lector_priority?: number;
  lector_reason?: string;
}

export interface LectorOrderResult {
  cards: LectorFlashcard[];
  count: number;
  lector_concepts: number;
}

export async function getLectorOrderedFlashcards(
  courseId: string,
  options?: { contentNodeId?: string; includeDescendants?: boolean; unassignedOnly?: boolean },
): Promise<LectorOrderResult> {
  const search = new URLSearchParams();
  if (options?.contentNodeId) search.set("content_node_id", options.contentNodeId);
  if (options?.includeDescendants !== undefined) {
    search.set("include_descendants", String(options.includeDescendants));
  }
  if (options?.unassignedOnly === true) {
    search.set("unassigned_only", "true");
  }
  const qs = search.toString();
  const suffix = qs ? `?${qs}` : "";
  return request(`/flashcards/lector-order/${courseId}${suffix}`);
}

export async function updateFlashcard(
  batchId: string,
  cardIndex: number,
  body: UpdateFlashcardPayload,
): Promise<Flashcard> {
  return request(`/flashcards/cards/${batchId}/${cardIndex}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function archiveFlashcard(
  batchId: string,
  cardIndex: number,
): Promise<ArchiveFlashcardResponse> {
  return request(`/flashcards/cards/${batchId}/${cardIndex}`, {
    method: "DELETE",
  });
}

export async function batchArchiveFlashcards(
  items: FlashcardRef[],
): Promise<BatchArchiveFlashcardsResponse> {
  return request("/flashcards/cards/batch-archive", {
    method: "POST",
    body: JSON.stringify({ items }),
  });
}

export interface ConceptFlashcardCoverageItem {
  concept_id: string;
  name: string;
  content_node_id?: string | null;
  existing_count: number;
}

export interface ConceptFlashcardCoverageResponse {
  course_id: string;
  cards_per_concept: number;
  course_total_concepts: number;
  total_concepts: number;
  covered_concepts: number;
  missing_concepts: number;
  missing_items: ConceptFlashcardCoverageItem[];
}

export interface SyncFlashcardsByConceptsPayload {
  course_id: string;
  concept_ids?: string[];
  content_node_id?: string;
  include_descendants?: boolean;
  cards_per_concept?: number;
  max_concepts?: number;
  mode?: string;
}

export interface SyncFlashcardsByConceptsResponse {
  status: "generated" | "up_to_date" | "no_concepts" | "partial";
  course_id: string;
  batch_id?: string | null;
  cards: Flashcard[];
  created_count: number;
  cards_per_concept: number;
  generated_concepts: string[];
  skipped_concepts: string[];
  failed_concepts: string[];
  remaining_missing_concepts: number;
}

export async function getConceptFlashcardCoverage(
  courseId: string,
  options?: { contentNodeId?: string; includeDescendants?: boolean },
): Promise<ConceptFlashcardCoverageResponse> {
  const search = new URLSearchParams();
  if (options?.contentNodeId) search.set("content_node_id", options.contentNodeId);
  if (options?.includeDescendants !== undefined) {
    search.set("include_descendants", String(options.includeDescendants));
  }
  const qs = search.toString();
  const suffix = qs ? `?${qs}` : "";
  return request(`/flashcards/concept-coverage/${courseId}${suffix}`);
}

export async function syncFlashcardsByConcepts(
  payload: SyncFlashcardsByConceptsPayload,
): Promise<SyncFlashcardsByConceptsResponse> {
  const res = await apiFetch("/flashcards/sync-by-concepts", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 180_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

// ── Confusion Pairs ──

export interface ConfusionPair {
  concept_a: string;
  concept_b: string;
  weight: number;
  description_a?: string | null;
  description_b?: string | null;
}

export interface ConfusionPairsResult {
  pairs: ConfusionPair[];
  count: number;
}

export async function getConfusionPairs(courseId: string): Promise<ConfusionPairsResult> {
  return request(`/flashcards/confusion-pairs/${courseId}`);
}

// ── Wrong Answer Review ──

interface WrongAnswerReviewResult {
  review: string;
  wrong_answer_count: number;
  wrong_answer_ids: string[];
}

export async function getWrongAnswerReview(courseId: string): Promise<WrongAnswerReviewResult> {
  return request(`/workflows/wrong-answer-review?course_id=${courseId}`);
}
