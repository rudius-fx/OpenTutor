import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MarkdownRenderer } from "./markdown-renderer";

vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    render: vi.fn().mockResolvedValue({
      svg: '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script><text>Safe diagram</text></svg>',
    }),
  },
}));

describe("MarkdownRenderer dependency compatibility", () => {
  it("renders inline and display math through the real KaTeX plugins", () => {
    const { container } = render(
      <MarkdownRenderer content={"Inline $x^2$\n\n$$\n\\frac{1}{2}\n$$"} />,
    );

    expect(container.querySelectorAll(".katex")).toHaveLength(2);
    expect(container.querySelector(".katex-display")).not.toBeNull();
    expect(container.querySelector(".katex-error")).toBeNull();
  });

  it("sanitizes diagram SVG while retaining readable diagram content", async () => {
    const { container } = render(
      <MarkdownRenderer content={"```mermaid\ngraph TD\n A --> B\n```"} />,
    );

    await waitFor(() => expect(screen.getByText("Safe diagram")).toBeInTheDocument());
    expect(container.querySelector("svg")).not.toBeNull();
    expect(container.querySelector("script, [onload]")).toBeNull();
  });

  it("does not enable trusted HTML commands in math", () => {
    const { container } = render(
      <MarkdownRenderer content={"$\\href{javascript:alert(1)}{click}$"} />,
    );

    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
  });

  it("inline mode downgrades block and interactive elements safely for button nesting", () => {
    const content = [
      "# Title",
      "",
      "Visit [link](https://example.com) with `struct Book`",
      "",
      "> Quote text",
      "",
      "- item 1",
      "",
      "```mermaid",
      "graph TD",
      "  A --> B",
      "```",
    ].join("\n");

    const { container } = render(<MarkdownRenderer content={content} inline />);

    expect(container.querySelector("div, p, a, h1, ul, li, blockquote, pre, table")).toBeNull();
    expect(container.querySelector('[role="article"]')).toBeNull();
    expect(container.querySelector("code")?.className).toContain("font-mono");
  });

  it("renders fenced code without double pre nesting and respects disableLinks in compact mode", () => {
    const { container } = render(
      <MarkdownRenderer
        content={"Line 1\nLine 2\n\n```\nint x = 1;\n```\n\n[docs](https://example.com)"}
        compact
        disableLinks
      />,
    );

    expect(container.querySelectorAll("pre")).toHaveLength(1);
    expect(container.querySelector("pre pre")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container.querySelector("p")?.className).toContain("whitespace-pre-line");
  });
});
