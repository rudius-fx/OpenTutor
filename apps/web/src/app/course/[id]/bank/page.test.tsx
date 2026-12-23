import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import {
  batchArchiveProblems,
  batchUpdateQuestionBankProblems,
  getQuestionBankSummary,
  listCourseConcepts,
  listQuestionBank,
  listSourceLabels,
  reconcileCourseChapters,
  type QuestionBankItem,
} from "@/lib/api";
import QuestionBankPage from "./page";

let mockShellState = {
  courseId: "course-1",
  isGuest: false,
  canEditCourse: true,
  aiActionsEnabled: true,
};

let lastUnifiedImportProps: { defaultContentNodeId?: string; open: boolean } | null = null;

const stableRouter = { replace: vi.fn(), push: vi.fn() };
const stableSearchParams = new URLSearchParams();
const stableT = (key: string) => key;
const stableTF = (key: string) => key;

vi.mock("next/navigation", () => ({
  useRouter: () => stableRouter,
  usePathname: () => "/course/course-1/bank",
  useSearchParams: () => stableSearchParams,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/components/shell/course-subpage-shell", () => ({
  CourseSubpageShell: ({
    children,
  }: {
    children: (ctx: {
      courseId: string;
      isGuest: boolean;
      canEditCourse: boolean;
      aiActionsEnabled: boolean;
    }) => ReactNode;
  }) => <>{children(mockShellState)}</>,
}));

vi.mock("@/store/course", () => {
  const fetchContentTree = vi.fn().mockResolvedValue(undefined);
  const tree = [
    { id: "ch-1", title: "Chapter 1", children: [] },
    { id: "ch-2", title: "Chapter 2", children: [] },
  ];
  const state = {
    contentTrees: { "course-1": tree },
    fetchContentTree,
  };
  return {
    EMPTY_CONTENT_TREE: [],
    useCourseStore: (selector: (s: typeof state) => unknown) => selector(state),
  };
});

vi.mock("@/lib/api", () => ({
  getQuestionBankSummary: vi.fn(),
  listQuestionBank: vi.fn(),
  listCourseConcepts: vi.fn(),
  listSourceLabels: vi.fn(),
  listCourseProblemSets: vi.fn().mockResolvedValue([]),
  createSourceLabel: vi.fn(),
  batchUpdateQuestionBankProblems: vi.fn(),
  batchArchiveProblems: vi.fn(),
  batchCompleteCourseSolutions: vi.fn(),
  buildQuestionBankPracticeSet: vi.fn(),
  setCourseProblemsVisibility: vi.fn(),
  setCoursePaperShieldPreference: vi.fn(),
  setProblemSetPaperShieldPreference: vi.fn(),
  alignQuestionBankConcepts: vi.fn(),
  reconcileCourseChapters: vi.fn(),
  listProblemSets: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  transferProblems: vi.fn(),
}));

vi.mock("./_components/bank-practice-runner", () => ({
  BankPracticeRunner: () => null,
}));

vi.mock("./_components/concept-pull-dialog", () => ({
  ConceptPullDialog: () => null,
}));

vi.mock("./_components/mounted-sets-drawer", () => ({
  MountedSetsDrawer: () => null,
}));

vi.mock("./_components/section-mapping-modal", () => ({
  SectionMappingModal: () => null,
}));

vi.mock("@/components/import-center/unified-import-dialog", () => ({
  UnifiedImportDialog: (props: { open: boolean; defaultContentNodeId?: string }) => {
    lastUnifiedImportProps = props;
    return null;
  },
}));

const mockListQuestionBank = vi.mocked(listQuestionBank);
const mockGetSummary = vi.mocked(getQuestionBankSummary);
const mockListConcepts = vi.mocked(listCourseConcepts);
const mockListSourceLabels = vi.mocked(listSourceLabels);
const mockBatchUpdate = vi.mocked(batchUpdateQuestionBankProblems);
const mockReconcileChapters = vi.mocked(reconcileCourseChapters);
const mockBatchArchive = vi.mocked(batchArchiveProblems);

function makeItem(id: string, overrides: Partial<QuestionBankItem> = {}): QuestionBankItem {
  return {
    id,
    course_id: "course-1",
    content_node_id: null,
    chapter_title: null,
    question_type: "mc",
    question: `Question ${id}`,
    options: { A: "1", B: "2" },
    difficulty_layer: 1,
    knowledge_points: [],
    source: "imported",
    source_category: "imported",
    source_priority: "exercise",
    source_label: "2024期末真题",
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
    ...overrides,
  };
}

describe("CourseQuestionBankPage unified ProblemBankCore shell", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastUnifiedImportProps = null;
    mockShellState = {
      courseId: "course-1",
      isGuest: false,
      canEditCourse: true,
      aiActionsEnabled: true,
    };
    mockGetSummary.mockResolvedValue({
      course_id: "course-1",
      total_in_bank: 2,
      staging_ai_count: 0,
      unclassified_count: 0,
      missing_solution_count: 0,
      by_priority: {},
      by_type: {},
      by_difficulty: {},
      difficulty_structure: { "1": 5, "2": 3, "3": 2 },
    });
    mockListConcepts.mockResolvedValue({
      course_id: "course-1",
      concepts: [],
      metrics: {
        total_concepts: 0,
        mastered_concepts: 0,
        average_mastery: 0,
        weak_concepts: 0,
        review_due_concepts: 0,
      },
    } as never);
    mockListSourceLabels.mockResolvedValue({
      course_id: "course-1",
      labels: [{ label: "2024期末真题", count: 2 }],
    });
    mockListQuestionBank.mockResolvedValue({
      course_id: "course-1",
      total: 2,
      limit: 50,
      offset: 0,
      items: [makeItem("p1"), makeItem("p2", { source_label: null })],
      exam_protected_hidden_count: 0,
      shielded_papers: [],
    });
    mockBatchUpdate.mockResolvedValue({ updated_count: 2 } as never);
    mockReconcileChapters.mockResolvedValue({
      problems_assigned: 2,
      problems_still_unassigned: 0,
      problems_unchanged: 0,
      flashcards_assigned: 0,
      flashcards_still_unassigned: 0,
      flashcards_unchanged: 0,
      knowledge_node_count: 2,
    });
    mockBatchArchive.mockResolvedValue({ archived_count: 2, problem_ids: ["p1", "p2"] });
  });

  it("renders unified ProblemBankCore with course shell actions and normalizes unassigned chapter for UnifiedImportDialog", async () => {
    render(<QuestionBankPage />);

    await waitFor(() => {
      expect(screen.getByTestId("problem-bank-core")).toBeInTheDocument();
      expect(screen.getByTestId("bank-reconcile-chapters-btn")).toBeInTheDocument();
      expect(screen.getByTestId("bank-mounted-sets-btn")).toBeInTheDocument();
      expect(screen.getByText("Question p1")).toBeInTheDocument();
    });

    // 选择“未归属章节”筛选后，传给 UnifiedImportDialog 的 defaultContentNodeId 必须归一化为 undefined
    fireEvent.change(screen.getByTestId("bank-chapter-filter"), {
      target: { value: "__unassigned__" },
    });

    await waitFor(() => {
      expect(mockListQuestionBank).toHaveBeenLastCalledWith(
        "course-1",
        expect.objectContaining({ unassignedChapterOnly: true, contentNodeId: undefined }),
      );
    });

    fireEvent.click(screen.getByTestId("bank-unified-import-btn"));
    await waitFor(() => {
      expect(lastUnifiedImportProps?.open).toBe(true);
      expect(lastUnifiedImportProps?.defaultContentNodeId).toBeUndefined();
    });

    // 切到具体章节后再打开导入，应透传该章节 ID
    fireEvent.change(screen.getByTestId("bank-chapter-filter"), {
      target: { value: "ch-1" },
    });
    await waitFor(() => {
      expect(lastUnifiedImportProps?.defaultContentNodeId).toBe("ch-1");
    });
  });

  it("calls reconcileCourseChapters from course shell top action", async () => {
    render(<QuestionBankPage />);

    await waitFor(() => {
      expect(screen.getByTestId("bank-reconcile-chapters-btn")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("bank-reconcile-chapters-btn"));
    await waitFor(() => {
      expect(mockReconcileChapters).toHaveBeenCalledWith("course-1", {
        mode: "unassigned_only",
        useLlm: true,
      });
    });
  });

  it("hides course edit buttons in guest and read-only mode while preserving select-all practice", async () => {
    mockShellState = {
      courseId: "course-1",
      isGuest: true,
      canEditCourse: false,
      aiActionsEnabled: false,
    };

    render(<QuestionBankPage />);

    await waitFor(() => {
      expect(screen.getByTestId("problem-bank-core")).toBeInTheDocument();
      expect(screen.getByTestId("bank-select-all-checkbox")).toBeInTheDocument();
    });

    expect(screen.queryByTestId("bank-reconcile-chapters-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bank-unified-import-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("bank-mounted-sets-btn")).not.toBeInTheDocument();
  });
});
