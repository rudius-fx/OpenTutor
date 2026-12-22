import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import {
  getContentTree,
  getAiNoteForNode,
  listPersonalNotes,
  getPersonalNote,
  savePersonalNote,
} from "@/lib/api";
import { useCourseStore } from "@/store/course";
import { NotesSection } from "./notes-section";

vi.mock("@/lib/api", () => ({
  getContentTree: vi.fn().mockResolvedValue([]),
  listGeneratedNoteBatches: vi.fn().mockResolvedValue([]),
  getAiNoteForNode: vi.fn().mockRejectedValue({ status: 404 }),
  listPersonalNotes: vi.fn().mockResolvedValue({ course_id: "test", items: [] }),
  getPersonalNote: vi.fn().mockResolvedValue({
    course_id: "test",
    content_node_id: "node-1",
    markdown: "",
    exists: false,
    updated_at: null,
  }),
  savePersonalNote: vi.fn().mockResolvedValue({
    course_id: "test",
    content_node_id: "node-1",
    markdown: "My personal takeaway",
    exists: true,
    updated_at: "2026-12-22T00:00:00Z",
  }),
  deletePersonalNote: vi.fn().mockResolvedValue({
    deleted: true,
    course_id: "test",
    content_node_id: "node-1",
  }),
}));
vi.mock("@/lib/i18n-context", () => ({ useT: () => (key: string) => key }));
vi.mock("@/components/shared/markdown-renderer", () => ({ MarkdownRenderer: () => null }));

beforeEach(() => {
  useCourseStore.setState({
    courses: [],
    activeCourse: null,
    contentTree: [],
    contentTrees: {},
    ingestionJobs: [],
    ingestionJobsByCourse: {},
    loading: false,
    error: null,
    contentError: null,
    jobsError: null,
  });
  vi.mocked(getContentTree).mockReset().mockResolvedValue([]);
  vi.mocked(getAiNoteForNode).mockReset().mockRejectedValue({ status: 404 });
  vi.mocked(listPersonalNotes).mockReset().mockResolvedValue({ course_id: "test", items: [] });
  vi.mocked(getPersonalNote).mockReset().mockResolvedValue({
    course_id: "test",
    content_node_id: "node-1",
    markdown: "",
    exists: false,
    updated_at: null,
  });
  vi.mocked(savePersonalNote).mockReset().mockResolvedValue({
    course_id: "test",
    content_node_id: "node-1",
    markdown: "My personal takeaway",
    exists: true,
    updated_at: "2026-12-22T00:00:00Z",
  });
});

it("waits for the content tree before showing the empty notes state", async () => {
  render(<NotesSection courseId="test" />);
  expect(screen.getByRole("status", { name: "block.loading" })).toBeInTheDocument();
  expect(screen.queryByText("notes.empty")).not.toBeInTheDocument();

  expect(await screen.findByText("notes.empty")).toBeInTheDocument();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

it("shows an error and retry when the content tree fails to load", async () => {
  vi.mocked(getContentTree).mockRejectedValue(new Error("network down"));

  render(<NotesSection courseId="test" />);

  expect(await screen.findByTestId("notes-tree-error")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("notes.treeLoadFailed");
  expect(screen.getByText("network down")).toBeInTheDocument();
  expect(screen.queryByText("notes.empty")).not.toBeInTheDocument();

  vi.mocked(getContentTree).mockResolvedValue([]);
  fireEvent.click(screen.getByRole("button", { name: "notes.retry" }));

  expect(await screen.findByText("notes.empty")).toBeInTheDocument();
  expect(screen.queryByTestId("notes-tree-error")).not.toBeInTheDocument();
});

it("allows signed-in non-owner to edit personal chapter notes while hiding AI regenerate", async () => {
  useCourseStore.setState({
    contentTrees: {
      test: [
        {
          id: "node-1",
          title: "Chapter 1",
          type: "section",
          content: "Course text",
          level: 1,
          order_index: 0,
          source_type: "markdown",
          children: [],
        },
      ],
    },
  });

  render(<NotesSection courseId="test" isGuest={false} canEditCourse={false} />);

  // 非作者隐藏 AI 重构按钮，但保留「我的笔记」Tab
  expect(screen.queryByTestId("notes-generate")).not.toBeInTheDocument();
  const personalTab = screen.getByTestId("notes-personal-tab");
  fireEvent.click(personalTab);

  const textarea = await screen.findByTestId("personal-note-textarea");
  fireEvent.change(textarea, { target: { value: "My personal takeaway" } });
  fireEvent.click(screen.getByTestId("personal-note-save-btn"));

  await waitFor(() => {
    expect(savePersonalNote).toHaveBeenCalledWith("test", "node-1", "My personal takeaway");
  });
});

it("hides personal note tab for guest users", () => {
  useCourseStore.setState({
    contentTrees: {
      test: [
        {
          id: "node-1",
          title: "Chapter 1",
          type: "section",
          content: "Course text",
          level: 1,
          order_index: 0,
          source_type: "markdown",
          children: [],
        },
      ],
    },
  });

  render(<NotesSection courseId="test" isGuest={true} canEditCourse={false} />);
  expect(screen.queryByTestId("notes-personal-tab")).not.toBeInTheDocument();
  expect(screen.queryByTestId("notes-generate")).not.toBeInTheDocument();
});
