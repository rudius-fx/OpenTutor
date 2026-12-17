import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { getTodayQueue, type TodayQueue, type TodayQueueCardItem, type TodayQueueProblem } from "@/lib/api";
import { TodayQueueSection } from "./today-queue-section";

// The component renders translated text, so the assertions need real messages
// rather than raw keys. `vi.hoisted` keeps the map available inside the
// hoisted `vi.mock` factory.
const { MESSAGES } = vi.hoisted(() => ({
  MESSAGES: {
    "today.title": "Today's review",
    "today.courseTitle": "Course Review Queue",
    "today.refresh": "Refresh",
    "today.start": "Start",
    "today.loading": "Loading today's queue…",
    "today.error": "Couldn't load the queue",
    "today.late": "{time} late",
    "today.onTime": "on time",
    "today.notScheduled": "not scheduled yet",
    "today.unitHours": "h",
    "today.unitDays": "d",
    "today.sprint.banner": "Sprint: {course} exam in {days} days",
    "today.sprint.today": "Sprint: {course} exam is today",
    "today.sprint.forced": "Sprint: {course}",
    "today.summary": "{due} due · about {minutes} min",
    "today.summaryWithCards": "{problems} problems · {cards} cards · about {minutes} min",
    "today.globalSummary": "{courses} course(s) due · {due} item(s) · ~{minutes} min",
    "today.courseCard.due": "{count} due",
    "today.courseCard.overdue": "{count} overdue",
    "today.courseCard.cards": "{count} card(s)",
    "today.courseCard.estMinutes": "~{minutes} min",
    "today.courseCard.enter": "Review",
  } as Record<string, string>,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => MESSAGES[key] ?? key,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    back: vi.fn(),
    forward: vi.fn(),
    refresh: vi.fn(),
    prefetch: vi.fn(),
  }),
}));

vi.mock("@/lib/api", () => ({ getTodayQueue: vi.fn() }));

const mockGetTodayQueue = vi.mocked(getTodayQueue);

function problem(overrides: Partial<TodayQueueProblem> = {}): TodayQueueProblem {
  return {
    kind: "problem",
    problem_id: "p1",
    course_id: "c1",
    course_name: "Geography 101",
    content_node_id: null,
    question_type: "mc",
    question: "Capital of France?",
    knowledge_points: [],
    fsrs_state: "review",
    fsrs_stability: 1,
    fsrs_difficulty: 5,
    due_at: "2026-12-07T12:00:00+00:00",
    last_reviewed_at: "2026-12-06T12:00:00+00:00",
    overdue: false,
    overdue_days: 0,
    accuracy: 1,
    est_seconds: 45,
    sprint: false,
    days_to_exam: null,
    fsrs_reps: 1,
    fsrs_lapses: 0,
    total_reviews: 1,
    total_correct: 1,
    ...overrides,
  };
}

function card(overrides: Partial<TodayQueueCardItem> = {}): TodayQueueCardItem {
  return {
    kind: "card",
    card_key: "batch-1:0",
    batch_id: "batch-1",
    card_index: 0,
    course_id: "c1",
    course_name: "Geography 101",
    question_type: "flashcard",
    question: "What does FSRS stand for?",
    knowledge_points: [],
    fsrs_state: "new",
    fsrs_stability: 0,
    fsrs_difficulty: 0,
    due_at: null,
    overdue: false,
    overdue_days: 0,
    accuracy: null,
    est_seconds: 25,
    sprint: false,
    days_to_exam: null,
    new: true,
    ...overrides,
  };
}

function queue(overrides: Partial<TodayQueue> = {}): TodayQueue {
  return {
    generated_at: "2026-12-08T00:00:00+00:00",
    counts: {
      due: 0,
      overdue: 0,
      upcoming: 0,
      cards_due: 0,
      cards_new: 0,
      cards_held_back: 0,
      total_due: 0,
    },
    est_minutes: 0,
    due: [],
    upcoming: [],
    cards: [],
    cards_implemented: true,
    by_course: [],
    sprint: { enabled: true, active: false, courses: [] },
    ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
});

// ── A5: the scheduling badge has three states, not two ──

describe("TodayQueueSection — scheduling badge (course mode)", () => {
  it("calls a never-reviewed card unscheduled rather than on time", async () => {
    mockGetTodayQueue.mockResolvedValue(queue({ due: [card()] }));

    render(<TodayQueueSection courseId="c1" />);

    expect(await screen.findByText("not scheduled yet")).toBeInTheDocument();
    expect(screen.queryByText("on time")).not.toBeInTheDocument();
  });

  it("says on time for an item that has a schedule and met it", async () => {
    mockGetTodayQueue.mockResolvedValue(queue({ due: [problem()] }));

    render(<TodayQueueSection courseId="c1" />);

    expect(await screen.findByText("on time")).toBeInTheDocument();
  });

  it("reports lateness for an overdue item", async () => {
    mockGetTodayQueue.mockResolvedValue(
      queue({ due: [problem({ overdue: true, overdue_days: 2.5 })] }),
    );

    render(<TodayQueueSection courseId="c1" />);

    expect(await screen.findByText("2.5d late")).toBeInTheDocument();
    expect(screen.queryByText("on time")).not.toBeInTheDocument();
    expect(screen.queryByText("not scheduled yet")).not.toBeInTheDocument();
  });
});

// ── A6: the sprint banner never renders without a course name ──

describe("TodayQueueSection — sprint banner", () => {
  it("uses the course name carried on the sprint entry", async () => {
    // A sprinting course with nothing due today: it is absent from by_course,
    // so the name has to travel on the sprint entry itself.
    mockGetTodayQueue.mockResolvedValue(
      queue({
        by_course: [],
        sprint: {
          enabled: true,
          active: true,
          courses: [
            {
              course_id: "exam-course",
              course_name: "Linear Algebra",
              exam_date: "2026-12-11",
              days_to_exam: 3,
              window_days: 14,
            },
          ],
        },
      }),
    );

    render(<TodayQueueSection />);

    expect(
      await screen.findByText("Sprint: Linear Algebra exam in 3 days"),
    ).toBeInTheDocument();
  });

  it("falls back to the per-course breakdown when the entry carries no name", async () => {
    mockGetTodayQueue.mockResolvedValue(
      queue({
        by_course: [
          {
            course_id: "exam-course",
            course_name: "Linear Algebra",
            due: 1,
            overdue: 0,
            upcoming: 0,
            cards_due: 0,
            sprint: true,
            days_to_exam: 3,
          },
        ],
        due: [problem({ course_id: "exam-course", sprint: true, days_to_exam: 3 })],
        sprint: {
          enabled: true,
          active: true,
          courses: [
            {
              course_id: "exam-course",
              course_name: null,
              exam_date: "2026-12-11",
              days_to_exam: 3,
              window_days: 14,
            },
          ],
        },
      }),
    );

    render(<TodayQueueSection />);

    expect(
      await screen.findByText("Sprint: Linear Algebra exam in 3 days"),
    ).toBeInTheDocument();
  });

  it("renders no banner at all when no name can be resolved", async () => {
    mockGetTodayQueue.mockResolvedValue(
      queue({
        sprint: {
          enabled: true,
          active: true,
          courses: [
            {
              course_id: "unknown-course",
              course_name: null,
              exam_date: "2026-12-11",
              days_to_exam: 3,
              window_days: 14,
            },
          ],
        },
      }),
    );

    render(<TodayQueueSection />);

    await screen.findByText("Today's review");
    expect(screen.queryByText(/^Sprint:/)).not.toBeInTheDocument();
  });
});

// ── A7: only the most recently started request may write state ──

describe("TodayQueueSection — out-of-order responses", () => {
  it("keeps the newest response when an older request resolves afterwards", async () => {
    const first = deferred<TodayQueue>();
    const second = deferred<TodayQueue>();
    mockGetTodayQueue
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    render(<TodayQueueSection courseId="c1" />);
    await waitFor(() => expect(mockGetTodayQueue).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(mockGetTodayQueue).toHaveBeenCalledTimes(2));

    // The newer request answers first…
    await act(async () => {
      second.resolve(queue({ due: [problem({ question: "newer" })] }));
      await second.promise;
    });
    expect(await screen.findByText("newer")).toBeInTheDocument();

    // …and the superseded one answers late. It must not win.
    await act(async () => {
      first.resolve(queue({ due: [problem({ question: "stale" })] }));
      await first.promise;
      await Promise.resolve();
    });

    expect(screen.getByText("newer")).toBeInTheDocument();
    expect(screen.queryByText("stale")).not.toBeInTheDocument();
  });

  it("does not leave the spinner running when the newest request errors", async () => {
    const first = deferred<TodayQueue>();
    const second = deferred<TodayQueue>();
    mockGetTodayQueue
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    render(<TodayQueueSection courseId="c1" />);
    await waitFor(() => expect(mockGetTodayQueue).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(mockGetTodayQueue).toHaveBeenCalledTimes(2));

    await act(async () => {
      second.reject(new Error("boom"));
      await second.promise.catch(() => undefined);
    });

    expect(await screen.findByText(/boom/)).toBeInTheDocument();
  });
});

// ── v0.14.0: homepage course-summary mode vs single-course detail mode (no hard budget) ──

describe("TodayQueueSection — v0.14.0 IA layered modes", () => {
  it("renders course summary cards linking to /course/{id}#today on homepage without budget clipping", async () => {
    mockGetTodayQueue.mockResolvedValue(
      queue({
        counts: {
          due: 5,
          overdue: 1,
          upcoming: 0,
          cards_due: 2,
          cards_new: 0,
          cards_held_back: 0,
          total_due: 7,
        },
        est_minutes: 8,
        by_course: [
          {
            course_id: "c1",
            course_name: "C Language",
            due: 5,
            overdue: 1,
            upcoming: 0,
            cards_due: 2,
            est_minutes: 8,
            sprint: false,
            days_to_exam: null,
          },
        ],
        due: [problem({ question: "Should not render raw question on homepage" })],
      }),
    );

    render(<TodayQueueSection />);

    await waitFor(() => {
      expect(mockGetTodayQueue).toHaveBeenCalledWith({
        limit: 200,
        maxPerConcept: 1,
        courseQuota: false,
      });
    });

    const cardLink = await screen.findByTestId("today-course-card-c1");
    expect(cardLink).toHaveAttribute("href", "/course/c1#today");
    expect(screen.getByText("C Language")).toBeInTheDocument();
    expect(screen.queryByText("Should not render raw question on homepage")).not.toBeInTheDocument();
    expect(screen.queryByTestId("today-strategy-bar")).not.toBeInTheDocument();
  });

  it("renders detailed items and collapse summary in course mode without hard budget bar", async () => {
    mockGetTodayQueue.mockResolvedValue(
      queue({
        counts: {
          due: 1,
          overdue: 0,
          upcoming: 0,
          cards_due: 0,
          cards_new: 0,
          cards_held_back: 0,
          total_due: 1,
          collapsed_by_concept: 4,
          suspended_excluded: 1,
          out_of_scope_excluded: 0,
          raw_due_total: 5,
        },
        due: [
          problem({
            source_category: "imported",
            collapsed_count: 4,
          }),
        ],
      }),
    );

    render(<TodayQueueSection courseId="c1" />);

    await waitFor(() => {
      expect(mockGetTodayQueue).toHaveBeenCalledWith({
        limit: 200,
        courseId: "c1",
        maxPerConcept: 1,
        courseQuota: false,
      });
    });

    expect(await screen.findByTestId("today-row-imported")).toBeInTheDocument();
    expect(screen.getByTestId("today-row-collapsed")).toBeInTheDocument();
    expect(screen.getByTestId("today-budget-summary")).toBeInTheDocument();
    expect(screen.queryByTestId("today-strategy-bar")).not.toBeInTheDocument();
  });
});
