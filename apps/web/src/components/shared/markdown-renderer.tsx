"use client";

import { useEffect, useRef, useState } from "react";
import DOMPurify from "dompurify";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import { buildMermaidFallbackText, stabilizeMermaidCode } from "@/lib/markdown/mermaid";
import "katex/dist/katex.min.css";

type MermaidInstance = typeof import("mermaid")["default"];

// 模块级插件常量，避免每次渲染重建 unified 管线；strict: false 降低非严格符号告警噪音
const REMARK_PLUGINS = [remarkMath];
const REHYPE_PLUGINS: Parameters<typeof ReactMarkdown>[0]["rehypePlugins"] = [
  [rehypeKatex, { strict: false }],
];

let mermaidLoader: Promise<MermaidInstance> | null = null;

function getMermaid() {
  if (!mermaidLoader) {
    mermaidLoader = import("mermaid").then(({ default: mermaid }) => {
      mermaid.initialize({
        startOnLoad: false,
        theme: "default",
        suppressErrorRendering: true,
      });
      return mermaid;
    });
  }
  return mermaidLoader;
}

function createMermaidRenderId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `mermaid-${crypto.randomUUID()}`;
  }
  return `mermaid-${Math.random().toString(36).slice(2, 10)}`;
}

function MermaidBlock({ code }: { code: string }) {
  const renderIdRef = useRef<string | null>(null);
  const [svgMarkup, setSvgMarkup] = useState("");
  const [fallbackText, setFallbackText] = useState("");

  if (renderIdRef.current == null) {
    renderIdRef.current = createMermaidRenderId();
  }

  useEffect(() => {
    let cancelled = false;

    (async () => {
      try {
        const mermaid = await getMermaid();
        const preparedCode = stabilizeMermaidCode(code);
        const renderId = renderIdRef.current ?? createMermaidRenderId();
        renderIdRef.current = renderId;
        const { svg } = await mermaid.render(renderId, preparedCode);
        if (!cancelled) {
          setSvgMarkup(DOMPurify.sanitize(svg));
          setFallbackText("");
        }
      } catch {
        if (!cancelled) {
          setSvgMarkup("");
          setFallbackText(buildMermaidFallbackText(code));
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [code]);

  if (svgMarkup) {
    return (
      <div
        className="my-4 flex justify-center"
        dangerouslySetInnerHTML={{ __html: svgMarkup }}
      />
    );
  }

  if (fallbackText) {
    return (
      <div className="my-4">
        <div className="rounded-xl border border-border/60 bg-muted/20 p-3">
          <p className="mb-2 text-xs font-medium text-muted-foreground">
            Diagram preview unavailable. Showing a text outline instead.
          </p>
          <pre className="whitespace-pre-wrap text-sm text-foreground">{fallbackText}</pre>
        </div>
      </div>
    );
  }

  return (
    <div className="my-4">
      <div className="rounded-xl border border-border/40 bg-muted/10 px-3 py-2 text-xs text-muted-foreground">
        Rendering diagram...
      </div>
    </div>
  );
}

interface HastElementLike {
  type?: string;
  tagName?: string;
  properties?: { className?: string | string[] };
  children?: HastElementLike[];
}

function isMermaidPreNode(node: unknown): boolean {
  const preNode = node as HastElementLike | undefined;
  const firstChild = preNode?.children?.find((child) => child.type === "element" && child.tagName === "code");
  const rawClasses = firstChild?.properties?.className;
  if (Array.isArray(rawClasses)) {
    return rawClasses.some((cls) => String(cls) === "language-mermaid");
  }
  if (typeof rawClasses === "string") {
    return rawClasses.split(/\s+/).includes("language-mermaid");
  }
  return false;
}

export interface MarkdownRendererProps {
  content: string;
  className?: string;
  /** 用于 <button> 等行内交互元素内部：严禁输出任何块级或交互子标签。 */
  inline?: boolean;
  /** 用于题干、解析、闪卡等紧凑卡片场景：紧凑段间距 + 保留单换行。 */
  compact?: boolean;
  /** 禁用 <a> 交互链接（用于 role="button" 容器如闪卡，防止交互嵌套）。 */
  disableLinks?: boolean;
}

function buildInlineComponents(): Components {
  return {
    p({ children }) {
      return <span className="block [&+&]:mt-1 whitespace-pre-line">{children}</span>;
    },
    a({ children }) {
      return <span className="underline">{children}</span>;
    },
    pre({ children }) {
      return (
        <span className="mt-1 block overflow-x-auto rounded-lg bg-muted/40 px-2.5 py-1.5 font-mono text-xs text-left whitespace-pre [&_code]:bg-transparent [&_code]:p-0 [&_code]:rounded-none [&_code]:text-inherit">
          {children}
        </span>
      );
    },
    code({ className: codeClassName, children, ...props }) {
      const match = /language-(\w+)/.exec(codeClassName || "");
      if (match?.[1] === "mermaid") {
        return (
          <span className="block overflow-x-auto font-mono text-xs whitespace-pre">
            {String(children).trim()}
          </span>
        );
      }
      return (
        <code
          className={`rounded bg-muted/60 px-1 py-0.5 font-mono text-[0.92em] ${codeClassName ?? ""}`.trim()}
          {...props}
        >
          {children}
        </code>
      );
    },
    h1: ({ children }) => <span className="block font-semibold">{children}</span>,
    h2: ({ children }) => <span className="block font-semibold">{children}</span>,
    h3: ({ children }) => <span className="block font-semibold">{children}</span>,
    h4: ({ children }) => <span className="block font-semibold">{children}</span>,
    h5: ({ children }) => <span className="block font-semibold">{children}</span>,
    h6: ({ children }) => <span className="block font-semibold">{children}</span>,
    blockquote: ({ children }) => (
      <span className="block border-l-2 border-border pl-2 text-muted-foreground">{children}</span>
    ),
    ul: ({ children }) => <span className="block space-y-0.5">{children}</span>,
    ol: ({ children }) => <span className="block space-y-0.5">{children}</span>,
    li: ({ children }) => <span className="block">• {children}</span>,
    hr: () => <span className="my-1 block border-t border-border/60" />,
    table: ({ children }) => <span className="block overflow-x-auto text-xs">{children}</span>,
    thead: ({ children }) => <span className="block font-medium">{children}</span>,
    tbody: ({ children }) => <span className="block">{children}</span>,
    tr: ({ children }) => <span className="block">{children}</span>,
    th: ({ children }) => <span className="mr-2 inline-block font-medium">{children}</span>,
    td: ({ children }) => <span className="mr-2 inline-block">{children}</span>,
  };
}

function buildBlockComponents({
  compact,
  disableLinks,
}: {
  compact: boolean;
  disableLinks: boolean;
}): Components {
  return {
    p({ children }) {
      return compact ? (
        <p className="whitespace-pre-line">{children}</p>
      ) : (
        <p>{children}</p>
      );
    },
    ...(disableLinks
      ? {
          a({ children }: { children?: React.ReactNode }) {
            return <span className="underline">{children}</span>;
          },
        }
      : {}),
    pre({ node, children }) {
      if (isMermaidPreNode(node)) {
        return <>{children}</>;
      }
      return (
        <pre
          className={`${
            compact ? "my-1.5 p-2.5 text-xs" : "my-2 p-3.5 text-sm"
          } overflow-x-auto rounded-xl bg-muted/40 text-left font-mono leading-relaxed whitespace-pre [&_code]:bg-transparent [&_code]:p-0 [&_code]:rounded-none [&_code]:text-inherit`}
        >
          {children}
        </pre>
      );
    },
    code({ className: codeClassName, children, ...props }) {
      const match = /language-(\w+)/.exec(codeClassName || "");
      const language = match?.[1];

      if (language === "mermaid") {
        return <MermaidBlock code={String(children).trim()} />;
      }

      return (
        <code
          className={`rounded-md bg-muted/50 px-1.5 py-0.5 font-mono text-[0.92em] ${codeClassName ?? ""}`.trim()}
          {...props}
        >
          {children}
        </code>
      );
    },
    ul({ children }) {
      return (
        <ul className={`${compact ? "my-1.5 pl-4 space-y-0.5" : "my-2 pl-5 space-y-1"} list-disc text-left`}>
          {children}
        </ul>
      );
    },
    ol({ children }) {
      return (
        <ol className={`${compact ? "my-1.5 pl-4 space-y-0.5" : "my-2 pl-5 space-y-1"} list-decimal text-left`}>
          {children}
        </ol>
      );
    },
    table({ children }) {
      return (
        <div className="my-3 overflow-x-auto">
          <table className="w-full border-collapse border border-border/60 text-sm">
            {children}
          </table>
        </div>
      );
    },
    th({ children }) {
      return (
        <th className="border border-border/60 bg-muted/30 px-3 py-2 text-left font-medium">
          {children}
        </th>
      );
    },
    td({ children }) {
      return <td className="border border-border/60 px-3 py-2">{children}</td>;
    },
  };
}

const INLINE_COMPONENTS = buildInlineComponents();
const DEFAULT_BLOCK_COMPONENTS = buildBlockComponents({ compact: false, disableLinks: false });
const COMPACT_BLOCK_COMPONENTS = buildBlockComponents({ compact: true, disableLinks: false });
const COMPACT_NOLINK_COMPONENTS = buildBlockComponents({ compact: true, disableLinks: true });
const DEFAULT_NOLINK_COMPONENTS = buildBlockComponents({ compact: false, disableLinks: true });

export function MarkdownRenderer({
  content,
  className,
  inline = false,
  compact = false,
  disableLinks = false,
}: MarkdownRendererProps) {
  if (inline) {
    return (
      <span className={className}>
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={REHYPE_PLUGINS}
          components={INLINE_COMPONENTS}
        >
          {content}
        </ReactMarkdown>
      </span>
    );
  }

  const components = compact
    ? disableLinks
      ? COMPACT_NOLINK_COMPONENTS
      : COMPACT_BLOCK_COMPONENTS
    : disableLinks
      ? DEFAULT_NOLINK_COMPONENTS
      : DEFAULT_BLOCK_COMPONENTS;

  const compactSpacing = compact
    ? "[&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p+p]:mt-2"
    : "";

  return (
    <div
      role="article"
      className={[compactSpacing, className].filter(Boolean).join(" ") || undefined}
    >
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        components={components}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
