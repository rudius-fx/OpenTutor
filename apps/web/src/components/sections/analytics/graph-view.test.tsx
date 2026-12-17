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

  it("filters nodes by allowedNodeIds and renders pan/zoom controls", async () => {
    getKnowledgeGraph.mockResolvedValue({
      nodes: [
        { id: "n1", label: "Pointers", level: 1, size: 12, color: "#000", status: "in_progress", mastery: 0.6 },
        { id: "n2", label: "Arrays", level: 1, size: 12, color: "#000", status: "mastered", mastery: 0.9 },
        { id: "n3", label: "File IO", level: 1, size: 12, color: "#000", status: "not_started", mastery: 0 },
      ],
      edges: [
        { source: "n1", target: "n2", type: "prerequisite" },
        { source: "n2", target: "n3", type: "related" },
      ],
    });

    render(<GraphView courseId="course-1" allowedNodeIds={new Set(["n1", "n2"])} />);

    expect(await screen.findByText("Pointers")).toBeInTheDocument();
    expect(screen.getByText("Arrays")).toBeInTheDocument();
    expect(screen.queryByText("File IO")).not.toBeInTheDocument();
    expect(screen.getByLabelText("graph.zoomIn")).toBeInTheDocument();
    expect(screen.getByLabelText("graph.resetView")).toBeInTheDocument();
  });
});
