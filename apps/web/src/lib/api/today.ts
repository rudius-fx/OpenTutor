/**
 * Today queue API — the read side of per-problem FSRS (`problem_srs`).
 *
 * Mirrors `apps/api/routers/today.py`; keep the two in sync.
 */

import { type NullableDateTime, request } from "./client";

export interface TodayQueueItem {
  problem_id: string;
  course_id: string;
  course_name: string;
  content_node_id: string | null;
  question_type: string;
  question: string;
  knowledge_points: string[];
  fsrs_state: string;
  fsrs_stability: number;
  fsrs_difficulty: number;
  fsrs_reps: number;
  fsrs_lapses: number;
  next_review_at: NullableDateTime;
  last_reviewed_at: NullableDateTime;
  /** Waiting more than the 24h threshold past its scheduled review. */
  overdue: boolean;
  overdue_days: number;
  total_reviews: number;
  total_correct: number;
  /** null when there is no evidence yet (never 0). */
  accuracy: number | null;
  est_seconds: number;
}

export interface TodayCourseBreakdown {
  course_id: string;
  course_name: string;
  due: number;
  overdue: number;
  upcoming: number;
}

export interface TodayQueue {
  generated_at: string;
  counts: { due: number; overdue: number; upcoming: number };
  est_minutes: number;
  due: TodayQueueItem[];
  upcoming: TodayQueueItem[];
  cards: unknown[];
  /** False while the flashcard FSRS track (stored in JSON) is not merged in. */
  cards_implemented: boolean;
  by_course: TodayCourseBreakdown[];
}

export interface TodayQueueParams {
  limit?: number;
  courseId?: string;
  aheadHours?: number;
}

export function getTodayQueue(params: TodayQueueParams = {}): Promise<TodayQueue> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.courseId) search.set("course_id", params.courseId);
  if (params.aheadHours != null) search.set("ahead_hours", String(params.aheadHours));

  const query = search.toString();
  return request<TodayQueue>(`/today${query ? `?${query}` : ""}`);
}
