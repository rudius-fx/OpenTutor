import { apiFetch } from "./fetch";
import { API_BASE, buildSecureHeaders, parseApiError, request } from "./client";

import type { ContentMutationResult, SavedGeneratedAsset } from "./client";
import type { GeneratedAssetBatchSummary } from "./practice";
import type { SpaceLayout } from "@/lib/block-system/types";

// ── Courses ──

export interface CourseWorkspaceFeatures {
  notes: boolean;
  practice: boolean;
  wrong_answer: boolean;
  study_plan: boolean;
  free_qa: boolean;
}

export interface CourseAutoScrapeSettings {
  enabled: boolean;
  interval_hours: number;
}

export interface CourseMetadata {
  workspace_features?: Partial<CourseWorkspaceFeatures> | null;
  auto_scrape?: CourseAutoScrapeSettings | null;
  layout?: Record<string, unknown> | null;
  spaceLayout?: SpaceLayout | Record<string, unknown> | null;
  learning_mode?: string | null;
  concept_scheduling_enabled?: boolean | null;
  desired_retention?: number | null;
  difficulty_structure?: Record<string, number> | null;
  exam_date?: string | null;
  sprint_window_days?: number | null;
  sprint?: boolean | null;
  last_exam_date?: string | null;
  last_post_exam_reset_at?: string | null;
  flashcards_per_concept?: number | null;
  guest_accessible?: boolean | null;
  [key: string]: unknown;
}

export type CourseVisibility = "private" | "internal_public" | "guest_public";

export interface Course {
  id: string;
  name: string;
  description: string | null;
  metadata?: CourseMetadata | null;
  visibility?: CourseVisibility;
  is_owner?: boolean;
  owner_name?: string | null;
  created_at: string;
  updated_at?: string | null;
  file_count?: number;
  content_node_count?: number;
  active_goal_count?: number;
  pending_task_count?: number;
  pending_approval_count?: number;
  last_agent_activity_at?: string | null;
  last_scene_id?: string | null;
}

export interface CourseOverviewCard extends Course {
  updated_at: string | null;
  file_count: number;
  content_node_count: number;
  active_goal_count: number;
  pending_task_count: number;
  pending_approval_count: number;
  last_agent_activity_at: string | null;
  last_scene_id: string | null;
}

export interface HealthStatus {
  status: string;
  version: string;
  database_backend?: string;
  database: string;
  schema?: "ready" | "missing" | "unknown" | string;
  migration_required?: boolean;
  migration_status?: string;
  alembic_version_present?: boolean;
  migration_current_revisions?: string[];
  migration_expected_revisions?: string[];
  llm_providers: string[];
  llm_primary: string | null;
  llm_required: boolean;
  llm_available: boolean;
  llm_status: "configuration_required" | "mock_fallback" | "degraded" | "ready";
  llm_provider_health: Record<string, boolean>;
  deployment_mode: "single_user" | "multi_user" | string;
  auth_enabled?: boolean;
  code_sandbox_backend: string;
  code_sandbox_runtime: string;
  code_sandbox_runtime_available: boolean;
  features?: Record<string, boolean>;
  local_beta_ready?: boolean;
  local_beta_blockers?: string[];
  local_beta_warnings?: string[];
}

export async function listCourseOverview(): Promise<CourseOverviewCard[]> {
  return request("/courses/overview");
}

export async function getCourse(courseId: string): Promise<Course> {
  return request(`/courses/${courseId}`);
}

export async function getHealthStatus(): Promise<HealthStatus> {
  return request("/health");
}

export async function createCourse(
  name: string,
  description?: string,
  metadata?: CourseMetadata,
): Promise<Course> {
  return request("/courses/", {
    method: "POST",
    body: JSON.stringify({ name, description, metadata }),
  });
}

export interface PostExamResetResponse {
  course_id: string;
  mode: "smooth_spread" | "clear_sprint_only";
  spread_days: number;
  cleared_exam_date: string | null;
  cleared_forced_sprint: boolean;
  rescheduled_problems: number;
  rescheduled_concepts: number;
  reset_at: string;
}

export async function postExamReset(
  courseId: string,
  payload: { mode?: "smooth_spread" | "clear_sprint_only"; spread_days?: number } = {},
): Promise<PostExamResetResponse> {
  return request(`/courses/${courseId}/post-exam-reset`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateCourse(
  courseId: string,
  payload: {
    name?: string;
    description?: string;
    metadata?: CourseMetadata;
  },
): Promise<Course> {
  return request(`/courses/${courseId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

// ── Course Mounted Problem Sets (v0.45.0) ──

export interface MountedProblemSetSectionSummary {
  id: string;
  parent_id: string | null;
  section_type: "chapter" | "paper" | string;
  title: string;
  description: string | null;
  order_index: number;
  problem_count: number;
  paper_config?: Record<string, unknown> | null;
  paper_shield?: import("./question-bank").PaperShieldState | null;
  mapped_content_node_id: string | null;
}

export interface MountedProblemSetItem {
  mount_id: string;
  problem_set_id: string;
  title: string;
  description: string | null;
  organization_mode: "flat" | "workbook" | "past_papers" | string;
  visibility: "private" | "internal_public" | "guest_public" | string;
  is_default: boolean;
  sort_order: number;
  is_owner: boolean;
  can_edit: boolean;
  owner_name: string | null;
  is_unavailable: boolean;
  active_problem_count: number;
  hidden_problem_count: number;
  mapped_problem_count: number;
  section_count: number;
  chapter_section_count: number;
  paper_section_count: number;
  sections: MountedProblemSetSectionSummary[];
  mounted_at: string | null;
}

export interface ForkProblemSetResult {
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
  mount: MountedProblemSetItem | null;
}

export interface InitChaptersFromSetResult {
  problem_set_id: string;
  created_nodes: number;
  reused_nodes: number;
  mapped_problems: number;
}

export interface MapSectionsToChaptersResult {
  problem_set_id: string;
  section_count: number;
  updated_count: number;
}

export async function listCourseProblemSets(courseId: string): Promise<MountedProblemSetItem[]> {
  return request(`/courses/${courseId}/problem-sets`);
}

export async function mountProblemSetToCourse(
  courseId: string,
  problemSetId: string,
): Promise<MountedProblemSetItem> {
  return request(`/courses/${courseId}/problem-sets`, {
    method: "POST",
    body: JSON.stringify({ problem_set_id: problemSetId }),
  });
}

export async function unmountProblemSetFromCourse(
  courseId: string,
  problemSetId: string,
): Promise<{ status: string; course_id: string; problem_set_id: string }> {
  return request(`/courses/${courseId}/problem-sets/${problemSetId}`, {
    method: "DELETE",
  });
}

export async function reorderCourseProblemSets(
  courseId: string,
  problemSetIds: string[],
): Promise<MountedProblemSetItem[]> {
  return request(`/courses/${courseId}/problem-sets/reorder`, {
    method: "PATCH",
    body: JSON.stringify({ problem_set_ids: problemSetIds }),
  });
}

export async function forkCourseProblemSet(
  courseId: string,
  problemSetId: string,
  payload?: { title?: string; replace_mount?: boolean; focus_problem_id?: string | null },
): Promise<ForkProblemSetResult> {
  return request(`/courses/${courseId}/problem-sets/${problemSetId}/fork`, {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export async function initCourseChaptersFromProblemSet(
  courseId: string,
  problemSetId: string,
): Promise<InitChaptersFromSetResult> {
  return request(`/courses/${courseId}/problem-sets/${problemSetId}/init-chapters`, {
    method: "POST",
  });
}

export async function mapProblemSetSectionsToCourseChapters(
  courseId: string,
  problemSetId: string,
  payload: {
    mappings: Array<{ section_id: string; content_node_id: string | null }>;
    overwrite_existing?: boolean;
  },
): Promise<MapSectionsToChaptersResult> {
  return request(`/courses/${courseId}/problem-sets/${problemSetId}/map-sections`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deleteCourse(id: string): Promise<void> {
  await request<void>(`/courses/${id}`, { method: "DELETE" });
}

export async function updateCourseLayout(
  courseId: string,
  layout: SpaceLayout | Record<string, unknown>,
): Promise<{ status: string; layout: Record<string, unknown> }> {
  return request(`/courses/${courseId}/layout`, {
    method: "PATCH",
    body: JSON.stringify(layout),
  });
}

// ── Content ──

export interface ContentNode {
  id: string;
  title: string;
  type: "week" | "topic" | "section" | "file" | string;
  content: string | null;
  level: number;
  order_index: number;
  source_type: string;
  content_category?: "lecture_slides" | "textbook" | "notes" | "syllabus" | "assignment" | "exam_schedule" | "other" | null;
  children: ContentNode[];
  file_type?: string;
  file_id?: string;
}

export async function getContentTree(courseId: string): Promise<ContentNode[]> {
  return request(`/courses/${courseId}/content-tree`);
}

export interface RestructuredNotes {
  original_title: string;
  ai_content: string;
  format_used: string;
}

export async function restructureNotes(
  contentNodeId: string,
  formatOverride?: string,
): Promise<RestructuredNotes> {
  const res = await apiFetch("/notes/restructure", {
    method: "POST",
    body: JSON.stringify({
      content_node_id: contentNodeId,
      format_override: formatOverride,
    }),
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function saveGeneratedNotes(
  courseId: string,
  markdown: string,
  title: string,
  sourceNodeId?: string,
  replaceBatchId?: string,
): Promise<SavedGeneratedAsset> {
  return request("/notes/generated/save", {
    method: "POST",
    body: JSON.stringify({
      course_id: courseId,
      markdown,
      title,
      source_node_id: sourceNodeId,
      replace_batch_id: replaceBatchId,
    }),
  });
}

export async function listGeneratedNoteBatches(courseId: string): Promise<GeneratedAssetBatchSummary[]> {
  return request(`/notes/generated/${courseId}`);
}

export interface AiNoteForNode {
  id: string;
  title: string;
  markdown: string;
  format: string;
  auto_generated: boolean;
  version: number;
}

export async function getAiNoteForNode(
  courseId: string,
  nodeId: string,
): Promise<AiNoteForNode | null> {
  return request(`/notes/generated/${courseId}/by-node/${nodeId}`);
}

export async function uploadFile(
  courseId: string,
  file: File,
  onProgress?: (pct: number) => void,
): Promise<ContentMutationResult> {
  const form = new FormData();
  form.append("file", file);
  form.append("course_id", courseId);

  // Use XHR when caller wants progress updates; fall back to fetch otherwise.
  if (onProgress) {
    return new Promise<ContentMutationResult>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/content/upload`);
      const headers = buildSecureHeaders("POST", undefined, false);
      headers.forEach((value, key) => {
        xhr.setRequestHeader(key, value);
      });
      xhr.withCredentials = true;
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch {
            reject(new Error("Invalid JSON in upload response"));
          }
        } else {
          let detail = `Upload failed (${xhr.status})`;
          try { detail = JSON.parse(xhr.responseText)?.detail ?? detail; } catch { /* non-JSON error body */ }
          reject(new Error(detail));
        }
      };
      xhr.onerror = () => reject(new Error("Network error during upload"));
      xhr.send(form);
    });
  }

  const res = await apiFetch("/content/upload", {
    method: "POST",
    includeJsonContentType: false,
    body: form,
    // Uploads have never had a client-side deadline and a slow link is not a
    // failure; adding one now would turn "still going" into "gave up".
    timeoutMs: null,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function scrapeUrl(courseId: string, url: string): Promise<ContentMutationResult> {
  const form = new FormData();
  form.append("url", url);
  form.append("course_id", courseId);

  const res = await apiFetch("/content/url", {
    method: "POST",
    includeJsonContentType: false,
    body: form,
    // Ingestion of a remote page can outlast the default timeout.
    timeoutMs: null,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

// ── Canvas / Auth Sessions ──

export interface AuthSessionSummary {
  id: string;
  domain: string;
  session_name: string;
  auth_type: string;
  is_valid: boolean;
  last_validated_at: string | null;
}

export async function listAuthSessions(): Promise<AuthSessionSummary[]> {
  return request("/scrape/auth/sessions");
}

export async function canvasBrowserLogin(
  canvasUrl: string,
): Promise<{ status: string; message: string }> {
  // Every retry opens a new Chromium window on the backend, so this gets one
  // attempt and a deadline longer than the backend's own 300s.
  const res = await apiFetch("/canvas/browser-login", {
    method: "POST",
    body: JSON.stringify({ canvas_url: canvasUrl, timeout_seconds: 300 }),
    timeoutMs: 330_000,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({})) as { message?: string; detail?: string };
    throw new Error(body.message ?? body.detail ?? "Login failed");
  }
  return res.json();
}

export async function fetchCanvasCourseInfo(
  canvasUrl: string,
): Promise<{ name: string | null; course_code?: string }> {
  return request("/canvas/course-info", {
    method: "POST",
    body: JSON.stringify({ canvas_url: canvasUrl }),
  });
}
