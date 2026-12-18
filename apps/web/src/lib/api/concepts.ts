/**
 * 课程概念列表、增量抽取、改名/合并/删除与概念级 SRS 操作（含手动调期 reschedule）。
 *
 * 对应后端 `apps/api/routers/concepts.py`。
 */

import { apiFetch } from "./fetch";
import { parseApiError, request } from "./client";

export interface ConceptAnchorItem {
  id: string;
  content_node_id: string;
  chapter_title: string | null;
  source_anchor: string | null;
  is_primary: boolean;
}

export interface ConceptMasterySummary {
  mastery_score: number;
  practice_count: number;
  correct_count: number;
  wrong_count: number;
  stability_days: number;
  due_date?: string | null;
  review_suspended?: boolean;
  needs_variant?: boolean;
  next_review_at: string | null;
}

export interface CourseConceptItem {
  id: string;
  name: string;
  canonical_name: string;
  description: string | null;
  content_node_id: string | null;
  anchors: ConceptAnchorItem[];
  problem_count: number;
  flashcard_count?: number;
  mastery: ConceptMasterySummary | null;
  created_at: string | null;
}

export interface CourseConceptMetrics {
  total_concepts: number;
  concepts_without_problem: number;
  concepts_without_flashcard?: number;
  problems_without_concept: number;
  total_active_problems: number;
  unextracted_content_nodes: number;
}

export interface CourseConceptsResponse {
  course_id: string;
  concepts: CourseConceptItem[];
  metrics: CourseConceptMetrics;
}

export interface ConceptExtractResult {
  course_id: string;
  dry_run: boolean;
  nodes_scanned: number;
  nodes_processed: number;
  concepts_created: number;
  concepts_reused: number;
  anchors_created: number;
  edges_created: number;
  warnings?: string[];
}

export type ConceptSrsAction = "easy" | "suspend" | "resume" | "reschedule";

export interface ConceptSrsActionResponse {
  concept_id: string;
  action: ConceptSrsAction;
  review_suspended: boolean;
  skipped_same_day: boolean;
  due_date: string | null;
  next_review_at: string | null;
  stability_days: number;
}

export async function listCourseConcepts(courseId: string): Promise<CourseConceptsResponse> {
  return request(`/courses/${courseId}/concepts`);
}

export async function extractCourseConcepts(
  courseId: string,
  options?: {
    dryRun?: boolean;
    force?: boolean;
    maxNodes?: number;
    maxConceptsPerNode?: number;
    maxConceptsPerRun?: number;
  },
): Promise<ConceptExtractResult> {
  const res = await apiFetch(`/courses/${courseId}/concepts/extract`, {
    method: "POST",
    body: JSON.stringify({
      dry_run: options?.dryRun ?? false,
      force: options?.force ?? false,
      max_nodes: options?.maxNodes ?? 15,
      max_concepts_per_node: options?.maxConceptsPerNode ?? 5,
      max_concepts_per_run: options?.maxConceptsPerRun ?? 40,
    }),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    throw await parseApiError(res);
  }
  return res.json();
}

export async function renameCourseConcept(
  courseId: string,
  conceptId: string,
  payload: { name: string; description?: string | null },
): Promise<Record<string, unknown>> {
  return request(`/courses/${courseId}/concepts/${conceptId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function mergeCourseConcepts(
  courseId: string,
  sourceConceptIds: string[],
  targetConceptId: string,
): Promise<Record<string, unknown>> {
  return request(`/courses/${courseId}/concepts/merge`, {
    method: "POST",
    body: JSON.stringify({
      source_concept_ids: sourceConceptIds,
      target_concept_id: targetConceptId,
    }),
  });
}

export async function deleteCourseConcept(
  courseId: string,
  conceptId: string,
): Promise<Record<string, unknown>> {
  return request(`/courses/${courseId}/concepts/${conceptId}`, {
    method: "DELETE",
  });
}

export async function applyConceptSrsAction(
  courseId: string,
  conceptId: string,
  payload: {
    action: ConceptSrsAction;
    due_date?: string | null;
    offset_days?: number | null;
  },
): Promise<ConceptSrsActionResponse> {
  return request(`/courses/${courseId}/concepts/${conceptId}/srs-action`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
