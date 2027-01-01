import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MarkdownRenderer } from "./shared/markdown-renderer";
import { MessageBubble } from "./chat/message-bubble";
import { CourseFollowingTimeline } from "./sections/plan/_components/course-following-timeline";
import { getDaysLeft } from "./sections/plan/_components/plan-helpers";
import { ReviewSummaryView } from "./sections/analytics/review-summary-view";
import type { ChatMessage } from "@/store/chat";
import type { StudyGoal } from "@/lib/api";

const stableT = (key: string) => key;
const stableTF = (key: string, params?: Record<string, string | number | null | undefined>) =>
  `${key}:${JSON.stringify(params ?? {})}`;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableTF,
  useLocale: () => ({ locale: "zh", setLocale: vi.fn() }),
}));

const mockGetFeatureFlags = vi.fn();
const mockGetReviewSession = vi.fn();

vi.mock("@/lib/api", () => ({
  getFeatureFlags: (...args: unknown[]) => mockGetFeatureFlags(...args),
  getReviewSession: (...args: unknown[]) => mockGetReviewSession(...args),
}));

vi.mock("@/components/chat/action-card", () => ({
  ActionCard: () => null,
}));

describe("Browser QA regressions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("MarkdownRenderer renders GFM tables as real HTML tables", () => {
    const md = "| Type | Example | Mutable |\n|------|---------|--------|\n| int | 42 | No |";
    const { container } = render(<MarkdownRenderer content={md} />);
    expect(container.querySelector("table")).not.toBeNull();
    expect(container.querySelectorAll("th").length).toBe(3);
    expect(container.querySelectorAll("td").length).toBe(3);
    expect(screen.getByText("Mutable")).toBeInTheDocument();
  });

  it("MessageBubble renders assistant Markdown instead of raw asterisks", () => {
    const msg: ChatMessage = {
      id: "m-1",
      role: "assistant",
      content: "欢迎回到 **Python 基础**！\n\n`x = 10`",
      timestamp: new Date("2027-01-01T00:00:00Z"),
    };
    const { container } = render(<MessageBubble message={msg} />);
    const strong = container.querySelector("strong");
    expect(strong).not.toBeNull();
    expect(strong?.textContent).toBe("Python 基础");
    expect(container.querySelector("code")?.textContent).toBe("x = 10");
  });

  it("CourseFollowingTimeline hides completed goals and computes calendar-day diff consistently", () => {
    const now = new Date();
    const target = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 10);
    const yyyy = target.getFullYear();
    const mm = String(target.getMonth() + 1).padStart(2, "0");
    const dd = String(target.getDate()).padStart(2, "0");
    const dateStr = `${yyyy}-${mm}-${dd}`;

    expect(getDaysLeft(dateStr)).toBe(10);

    const goals: StudyGoal[] = [
      {
        id: "g-active",
        user_id: "u1",
        course_id: "c1",
        title: "进行中目标",
        objective: "obj",
        status: "active",
        target_date: dateStr,
        linked_task_count: 0,
      } as StudyGoal,
      {
        id: "g-done",
        user_id: "u1",
        course_id: "c1",
        title: "已完成目标",
        objective: "obj",
        status: "completed",
        target_date: dateStr,
        linked_task_count: 0,
      } as StudyGoal,
    ];

    render(<CourseFollowingTimeline goals={goals} t={stableT} tf={stableTF} />);
    expect(screen.getByText("进行中目标")).toBeInTheDocument();
    expect(screen.queryByText("已完成目标")).not.toBeInTheDocument();
  });

  it("ReviewSummaryView skips getReviewSession silently when lector flag is disabled", async () => {
    mockGetFeatureFlags.mockResolvedValue({
      loom: true,
      lector: false,
      cat_pretest: false,
      browser: false,
      vision: false,
      notion_export: false,
    });

    render(<ReviewSummaryView courseId="course-1" />);
    await waitFor(() => {
      expect(screen.getByText("reviewSummary.empty")).toBeInTheDocument();
    });
    expect(mockGetFeatureFlags).toHaveBeenCalledTimes(1);
    expect(mockGetReviewSession).not.toHaveBeenCalled();
  });
});
