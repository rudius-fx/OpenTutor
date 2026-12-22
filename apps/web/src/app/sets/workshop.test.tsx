import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";

const mockPush = vi.fn();
const mockReplace = vi.fn();

const stableSearchParams = new URLSearchParams();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush, replace: mockReplace }),
  useParams: () => ({ id: "ps-1" }),
  usePathname: () => "/sets",
  useSearchParams: () => stableSearchParams,
}));

vi.mock("sonner", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

const mockAuthRole = {
  role: "user" as "admin" | "user" | "guest",
  user: { id: "u-1", name: "Learner" },
  userId: "u-1",
  isAdmin: false,
  isGuest: false,
  roleReady: true,
  aiAvailable: true,
  allowSharedAi: true,
  hasPersonalLlm: false,
  hasPersonalMineru: false,
  refreshAuthRole: vi.fn(),
  exitGuestMode: vi.fn(),
};

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => mockAuthRole,
}));

const mockListProblemSets = vi.fn();
const mockGetProblemSetDetail = vi.fn();
const mockListProblemSetProblems = vi.fn();
const mockListProblemSetWrongAnswers = vi.fn();
const mockGetActiveProblemSetExam = vi.fn();
const mockListProblemSetExamHistory = vi.fn();
const mockUpdateProblemSetPreference = vi.fn();
const mockGetTodayQueue = vi.fn();
const mockSubmitAnswer = vi.fn();
const mockApplyProblemSrsAction = vi.fn();

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    getHealthStatus: vi.fn().mockResolvedValue({ status: "ok", deployment_mode: "multi_user", auth_enabled: true }),
    listProblemSets: (...args: unknown[]) => mockListProblemSets(...args),
    getProblemSetDetail: (...args: unknown[]) => mockGetProblemSetDetail(...args),
    listProblemSetProblems: (...args: unknown[]) => mockListProblemSetProblems(...args),
    listProblemSetWrongAnswers: (...args: unknown[]) => mockListProblemSetWrongAnswers(...args),
    getActiveProblemSetExam: (...args: unknown[]) => mockGetActiveProblemSetExam(...args),
    listProblemSetExamHistory: (...args: unknown[]) => mockListProblemSetExamHistory(...args),
    updateProblemSetPreference: (...args: unknown[]) => mockUpdateProblemSetPreference(...args),
    getTodayQueue: (...args: unknown[]) => mockGetTodayQueue(...args),
    submitAnswer: (...args: unknown[]) => mockSubmitAnswer(...args),
    applyProblemSrsAction: (...args: unknown[]) => mockApplyProblemSrsAction(...args),
  };
});

vi.mock("@/lib/api/practice", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api/practice")>("@/lib/api/practice");
  return {
    ...actual,
    submitAnswer: (...args: unknown[]) => mockSubmitAnswer(...args),
    applyProblemSrsAction: (...args: unknown[]) => mockApplyProblemSrsAction(...args),
  };
});

import ProblemSetsWorkshopPage from "./page";
import ProblemSetDetailPage from "./[id]/page";
import { TodayQueueSection } from "@/components/sections/today-queue-section";
import { TodaySessionRunner } from "@/components/sections/today-session-runner";
import { recordGuestPracticeAttempt } from "@/lib/guest-local-store";

describe("v0.44.0 ProblemSet Workshop & TodayQueue integration", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    mockAuthRole.role = "user";
    mockAuthRole.isAdmin = false;
    mockAuthRole.isGuest = false;
    mockAuthRole.roleReady = true;

    mockListProblemSets.mockResolvedValue({
      total: 1,
      items: [
        {
          id: "ps-1",
          owner_id: "u-admin",
          owner_name: "Admin",
          title: "计算机网络公开题集",
          description: "含 408 精选真题",
          organization_mode: "past_papers",
          visibility: "guest_public",
          is_featured: true,
          is_course_default: false,
          tags: ["计网"],
          problem_count: 120,
          chapter_count: 0,
          paper_count: 3,
          mounted_course_count: 0,
          include_in_today_queue: false,
          user_answered_count: 10,
          user_wrong_count: 2,
          can_edit: false,
          can_moderate: false,
          created_at: "2026-12-22T00:00:00Z",
          updated_at: "2026-12-22T00:00:00Z",
        },
      ],
    });

    mockGetProblemSetDetail.mockResolvedValue({
      id: "ps-1",
      owner_id: "u-admin",
      owner_name: "Admin",
      title: "计算机网络公开题集",
      description: "含 408 精选真题",
      organization_mode: "flat",
      visibility: "guest_public",
      is_featured: true,
      is_course_default: false,
      tags: ["计网"],
      problem_count: 2,
      chapter_count: 0,
      paper_count: 0,
      mounted_course_count: 0,
      include_in_today_queue: false,
      user_answered_count: 0,
      user_wrong_count: 0,
      can_edit: false,
      can_moderate: false,
      can_publish_guest: false,
      sections: [],
      by_question_type: { mc: 2 },
      by_difficulty: { "2": 2 },
      knowledge_points: ["TCP"],
      created_at: "2026-12-22T00:00:00Z",
      updated_at: "2026-12-22T00:00:00Z",
    });

    mockListProblemSetProblems.mockResolvedValue({
      total: 2,
      items: [
        {
          id: "p-1",
          course_id: null,
          problem_set_id: "ps-1",
          content_node_id: null,
          chapter_title: null,
          question_type: "mc",
          question: "TCP 是面向连接的吗？",
          options: { A: "是", B: "否" },
          difficulty_layer: 2,
          knowledge_points: ["TCP"],
          source: "imported",
          source_category: "imported",
          source_priority: "exercise",
          source_weight: 1,
          bank_status: "in_bank",
          is_daily_eligible: true,
          has_answer: true,
          has_explanation: true,
          is_unclassified: false,
          review_suspended: false,
          note_coverage: null,
          total_attempts: 0,
          correct_attempts: 0,
          accuracy: null,
          created_at: null,
        },
      ],
    });
    mockListProblemSetWrongAnswers.mockResolvedValue([]);
    mockGetActiveProblemSetExam.mockResolvedValue(null);
    mockListProblemSetExamHistory.mockResolvedValue([]);
    mockUpdateProblemSetPreference.mockResolvedValue({
      problem_set_id: "ps-1",
      include_in_today_queue: true,
    });
    mockGetTodayQueue.mockResolvedValue({
      generated_at: "2026-12-22T12:00:00Z",
      counts: {
        due: 1,
        overdue: 0,
        upcoming: 0,
        cards_due: 0,
        cards_new: 0,
        cards_held_back: 0,
        total_due: 1,
      },
      est_minutes: 2,
      due: [],
      upcoming: [],
      cards: [],
      cards_implemented: true,
      by_course: [
        {
          course_id: "set:ps-1",
          problem_set_id: "ps-1",
          source_type: "problem_set",
          course_name: "计算机网络公开题集",
          due: 1,
          overdue: 0,
          upcoming: 0,
          cards_due: 0,
          est_minutes: 2,
          sprint: false,
          days_to_exam: null,
        },
      ],
      sprint: { enabled: true, active: false, courses: [] },
    });
  });

  it("renders workshop plaza and hides create/mine tabs for guests", async () => {
    mockAuthRole.role = "guest";
    mockAuthRole.isGuest = true;

    render(
      <LocaleProvider>
        <ProblemSetsWorkshopPage />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("计算机网络公开题集")).toBeTruthy();
    });
    expect(screen.queryByText("新建题目集")).toBeNull();
    expect(screen.queryByText("我的题集")).toBeNull();
  });

  it("toggles include_in_today_queue on /sets/[id] and mounts TodayQueueSection with problemSetId", async () => {
    render(
      <LocaleProvider>
        <ProblemSetDetailPage />
      </LocaleProvider>,
    );

    const toggleBtn = await screen.findByTestId("toggle-today-queue-btn");
    fireEvent.click(toggleBtn);

    await waitFor(() => {
      expect(mockUpdateProblemSetPreference).toHaveBeenCalledWith("ps-1", true);
    });
    await waitFor(() => {
      expect(mockGetTodayQueue).toHaveBeenCalledWith(
        expect.objectContaining({ problemSetId: "ps-1" }),
      );
    });
  });

  it("assembles guest wrong answers locally using real GuestProblemStats fields", async () => {
    mockAuthRole.role = "guest";
    mockAuthRole.isGuest = true;
    recordGuestPracticeAttempt("set:ps-1", "p-1", "B", false);

    render(
      <LocaleProvider>
        <ProblemSetDetailPage />
      </LocaleProvider>,
    );

    const wrongTab = await screen.findByText("错题复盘");
    fireEvent.click(wrongTab);

    await waitFor(() => {
      expect(screen.getByText("TCP 是面向连接的吗？")).toBeTruthy();
    });
  });

  it("renders standalone problem set card link to /sets/{id}#today in TodayQueueSection", async () => {
    render(
      <LocaleProvider>
        <TodayQueueSection />
      </LocaleProvider>,
    );

    const card = await screen.findByTestId("today-course-card-set:ps-1");
    expect(card.getAttribute("href")).toBe("/sets/ps-1#today");
  });

  it("passes problem_set context on submit & SRS action in TodaySessionRunner", async () => {
    mockSubmitAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: "A",
      explanation: "TCP 面向连接",
      warnings: [],
    });
    mockApplyProblemSrsAction.mockResolvedValue({
      problem_id: "p-1",
      action: "easy",
      review_suspended: false,
      skipped_same_day: false,
    });

    render(
      <LocaleProvider>
        <TodaySessionRunner
          items={[
            {
              kind: "problem",
              source_type: "problem_set",
              problem_id: "p-1",
              course_id: null,
              problem_set_id: "ps-1",
              course_name: "计算机网络公开题集",
              content_node_id: null,
              question_type: "mc",
              question: "TCP 是面向连接的吗？",
              options: { A: "是", B: "否" },
              knowledge_points: ["TCP"],
              fsrs_state: "review",
              fsrs_stability: 2.0,
              fsrs_difficulty: 5.0,
              fsrs_reps: 1,
              fsrs_lapses: 0,
              due_at: "2026-12-22T00:00:00Z",
              last_reviewed_at: "2026-12-21T00:00:00Z",
              overdue: false,
              overdue_days: 0,
              total_reviews: 1,
              total_correct: 1,
              accuracy: 1,
              est_seconds: 30,
              sprint: false,
              days_to_exam: null,
            },
          ]}
          cards={[]}
          startIndex={0}
          onExit={vi.fn()}
          onCompleted={vi.fn()}
        />
      </LocaleProvider>,
    );

    fireEvent.click(screen.getByText("是"));
    await waitFor(() => {
      expect(mockSubmitAnswer).toHaveBeenCalledWith(
        "p-1",
        "A",
        expect.any(Number),
        undefined,
        { context: "problem_set", problemSetId: "ps-1" },
      );
    });
  });
});
