import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { FlashcardView } from "./flashcard-view";

function freshCards() {
  return [
    { id: "c1", front: "What is 2+2?", back: "4", interval: 1, ease_factor: 2.5, repetitions: 0, batch_id: "batch-1", card_index: 0 },
    { id: "c2", front: "Capital of France?", back: "Paris", interval: 1, ease_factor: 2.5, repetitions: 0, batch_id: "batch-1", card_index: 1 },
  ];
}

vi.mock("@/lib/api", () => ({
  getDueFlashcards: vi.fn(),
  getLectorOrderedFlashcards: vi.fn(),
  generateFlashcards: vi.fn(),
  reviewFlashcard: vi.fn(),
  saveGeneratedFlashcards: vi.fn(),
  listGeneratedFlashcardBatches: vi.fn(),
  updateFlashcard: vi.fn(),
  archiveFlashcard: vi.fn(),
  batchArchiveFlashcards: vi.fn(),
  reconcileCourseChapters: vi.fn(),
  getConceptFlashcardCoverage: vi.fn(),
  syncFlashcardsByConcepts: vi.fn(),
  importApkgFlashcards: vi.fn(),
}));

vi.mock("@/lib/api/practice", () => ({
  getLectorOrderedFlashcards: vi.fn(),
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
  useTF: () => (key: string) => key,
}));

vi.mock("@/store/workspace", () => ({
  useWorkspaceStore: Object.assign(
    (selector: (s: Record<string, unknown>) => unknown) =>
      selector({ sectionRefreshKey: { practice: 0 }, spaceLayout: { mode: "self_paced" } }),
    { getState: () => ({ sectionRefreshKey: { practice: 0 }, spaceLayout: { mode: "self_paced" } }) },
  ),
}));

const loadBatchesMock = vi.fn();

vi.mock("@/hooks/use-batch-manager", () => ({
  useBatchManager: () => ({ saving: false, latestBatch: null, wrapSave: vi.fn(), loadBatches: loadBatchesMock }),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/components/shared/ai-feature-blocked", () => ({
  AiFeatureBlocked: () => <div data-testid="ai-blocked" />,
}));

vi.mock("./use-quiz-persistence", () => ({
  useFlashcardPersistence: () => ({ save: vi.fn(), load: vi.fn().mockReturnValue(null), clear: vi.fn() }),
}));

describe("FlashcardView", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    const api = await import("@/lib/api");
    const practice = await import("@/lib/api/practice");
    (api.getDueFlashcards as ReturnType<typeof vi.fn>).mockResolvedValue({ cards: freshCards(), due_count: 2 });
    (api.generateFlashcards as ReturnType<typeof vi.fn>).mockResolvedValue({ cards: freshCards(), count: 2 });
    (api.reviewFlashcard as ReturnType<typeof vi.fn>).mockResolvedValue({});
    (api.saveGeneratedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValue({
      id: "asset-1",
      batch_id: "batch-auto-1",
      version: 1,
      replaced: false,
    });
    (api.listGeneratedFlashcardBatches as ReturnType<typeof vi.fn>).mockResolvedValue([]);
    (api.getConceptFlashcardCoverage as ReturnType<typeof vi.fn>).mockResolvedValue({
      course_id: "test-course",
      cards_per_concept: 2,
      course_total_concepts: 0,
      total_concepts: 0,
      covered_concepts: 0,
      missing_concepts: 0,
      missing_items: [],
    });
    (api.syncFlashcardsByConcepts as ReturnType<typeof vi.fn>).mockResolvedValue({
      status: "generated",
      course_id: "test-course",
      batch_id: "batch-concept-1",
      cards: [
        {
          id: "c-new",
          front: "Concept card front",
          back: "Concept card back",
          batch_id: "batch-concept-1",
          card_index: 0,
        },
      ],
      created_count: 1,
      cards_per_concept: 2,
      generated_concepts: ["Pointers"],
      skipped_concepts: [],
      failed_concepts: [],
      remaining_missing_concepts: 0,
    });
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValue({ cards: freshCards(), count: 2 });
    (practice.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValue({ cards: freshCards(), count: 2 });
  });

  it("renders loading state initially", async () => {
    render(<FlashcardView courseId="test-course" />);
    expect(screen.getByRole("status", { name: "block.loading" })).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });
  });

  it("renders flashcard question after loading", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => {
      expect(screen.getByText("What is 2+2?")).toBeInTheDocument();
    });
  });

  it("has accessible flashcard button", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ })).toBeInTheDocument();
    });
  });

  it("flips card on click", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    const card = screen.getByRole("button", { name: /flashcard\.ariaQuestion/ });
    fireEvent.click(card);

    expect(screen.getByRole("button", { name: /flashcard\.ariaAnswer/ })).toBeInTheDocument();
  });

  it("flips card on Enter key", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    const card = screen.getByRole("button", { name: /flashcard\.ariaQuestion/ });
    fireEvent.keyDown(card, { key: "Enter" });

    expect(screen.getByRole("button", { name: /flashcard\.ariaAnswer/ })).toBeInTheDocument();
  });

  it("shows rating buttons after flip", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));

    expect(screen.getByRole("button", { name: /Rate: flashcard\.again/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Rate: flashcard\.good/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Rate: flashcard\.easy/ })).toBeInTheDocument();
  });

  it("advances to next card after rating", async () => {
    const { reviewFlashcard } = await import("@/lib/api");
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.good/ }));

    await waitFor(() => {
      expect(reviewFlashcard).toHaveBeenCalledWith(
        expect.objectContaining({ id: "c1", front: "What is 2+2?", batch_id: "batch-1", card_index: 0 }),
        3,
        "batch-1",
        0,
      );
    });

    await waitFor(() => {
      expect(screen.getByText("Capital of France?")).toBeInTheDocument();
    });
  });

  it("shows completion message after all cards reviewed", async () => {
    const { reviewFlashcard } = await import("@/lib/api");
    (reviewFlashcard as ReturnType<typeof vi.fn>).mockResolvedValue({});

    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    // Review first card
    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.good/ }));

    await waitFor(() => screen.getByText("Capital of France?"));

    // Review second card
    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.easy/ }));

    await waitFor(() => {
      expect(screen.getByText(/flashcard\.allDone/)).toBeInTheDocument();
    });
  });

  it("has role=region with aria-label", async () => {
    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));
    expect(screen.getByRole("region", { name: "flashcard.title" })).toBeInTheDocument();
  });

  it("auto-saves newly generated flashcards and attaches batch_id and card_index for FSRS review", async () => {
    const api = await import("@/lib/api");
    const practice = await import("@/lib/api/practice");
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: [], count: 0 });
    (practice.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: [], count: 0 });
    (api.getDueFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: [], due_count: 0 });

    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("flashcard.generate"));

    fireEvent.click(screen.getByRole("button", { name: "flashcard.generate" }));

    await waitFor(() => {
      expect(api.saveGeneratedFlashcards).toHaveBeenCalledTimes(1);
    });
    expect(loadBatchesMock).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "flashcard.retrySave" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.good/ }));

    await waitFor(() => {
      expect(api.reviewFlashcard).toHaveBeenCalledWith(
        expect.objectContaining({
          id: "c1",
          batch_id: "batch-auto-1",
          card_index: 0,
        }),
        3,
        "batch-auto-1",
        0,
      );
    });
  });

  it("edits a persisted flashcard and blocks rating shortcuts while edit dialog is open", async () => {
    const api = await import("@/lib/api");
    const persisted = [
      { id: "c1", front: "What is 2+2?", back: "4", difficulty: "easy", batch_id: "b1", card_index: 0 },
      { id: "c2", front: "Capital of France?", back: "Paris", difficulty: "medium", batch_id: "b1", card_index: 1 },
    ];
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: persisted, count: 2 });
    (api.updateFlashcard as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ...persisted[0],
      front: "Edited 2+2?",
      back: "Four",
      difficulty: "hard",
    });

    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("What is 2+2?"));

    // Flip card, open edit dialog, press "3" key -> must NOT trigger reviewFlashcard
    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByTestId("flashcard-edit-btn"));
    await waitFor(() => screen.getByTestId("flashcard-edit-dialog"));
    fireEvent.keyDown(document, { key: "3" });
    expect(api.reviewFlashcard).not.toHaveBeenCalled();

    fireEvent.change(screen.getByDisplayValue("What is 2+2?"), { target: { value: "Edited 2+2?" } });
    fireEvent.change(screen.getByDisplayValue("4"), { target: { value: "Four" } });
    fireEvent.click(screen.getByRole("button", { name: "flashcard.edit.save" }));

    await waitFor(() => {
      expect(api.updateFlashcard).toHaveBeenCalledWith("b1", 0, {
        front: "Edited 2+2?",
        back: "Four",
        difficulty: "easy",
      });
    });
    expect(await screen.findByText("Edited 2+2?")).toBeInTheDocument();
  });

  it("deletes a persisted flashcard without shifting remaining card_index and supports chapter scope switching", async () => {
    const api = await import("@/lib/api");
    const persisted = [
      { id: "c1", front: "Card 0", back: "Ans 0", difficulty: "easy", batch_id: "b1", card_index: 0 },
      { id: "c2", front: "Card 1", back: "Ans 1", difficulty: "medium", batch_id: "b1", card_index: 2 },
    ];
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: persisted, count: 2 });
    (api.archiveFlashcard as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      archived: true,
      batch_id: "b1",
      card_index: 0,
    });

    const { rerender } = render(
      <FlashcardView courseId="test-course" contentNodeId="node-1" includeDescendants={true} />,
    );
    await waitFor(() => screen.getByText("Card 0"));
    expect(api.getLectorOrderedFlashcards).toHaveBeenCalledWith("test-course", {
      contentNodeId: "node-1",
      includeDescendants: true,
    });

    fireEvent.click(screen.getByTestId("flashcard-delete-btn"));
    await waitFor(() => screen.getByTestId("flashcard-delete-dialog"));
    fireEvent.click(screen.getByTestId("flashcard-delete-confirm-btn"));

    await waitFor(() => {
      expect(api.archiveFlashcard).toHaveBeenCalledWith("b1", 0);
    });
    expect(await screen.findByText("Card 1")).toBeInTheDocument();

    // Rating remaining card still sends its original card_index=2
    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.good/ }));
    await waitFor(() => {
      expect(api.reviewFlashcard).toHaveBeenCalledWith(
        expect.objectContaining({ batch_id: "b1", card_index: 2 }),
        3,
        "b1",
        2,
      );
    });

    // Completion screen exposes reload / generate actions
    expect(await screen.findByText("flashcard.reloadDue")).toBeInTheDocument();

    // Switching scope to course-wide reloads cleanly
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      cards: [{ id: "c-course", front: "Course Card", back: "Course Ans", difficulty: "easy", batch_id: "b2", card_index: 0 }],
      count: 1,
    });
    rerender(<FlashcardView courseId="test-course" />);
    expect(await screen.findByText("Course Card")).toBeInTheDocument();
  });

  it("supports batch archiving flashcards via manage dialog", async () => {
    const api = await import("@/lib/api");
    const persisted = [
      { id: "c1", front: "Batch Card 0", back: "A0", difficulty: "easy", batch_id: "b1", card_index: 0 },
      { id: "c2", front: "Batch Card 1", back: "A1", difficulty: "medium", batch_id: "b1", card_index: 1 },
    ];
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: persisted, count: 2 });
    (api.batchArchiveFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      archived_count: 1,
      items: [{ batch_id: "b1", card_index: 0 }],
    });

    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByText("Batch Card 0"));

    fireEvent.click(screen.getByTestId("flashcard-manage-btn"));
    await waitFor(() => screen.getByTestId("flashcard-manage-dialog"));
    const checkboxes = screen.getAllByRole("checkbox");
    fireEvent.click(checkboxes[0]);
    fireEvent.click(screen.getByRole("button", { name: "quiz.manage.archiveSelected" }));

    await waitFor(() => {
      expect(api.batchArchiveFlashcards).toHaveBeenCalledWith([{ batch_id: "b1", card_index: 0 }]);
    });
    expect(await screen.findByText("Batch Card 1")).toBeInTheDocument();
  });

  it("supports unassigned filter and chapter reconcile in course-wide view", async () => {
    const api = await import("@/lib/api");
    (api.reconcileCourseChapters as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      problems_assigned: 0,
      problems_still_unassigned: 0,
      problems_unchanged: 0,
      flashcards_assigned: 1,
      flashcards_still_unassigned: 0,
      flashcards_unchanged: 1,
      knowledge_node_count: 2,
    });

    render(<FlashcardView courseId="test-course" />);
    await waitFor(() => screen.getByTestId("flashcard-filter-unassigned"));

    fireEvent.click(screen.getByTestId("flashcard-filter-unassigned"));
    await waitFor(() => {
      expect(api.getLectorOrderedFlashcards).toHaveBeenLastCalledWith("test-course", {
        unassignedOnly: true,
      });
    });

    fireEvent.click(screen.getByTestId("flashcard-reconcile-chapters-btn"));
    await waitFor(() => {
      expect(api.reconcileCourseChapters).toHaveBeenCalledWith("test-course", {
        mode: "unassigned_only",
        useLlm: true,
      });
    });
  });

  it("preserves explicit null content_node_id on generated flashcards when saving from chapter scope", async () => {
    const api = await import("@/lib/api");
    (api.getLectorOrderedFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: [], count: 0 });
    (api.getDueFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ cards: [], due_count: 0 });
    (api.generateFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      cards: [
        {
          id: "c-null",
          front: "Unassigned card",
          back: "Ans",
          difficulty: "easy",
          content_node_id: null,
          fsrs: { difficulty: 5, stability: 0, reps: 0, lapses: 0, state: "new", due: null },
        },
      ],
      count: 1,
    });

    render(<FlashcardView courseId="test-course" contentNodeId="node-parent" includeDescendants={true} />);
    await waitFor(() => screen.getByText("flashcard.generateChapter"));
    fireEvent.click(screen.getByRole("button", { name: "flashcard.generateChapter" }));

    await waitFor(() => {
      expect(api.saveGeneratedFlashcards).toHaveBeenCalledWith(
        "test-course",
        expect.arrayContaining([expect.objectContaining({ id: "c-null", content_node_id: null })]),
        "flashcard.defaultSetTitle",
        undefined,
        "node-parent",
        "auto",
      );
    });

    fireEvent.click(screen.getByRole("button", { name: /flashcard\.ariaQuestion/ }));
    fireEvent.click(screen.getByRole("button", { name: /Rate: flashcard\.good/ }));
    await waitFor(() => {
      expect(api.reviewFlashcard).toHaveBeenCalledWith(
        expect.objectContaining({ id: "c-null", content_node_id: null }),
        3,
        "batch-auto-1",
        0,
      );
    });
  });

  it("syncs missing concept flashcards and prepends returned cards", async () => {
    const api = await import("@/lib/api");
    (api.getConceptFlashcardCoverage as ReturnType<typeof vi.fn>).mockResolvedValue({
      course_id: "test-course",
      cards_per_concept: 2,
      course_total_concepts: 2,
      total_concepts: 2,
      covered_concepts: 1,
      missing_concepts: 1,
      missing_items: [{ concept_id: "kn-1", name: "Pointers", existing_count: 0 }],
    });

    render(<FlashcardView courseId="test-course" />);
    const syncBtn = await screen.findByTestId("flashcard-sync-concepts-btn");
    expect(syncBtn).not.toBeDisabled();

    fireEvent.click(syncBtn);
    await waitFor(() => {
      expect(api.syncFlashcardsByConcepts).toHaveBeenCalledWith(
        expect.objectContaining({ course_id: "test-course" }),
      );
    });
    expect(await screen.findByText("Concept card front")).toBeInTheDocument();
  });

  it("disables concept flashcard sync button when aiActionsEnabled is false", async () => {
    const api = await import("@/lib/api");
    (api.getConceptFlashcardCoverage as ReturnType<typeof vi.fn>).mockResolvedValue({
      course_id: "test-course",
      cards_per_concept: 2,
      course_total_concepts: 2,
      total_concepts: 2,
      covered_concepts: 0,
      missing_concepts: 2,
      missing_items: [{ concept_id: "kn-1", name: "Pointers", existing_count: 0 }],
    });

    render(<FlashcardView courseId="test-course" aiActionsEnabled={false} />);
    const syncBtn = await screen.findByTestId("flashcard-sync-concepts-btn");
    expect(syncBtn).toBeDisabled();
  });

  it("imports .apkg deck from toolbar and refreshes flashcards", async () => {
    const api = await import("@/lib/api");
    (api.importApkgFlashcards as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      batch_id: "batch-apkg-1",
      saved: 5,
      title: "vocab",
      warnings: [],
    });

    render(<FlashcardView courseId="test-course" />);
    const input = (await screen.findByTestId("flashcard-import-apkg-input")) as HTMLInputElement;
    const file = new File([new Uint8Array([0x50, 0x4b])], "vocab.apkg", {
      type: "application/octet-stream",
    });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => {
      expect(api.importApkgFlashcards).toHaveBeenCalledWith(
        "test-course",
        file,
        expect.objectContaining({ contentNodeId: undefined }),
      );
      expect(loadBatchesMock).toHaveBeenCalled();
    });
  });
});
