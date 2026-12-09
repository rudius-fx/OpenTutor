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
  course_id: string;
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
  course_name: string;
  due: number;
  overdue: number;
  upcoming: number;
  cards_due: number;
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
}

export interface TodayQueueCardPayload extends Flashcard {
  batch_id: string;
  card_index: number;
  course_id?: string;
}

export interface TodayQueue {
  generated_at: string;
  counts: TodayQueueCounts;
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
  aheadHours?: number;
  newCards?: number;
}

export function getTodayQueue(params: TodayQueueParams = {}): Promise<TodayQueue> {
  const search = new URLSearchParams();
  if (params.limit != null) search.set("limit", String(params.limit));
  if (params.courseId) search.set("course_id", params.courseId);
  if (params.aheadHours != null) search.set("ahead_hours", String(params.aheadHours));
  if (params.newCards != null) search.set("new_cards", String(params.newCards));

  const query = search.toString();
  return request<TodayQueue>(`/today${query ? `?${query}` : ""}`);
}
