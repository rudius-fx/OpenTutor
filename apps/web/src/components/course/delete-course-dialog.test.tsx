import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@/test-utils";
import userEvent from "@testing-library/user-event";
import { DeleteCourseDialog } from "./delete-course-dialog";

const deleteCourse = vi.fn();
const push = vi.fn();

vi.mock("@/lib/api", () => ({
  deleteCourse: (...args: unknown[]) => deleteCourse(...args),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

vi.mock("@/lib/cache", () => ({
  ttlCache: { invalidate: vi.fn() },
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

vi.mock("@/store/course", () => ({
  useCourseStore: { setState: vi.fn() },
}));

const openDialog = async () => {
  const user = userEvent.setup();
  await user.click(screen.getByTestId("course-delete-open"));
  return user;
};

describe("DeleteCourseDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    deleteCourse.mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps the confirm button disabled until the course name is typed", async () => {
    render(<DeleteCourseDialog courseId="c1" courseName="Linear Algebra" />);
    const user = await openDialog();

    const confirm = screen.getByTestId("course-delete-confirm");
    expect(confirm).toBeDisabled();

    await user.type(screen.getByTestId("course-delete-input"), "Linear");
    expect(confirm).toBeDisabled();

    await user.type(screen.getByTestId("course-delete-input"), " Algebra");
    expect(confirm).toBeEnabled();
  });

  it("deletes, invalidates the dashboard cache and returns home", async () => {
    render(<DeleteCourseDialog courseId="c1" courseName="Linear Algebra" />);
    const user = await openDialog();
    await user.type(screen.getByTestId("course-delete-input"), "Linear Algebra");
    await user.click(screen.getByTestId("course-delete-confirm"));

    await waitFor(() => expect(deleteCourse).toHaveBeenCalledWith("c1"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/"));
  });

  it("stays open and reports the error when deletion fails", async () => {
    deleteCourse.mockRejectedValue(new Error("boom"));
    render(<DeleteCourseDialog courseId="c1" courseName="Linear Algebra" />);
    const user = await openDialog();
    await user.type(screen.getByTestId("course-delete-input"), "Linear Algebra");
    await user.click(screen.getByTestId("course-delete-confirm"));

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("boom"));
    expect(screen.getByTestId("course-delete-confirm")).toBeEnabled();
    expect(push).not.toHaveBeenCalled();
  });

  it("does not delete when the typed name does not match", async () => {
    render(<DeleteCourseDialog courseId="c1" courseName="Linear Algebra" />);
    const user = await openDialog();
    await user.type(screen.getByTestId("course-delete-input"), "linear algebra");
    expect(screen.getByTestId("course-delete-confirm")).toBeDisabled();
    expect(deleteCourse).not.toHaveBeenCalled();
  });
});
