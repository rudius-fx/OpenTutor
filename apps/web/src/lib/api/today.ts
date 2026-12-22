/**
 * Today queue API — the read side of both FSRS tracks: `problem_srs` (a real
 * table) and the card state embedded in `generated_assets.content` JSON.
 *
 * Mirrors `apps/api/routers/today.py`; keep the two in sync.
 */

import { type NullableDateTime, request } from "./client";
import type { Flashcard } from "./practice";

export type TodayQueueKind = "problem" | "card";

interface TodayQueueItemBase {
  course_id: string | null;
  problem_set_id?: string | null;
  source_type?: "course" | "problem_set";
  course_name: string;
  question_type: string;
  /** For a card this is the front of the card. */
  question: string;
  knowledge_points: string[];
  fsrs_state: string;
  fsrs_stability: number;
  fsrs_difficulty: number;
  due_at: NullableDateTime;
  /** Waiting more than the 24h threshold past its scheduled review. */
  overdue: boolean;
  overdue_days: number;
  /** null when there is no evidence yet (never 0). Cards always null. */
  accuracy: number | null;
  est_seconds: number;
  /** Course is inside its exam sprint window right now. */
  sprint: boolean;
  days_to_exam: number | null;
}

export interface TodayQueueProblem extends TodayQueueItemBase {
  kind: "problem";
  problem_id: string;
  content_node_id: string | null;
  options?: Record<string, string> | null;
  fsrs_reps: number;
  fsrs_lapses: number;
  last_reviewed_at: NullableDateTime;
  total_reviews: number;
  total_correct: number;
  source_category?: "imported" | "ai_generated";
  source_weight?: number;
  review_suspended?: boolean;
  collapsed_count?: number;
  concept_label?: string | null;
}

export interface TodayQueueCardItem extends TodayQueueItemBase {
  kind: "card";
  /** Stable identity: `${batch_id}:${card_index}`. */
  card_key: string;
  batch_id: string;
  card_index: number;
  /** Never reviewed, so it has no schedule at all. */
  new: boolean;
}

export type TodayQueueItem = TodayQueueProblem | TodayQueueCardItem;

export interface TodayCourseBreakdown {
  course_id: string;
  problem_set_id?: string | null;
  source_type?: "course" | "problem_set";
  course_name: string;
  due: number;
  overdue: number;
  upcoming: number;
  cards_due: number;
  est_minutes?: number;
  sprint: boolean;
  days_to_exam: number | null;
}

export interface SprintCourse {
  course_id: string;
  /** Carried on the entry itself: a sprinting course may be absent from `by_course`. */
  course_name: string | null;
  exam_date: string | null;
  days_to_exam: number | null;
  window_days: number;
}

export interface SprintState {
  enabled: boolean;
  active: boolean;
  courses: SprintCourse[];
}

export interface TodayQueueCounts {
  /** Problems only. */
  due: number;
  overdue: number;
  upcoming: number;
  cards_due: number;
  cards_new: number;
  /** Never-reviewed cards left out because of the `new_cards` cap. */
  cards_held_back: number;
  /** Problems + cards in the `due` list. */
  total_due: number;
  collapsed_by_concept?: number;
  deferred_by_budget?: number;
  suspended_excluded?: number;
  out_of_scope_excluded?: number;
  raw_due_total?: number;
}

export interface TodayQueueBudget {
  budget_minutes: number | null;
  max_per_concept: number | null;
  course_quota: boolean;
  raw_due_total: number;
  collapsed_by_concept: number;
  deferred_by_budget: number;
  suspended_excluded: number;
  out_of_scope_excluded: number;
}

export interface TodayQueueCardPayload extends Flashcard {
  batch_id: string;
  card_index: number;
  course_id?: string;
}

export interface TodayQueue {
  generated_at: string;
  counts: TodayQueueCounts;
  budget?: TodayQueueBudget;
  est_minutes: number;
  due: TodayQueueItem[];
  upcoming: TodayQueueItem[];
  /** Raw card objects plus batch_id/card_index, ready for POST /flashcards/review. */
  cards: TodayQueueCardPayload[];
  cards_implemented: boolean;
  by_course: TodayCourseBreakdown[];
  /** Exam sprint overlay state. It re-ranks the queue; it never reschedules. */
  sprint: SprintState;
}

export interface TodayQueueParams {
  limit?: number;
  courseId?: string;
  problemSetId?: string;
  aheadHours?: number;
  newCards?: number;
  sprint?: boolean;
  budgetMinutes?: number | null;
  maxPerConcept?: number | null;
  courseQuota?: boolean;
  excludeSuspended?: boolean;
  excludeOutOfScope?: boolean;
}

export function getTodayQueue(params: TodayQueueParams = {}): Promise<TodayQueue> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.courseId) search.set("course_id", params.courseId);
  if (params.problemSetId) search.set("problem_set_id", params.problemSetId);
  if (params.aheadHours != null) search.set("ahead_hours", String(params.aheadHours));
  if (params.newCards != null) search.set("new_cards", String(params.newCards));
  if (params.sprint !== undefined) search.set("sprint", String(params.sprint));
  if (params.budgetMinutes != null) search.set("budget_minutes", String(params.budgetMinutes));
  if (params.maxPerConcept != null) search.set("max_per_concept", String(params.maxPerConcept));
  if (params.courseQuota !== undefined) search.set("course_quota", String(params.courseQuota));
  if (params.excludeSuspended !== undefined) search.set("exclude_suspended", String(params.excludeSuspended));
  if (params.excludeOutOfScope !== undefined) search.set("exclude_out_of_scope", String(params.excludeOutOfScope));

  const query = search.toString();
  return request<TodayQueue>(`/today${query ? `?${query}` : ""}`);
}
