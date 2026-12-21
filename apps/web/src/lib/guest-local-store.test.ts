import { beforeEach, describe, expect, it } from "vitest";
import type { ExamReport, ExamRoundActive, QuestionBankItem } from "@/lib/api";
import {
  abandonGuestActiveExam,
  clearGuestCourseData,
  filterAndOrderGuestPracticeItems,
  getGuestActiveExam,
  getGuestExamReport,
  getGuestPracticeStatsMap,
  isProblemInGuestActiveExam,
  listGuestExamHistory,
  overlayGuestBankItems,
  overrideGuestExamScores,
  recordGuestPracticeAttempt,
  saveGuestActiveExam,
  saveGuestExamReport,
} from "./guest-local-store";

function makeBankItem(overrides: Partial<QuestionBankItem> = {}): QuestionBankItem {
  return {
    id: overrides.id ?? "p1",
    course_id: overrides.course_id ?? "c1",
    content_node_id: null,
    chapter_title: null,
    question_type: "mc",
    question: "Q",
    options: { A: "1", B: "2" },
    difficulty_layer: overrides.difficulty_layer ?? 2,
    knowledge_points: [],
    source: "imported",
    source_category: "imported",
    source_priority: "exercise",
    source_label: null,
    source_weight: 1,
    bank_status: "in_bank",
    is_daily_eligible: true,
    has_answer: true,
    has_explanation: true,
    is_unclassified: false,
    review_suspended: false,
    note_coverage: null,
    total_attempts: 99,
    correct_attempts: 99,
    accuracy: 1,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function makeActiveExam(overrides: Partial<ExamRoundActive> = {}): ExamRoundActive {
  return {
    id: overrides.id ?? "r1",
    course_id: overrides.course_id ?? "c1",
    kind: "exam",
    status: "in_progress",
    paper_id: "paper-1",
    paper_title: "Midterm",
    total_points: 10,
    sections: [
      {
        id: "sec-1",
        title: "Section A",
        question_type: "mc",
        points_per_question: 5,
        problem_ids: ["p1"],
      },
      {
        id: "sec-2",
        title: "Section A",
        question_type: "free_response",
        points_per_question: 5,
        problem_ids: ["p2"],
      },
    ],
    created_at: new Date().toISOString(),
    expires_at: null,
    time_limit_minutes: null,
    remaining_seconds: null,
    is_overtime: false,
    total_count: 2,
    items: [
      {
        problem_id: "p1",
        order_index: 0,
        question_type: "mc",
        question: "Q1",
        options: { A: "1", B: "2" },
        difficulty_layer: 1,
        source_priority: "exercise",
        knowledge_points: [],
        content_node_id: null,
        chapter_title: null,
        section_id: "sec-1",
        section_title: "Section A",
        max_points: 5,
      },
      {
        problem_id: "p2",
        order_index: 1,
        question_type: "free_response",
        question: "Q2",
        options: null,
        difficulty_layer: 3,
        source_priority: "exercise",
        knowledge_points: [],
        content_node_id: null,
        chapter_title: null,
        section_id: "sec-2",
        section_title: "Section A",
        max_points: 5,
      },
    ],
    ...overrides,
  };
}

function makeReport(overrides: Partial<ExamReport> = {}): ExamReport {
  return {
    id: overrides.id ?? "r1",
    course_id: overrides.course_id ?? "c1",
    kind: "exam",
    status: "completed",
    paper_title: "Midterm",
    total_points: 10,
    earned_points: 5,
    by_section: [
      {
        section_id: "sec-1",
        title: "Section A",
        question_type: "mc",
        total_questions: 1,
        max_points: 5,
        earned_points: 5,
      },
      {
        section_id: "sec-2",
        title: "Section A",
        question_type: "free_response",
        total_questions: 1,
        max_points: 5,
        earned_points: 0,
      },
    ],
    created_at: "2026-01-01T10:00:00Z",
    completed_at: "2026-01-01T10:15:00Z",
    expires_at: null,
    time_limit_minutes: null,
    elapsed_seconds: 900,
    timed_out: false,
    total_count: 2,
    answered_count: 2,
    correct_count: 1,
    accuracy: 50,
    by_question_type: [],
    by_difficulty: [],
    by_source_priority: [],
    by_concept: [],
    items: [
      {
        problem_id: "p1",
        order_index: 0,
        question_type: "mc",
        question: "Q1",
        options: { A: "1", B: "2" },
        difficulty_layer: 1,
        source_priority: "exercise",
        knowledge_points: [],
        section_id: "sec-1",
        section_title: "Section A",
        max_points: 5,
        earned_points: 5,
        is_score_overridden: false,
        needs_manual_grading: false,
        user_answer: "A",
        is_correct: true,
        answered_at: "2026-01-01T10:15:00Z",
        correct_answer: "A",
        explanation: "Exp1",
      },
      {
        problem_id: "p2",
        order_index: 1,
        question_type: "free_response",
        question: "Q2",
        options: null,
        difficulty_layer: 3,
        source_priority: "exercise",
        knowledge_points: [],
        section_id: "sec-2",
        section_title: "Section A",
        max_points: 5,
        earned_points: 0,
        is_score_overridden: false,
        needs_manual_grading: true,
        user_answer: "proof",
        is_correct: false,
        answered_at: "2026-01-01T10:15:00Z",
        correct_answer: "ref",
        explanation: "Exp2",
      },
    ],
    warnings: [],
    ...overrides,
  };
}

describe("guest-local-store", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("records practice attempts, overlays bank items, and filters all 5 attempt statuses + sorts", () => {
    recordGuestPracticeAttempt("c1", "p1", "A", true);
    recordGuestPracticeAttempt("c1", "p1", "B", false); // 1/2 = 0.5
    recordGuestPracticeAttempt("c1", "p2", "A", true); // 1/1 = 1.0
    // p3 untouched

    const stats = getGuestPracticeStatsMap("c1");
    expect(stats.p1.total_attempts).toBe(2);
    expect(stats.p1.correct_attempts).toBe(1);

    const raw = [
      makeBankItem({ id: "p1", difficulty_layer: 3 }),
      makeBankItem({ id: "p2", difficulty_layer: 1 }),
      makeBankItem({ id: "p3", difficulty_layer: 2 }),
    ];

    const overlaid = overlayGuestBankItems("c1", raw);
    expect(overlaid.find((i) => i.id === "p1")?.accuracy).toBe(0.5);
    expect(overlaid.find((i) => i.id === "p2")?.accuracy).toBe(1);
    expect(overlaid.find((i) => i.id === "p3")?.total_attempts).toBe(0);
    expect(overlaid.find((i) => i.id === "p3")?.accuracy).toBeNull();

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "unanswered",
        accuracyThreshold: 0.6,
        order: "default",
        limit: 10,
      }).items.map((i) => i.id),
    ).toEqual(["p3"]);

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "attempted",
        accuracyThreshold: 0.6,
        order: "lowest_accuracy",
        limit: 10,
      }).items.map((i) => i.id),
    ).toEqual(["p1", "p2"]);

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "wrong_ever",
        accuracyThreshold: 0.6,
        order: "default",
        limit: 10,
      }).items.map((i) => i.id),
    ).toEqual(["p1"]);

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "low_accuracy",
        accuracyThreshold: 0.6,
        order: "default",
        limit: 10,
      }).items.map((i) => i.id),
    ).toEqual(["p1"]);

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "all",
        accuracyThreshold: 0.6,
        order: "difficulty_asc",
        limit: 2,
      }).items.map((i) => i.id),
    ).toEqual(["p2", "p3"]);

    expect(
      filterAndOrderGuestPracticeItems("c1", raw, {
        attemptStatus: "all",
        accuracyThreshold: 0.6,
        order: "difficulty_desc",
        limit: 2,
      }).items.map((i) => i.id),
    ).toEqual(["p1", "p3"]);
  });

  it("persists active exam (untimed & timed), checks active problem, and abandons into history", () => {
    const untimed = makeActiveExam({ expires_at: null, time_limit_minutes: null });
    saveGuestActiveExam("c1", untimed);
    const loaded = getGuestActiveExam("c1");
    expect(loaded?.remaining_seconds).toBeNull();
    expect(loaded?.is_overtime).toBe(false);
    expect(isProblemInGuestActiveExam("c1", "p1")).toBe(true);
    expect(isProblemInGuestActiveExam("c1", "p999")).toBe(false);

    const abandoned = abandonGuestActiveExam("c1");
    expect(abandoned?.status).toBe("abandoned");
    expect(getGuestActiveExam("c1")).toBeNull();
    expect(listGuestExamHistory("c1")).toHaveLength(1);
    expect(getGuestExamReport("c1", "r1")?.status).toBe("abandoned");
  });

  it("overrides scores locally by section_id even with duplicate section titles and clears needs_manual_grading", () => {
    saveGuestExamReport("c1", makeReport());
    const updated = overrideGuestExamScores("c1", "r1", [
      { problem_id: "p2", earned_points: 4 },
    ]);
    expect(updated).not.toBeNull();
    expect(updated?.earned_points).toBe(9);
    const p2 = updated?.items.find((i) => i.problem_id === "p2");
    expect(p2?.earned_points).toBe(4);
    expect(p2?.is_score_overridden).toBe(true);
    expect(p2?.needs_manual_grading).toBe(false);
    // 同名大题按 section_id 精确分算，不串分
    expect(updated?.by_section?.find((s) => s.section_id === "sec-1")?.earned_points).toBe(5);
    expect(updated?.by_section?.find((s) => s.section_id === "sec-2")?.earned_points).toBe(4);
    // 历史摘要同步更新总分
    expect(listGuestExamHistory("c1")[0].earned_points).toBe(9);
  });

  it("recovers safely from corrupted JSON and clears course data", () => {
    window.localStorage.setItem("opentutor:guest:v1:practice:c1", "{bad-json");
    window.localStorage.setItem("opentutor:guest:v1:exam-history:c1", "{bad-json");
    expect(getGuestPracticeStatsMap("c1")).toEqual({});
    expect(listGuestExamHistory("c1")).toEqual([]);

    recordGuestPracticeAttempt("c1", "p1", "A", true);
    clearGuestCourseData("c1");
    expect(getGuestPracticeStatsMap("c1")).toEqual({});
  });
});

describe("guest manual attempts (v0.38.3)", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("counts manual self-check attempts as answered but never as wrong or accuracy", () => {
    const courseId = "c-manual";
    // 解答题 p-m：访客只能 manual 自评（仅计入已答）
    recordGuestPracticeAttempt(courseId, "p-m", "my steps", false, { manual: true });
    // 选择题 p-w：自动判分答错
    recordGuestPracticeAttempt(courseId, "p-w", "A", false);
    // 选择题 p-ok：自动判分答对
    recordGuestPracticeAttempt(courseId, "p-ok", "B", true);

    const items = [
      makeBankItem({ id: "p-m", course_id: courseId }),
      makeBankItem({ id: "p-w", course_id: courseId }),
      makeBankItem({ id: "p-ok", course_id: courseId }),
      makeBankItem({ id: "p-new", course_id: courseId }),
    ];
    const opts = { accuracyThreshold: 0.6, order: "default" as const, limit: 50 };

    const attempted = filterAndOrderGuestPracticeItems(courseId, items, {
      ...opts,
      attemptStatus: "attempted",
    });
    expect(attempted.items.map((i) => i.id).sort()).toEqual(["p-m", "p-ok", "p-w"]);

    const wrong = filterAndOrderGuestPracticeItems(courseId, items, {
      ...opts,
      attemptStatus: "wrong_ever",
    });
    expect(wrong.items.map((i) => i.id)).toEqual(["p-w"]);

    const unanswered = filterAndOrderGuestPracticeItems(courseId, items, {
      ...opts,
      attemptStatus: "unanswered",
    });
    expect(unanswered.items.map((i) => i.id)).toEqual(["p-new"]);

    const overlaid = overlayGuestBankItems(courseId, items);
    expect(overlaid.find((i) => i.id === "p-m")?.accuracy).toBeNull();
    expect(overlaid.find((i) => i.id === "p-m")?.total_attempts).toBe(1);
  });
});
