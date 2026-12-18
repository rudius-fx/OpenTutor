import { apiFetch } from "./fetch";
import { request } from "./client";

import type { NullableDateTime } from "./client";

// ── Ingestion Jobs ──

export interface IngestionJobSummary {
  id: string;
  filename: string;
  source_type: string;
  category: string | null;
  status: string;
  phase_label: string | null;
  progress_percent: number;
  nodes_created: number;
  embedding_status: "pending" | "running" | "completed" | "failed";
  error_message: string | null;
  dispatched_to: Record<string, number> | null;
  created_at: NullableDateTime;
  updated_at: NullableDateTime;
}

export async function listIngestionJobs(courseId: string): Promise<IngestionJobSummary[]> {
  return request(`/content/jobs/${courseId}`);
}

// ── Scrape Sources ──

export interface ScrapeSource {
  id: string;
  url: string;
  label: string | null;
  course_id: string;
  source_type: string;
  requires_auth: boolean;
  auth_domain: string | null;
  session_name: string | null;
  enabled: boolean;
  interval_hours: number;
  last_scraped_at: string | null;
  last_status: string | null;
  last_content_hash: string | null;
  consecutive_failures: number;
  created_at: string;
}

// ── Course Sync ──

export interface SyncResult {
  status: string;
  new_files: number;
  updated_files: number;
  unchanged_files: number;
  files_discovered: number;
  job_id: string;
  job_status: string;
  nodes_created: number;
  content_changed: boolean;
}

export async function syncCourse(courseId: string): Promise<SyncResult> {
  return request(`/courses/${courseId}/sync`, { method: "POST" });
}

// ── Scrape Sources ──

export async function createScrapeSource(body: {
  course_id: string;
  url: string;
  label?: string;
  source_type?: "generic" | "canvas";
  requires_auth?: boolean;
  auth_domain?: string;
  session_name?: string;
  interval_hours?: number;
}): Promise<ScrapeSource> {
  return request("/scrape/sources", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function listScrapeSources(courseId: string): Promise<ScrapeSource[]> {
  return request(`/scrape/sources?course_id=${courseId}`);
}

export async function updateScrapeSource(
  sourceId: string,
  body: { enabled?: boolean; interval_hours?: number; label?: string },
): Promise<ScrapeSource> {
  return request(`/scrape/sources/${sourceId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function deleteScrapeSource(sourceId: string): Promise<void> {
  return request(`/scrape/sources/${sourceId}`, { method: "DELETE" });
}

export async function scrapeNow(sourceId: string): Promise<{ status: string; content_changed: boolean; last_status: string }> {
  // Full browser-based scrape can take well over 30s for large Canvas courses,
  // and each retry would trigger a redundant full scrape — so one attempt with
  // a 120s deadline.
  const res = await apiFetch(`/scrape/sources/${sourceId}/scrape-now`, {
    method: "POST",
    timeoutMs: 120_000,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({})) as { message?: string; detail?: string };
    throw new Error(body.message ?? body.detail ?? `Scrape failed (${res.status})`);
  }
  return res.json();
}

// ── D7 Pending High-Risk Sync Review ──

export interface SyncReviewSectionItem {
  old_node_id: string;
  title: string;
  reason: string;
  confidence?: number | null;
  problems: number;
  knowledge: number;
  progress: number;
  cards: number;
  old_source_file?: string | null;
  remaining_children: string[];
}

export interface SyncReviewProblemItem {
  id: string;
  question: string;
  question_type: string;
  chapter_title?: string | null;
  action: "relink" | "unassign_reconcile";
}

export interface SyncReviewConceptItem {
  id: string;
  name: string;
  chapter_title?: string | null;
  source_anchor?: string | null;
}

export interface PendingSyncRunSummary {
  id: string;
  course_id: string;
  source_file: string;
  status: string;
  started_at?: string | null;
  old_count: number;
  new_count: number;
  matched_count: number;
  min_confidence?: number | null;
  blocker_count: number;
  affected_problems: number;
  affected_concepts: number;
  affected_cards: number;
  has_pending_payload: boolean;
}

export interface PendingSyncRunDetail extends PendingSyncRunSummary {
  sections: SyncReviewSectionItem[];
  problems: SyncReviewProblemItem[];
  concepts: SyncReviewConceptItem[];
}

export interface PendingSyncRunListResponse {
  course_id: string;
  items: PendingSyncRunSummary[];
  total: number;
}

export interface ApplySyncRunResponse {
  status: "approved";
  run_id: string;
  applied_run_id?: string | null;
  course_id: string;
  source_file: string;
  job_id: string;
  nodes_created: number;
  nodes_inserted: number;
  nodes_updated: number;
  nodes_retired: number;
  archived_problems: number;
}

export interface DismissSyncRunResponse {
  status: "dismissed";
  run_id: string;
  course_id: string;
  source_file: string;
}

export async function listPendingSyncRuns(courseId: string): Promise<PendingSyncRunListResponse> {
  return request(`/content/sync-runs/${courseId}`);
}

export async function getPendingSyncRunDetail(
  courseId: string,
  runId: string,
): Promise<PendingSyncRunDetail> {
  return request(`/content/sync-runs/${courseId}/${runId}`);
}

export async function applyPendingSyncRun(
  courseId: string,
  runId: string,
): Promise<ApplySyncRunResponse> {
  return request(`/content/sync-runs/${courseId}/${runId}/apply`, { method: "POST" });
}

export async function dismissPendingSyncRun(
  courseId: string,
  runId: string,
): Promise<DismissSyncRunResponse> {
  return request(`/content/sync-runs/${courseId}/${runId}/dismiss`, { method: "POST" });
}
