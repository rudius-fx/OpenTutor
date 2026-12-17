import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@/test-utils";
import { GraphView } from "./graph-view";

const getKnowledgeGraph = vi.fn();

vi.mock("@/lib/api", () => ({
  getKnowledgeGraph: (...args: unknown[]) => getKnowledgeGraph(...args),
}));

vi.mock("@/lib/error-telemetry", () => ({
  trackApiFailure: vi.fn(),
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => key,
}));

describe("GraphView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders empty state directly without LOOM feature flag gating", async () => {
    getKnowledgeGraph.mockResolvedValue({ nodes: [], edges: [] });

    render(<GraphView courseId="course-1" />);

    await screen.findByText("graph.emptyHint");
    expect(getKnowledgeGraph).toHaveBeenCalledWith("course-1");
  });

  it("renders error state when knowledge graph request fails", async () => {
    getKnowledgeGraph.mockRejectedValue(new Error("graph unavailable"));

    render(<GraphView courseId="course-1" />);

    await screen.findByText("graph.loadFailed");
    expect(getKnowledgeGraph).toHaveBeenCalledWith("course-1");
  });
});
