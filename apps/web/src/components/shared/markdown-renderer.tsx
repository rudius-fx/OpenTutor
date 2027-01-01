"use client";

import { memo, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import { buildMermaidFallbackText, stabilizeMermaidCode } from "@/lib/markdown/mermaid";
import "katex/dist/katex.min.css";

type MermaidInstance = typeof import("mermaid")["default"];
type DomPurifyInstance = typeof import("dompurify")["default"];
type MermaidBundle = { mermaid: MermaidInstance; domPurify: DomPurifyInstance };

// 模块级插件常量，避免每次渲染重建 unified 管线；strict: false 降低非严格符号告警噪音
const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS: Parameters<typeof ReactMarkdown>[0]["rehypePlugins"] = [
  [rehypeKatex, { strict: false }],
];

// 仅限 display mode 且无法等价内联改写的环境/命令
const DISPLAY_ONLY_UNINLINABLE_RE =
  /\\begin\{(?:alignat\*?|CD|darray|dcases|drcases)\}|\\tag\*?\s*\{/;

function hasEvenPrecedingBackslashes(text: string, index: number): boolean {
  let count = 0;
  let pos = index - 1;
  while (pos >= 0 && text[pos] === "\\") {
    count += 1;
    pos -= 1;
  }
  return count % 2 === 0;
}

function findEscapedDelimiter(text: string, from: number, closeChar: ")" | "]"): number {
  let i = from;
  while (i < text.length - 1) {
    if (text[i] === "\\" && text[i + 1] === closeChar && hasEvenPrecedingBackslashes(text, i)) {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findUnescapedDoubleDollar(text: string, from: number): number {
  let i = from;
  while (i < text.length - 1) {
    if (text[i] === "$" && text[i + 1] === "$" && hasEvenPrecedingBackslashes(text, i)) {
      return i;
    }
    i += 1;
  }
  return -1;
}

function findUnescapedSingleDollar(text: string, from: number): number {
  let i = from;
  while (i < text.length) {
    if (text[i] === "\n" && text[i + 1] === "\n") {
      return -1;
    }
    if (text[i] === "$" && hasEvenPrecedingBackslashes(text, i)) {
      if (text[i + 1] === "$") {
        i += 2;
        continue;
      }
      return i;
    }
    i += 1;
  }
  return -1;
}

function formatBlockMath(inner: string, outPrefix: string): string {
  const trimmed = inner.trim();
  const leading = outPrefix.length === 0 || outPrefix.endsWith("\n") ? "" : "\n";
  return `${leading}$$\n${trimmed}\n$$\n`;
}

function formatInlineSafeDisplayMath(inner: string, outPrefix: string): string {
  let body = inner.trim();
  if (!body) return "";
  // 将常见可等价内联的 display-only 环境改写为行内兼容形式
  body = body
    .replace(/\\begin\{align\*?\}/g, "\\begin{aligned}")
    .replace(/\\end\{align\*?\}/g, "\\end{aligned}")
    .replace(/\\begin\{gather\*?\}/g, "\\begin{gathered}")
    .replace(/\\end\{gather\*?\}/g, "\\end{gathered}")
    .replace(/\\begin\{equation\*?\}/g, "")
    .replace(/\\end\{equation\*?\}/g, "")
    .trim();

  if (DISPLAY_ONLY_UNINLINABLE_RE.test(body)) {
    return formatBlockMath(body, outPrefix);
  }
  const collapsed = body.replace(/\r?\n/g, " ").replace(/\s{2,}/g, " ").trim();
  return `$${collapsed}$`;
}

/**
 * 单遍词法扫描数学定界符归一化：
 * 1. 原样保护不定长 fenced code block 与多反引号行内代码；
 * 2. 原样保护已有 `$...$` / `$$...$$`（避免 `\\[6pt]` 被误当成 `\[` 开头）；
 * 3. 在非代码/非已有数学区将 `\(...\)` / `\[...\]` 规范化为 `remark-math@6` 支持的定界符；
 * 4. 在 `inline=true` 下将块级公式安全改写/折叠，避免撑破按钮或 `line-clamp` 紧凑行。
 */
export function normalizeMathDelimiters(content: string, inline = false): string {
  if (!content) return content;
  if (
    !content.includes("\\(") &&
    !content.includes("\\[") &&
    !(inline && content.includes("$$"))
  ) {
    return content;
  }

  let out = "";
  let i = 0;
  const len = content.length;

  while (i < len) {
    // 1. 不定长 fenced code block（行首 0-3 空格后接 3+ 个 ` 或 ~）
    if (i === 0 || content[i - 1] === "\n") {
      const fenceMatch = /^([ \t]{0,3})(`{3,}|~{3,})/.exec(content.slice(i));
      if (fenceMatch) {
        const fenceChar = fenceMatch[2][0];
        const fenceLen = fenceMatch[2].length;
        const firstLineEnd = content.indexOf("\n", i);
        if (firstLineEnd === -1) {
          out += content.slice(i);
          break;
        }
        let scan = firstLineEnd + 1;
        let closeEnd = len;
        const closeRe = new RegExp(`^[ \\t]{0,3}${fenceChar}{${fenceLen},}[ \\t]*$`);
        while (scan < len) {
          const nextNl = content.indexOf("\n", scan);
          const lineEnd = nextNl === -1 ? len : nextNl;
          const line = content.slice(scan, lineEnd).replace(/\r$/, "");
          if (closeRe.test(line)) {
            closeEnd = nextNl === -1 ? len : nextNl + 1;
            break;
          }
          scan = nextNl === -1 ? len : nextNl + 1;
        }
        out += content.slice(i, closeEnd);
        i = closeEnd;
        continue;
      }
    }

    const ch = content[i];

    // 2. 多反引号行内代码
    if (ch === "`") {
      let tickCount = 1;
      while (i + tickCount < len && content[i + tickCount] === "`") {
        tickCount += 1;
      }
      const closer = "`".repeat(tickCount);
      const closeIdx = content.indexOf(closer, i + tickCount);
      if (closeIdx !== -1) {
        out += content.slice(i, closeIdx + tickCount);
        i = closeIdx + tickCount;
        continue;
      }
      out += closer;
      i += tickCount;
      continue;
    }

    // 3. 已有 $$...$$ 块级数学
    if (ch === "$" && content[i + 1] === "$" && hasEvenPrecedingBackslashes(content, i)) {
      const closeIdx = findUnescapedDoubleDollar(content, i + 2);
      if (closeIdx !== -1) {
        const inner = content.slice(i + 2, closeIdx);
        out += inline
          ? formatInlineSafeDisplayMath(inner, out)
          : content.slice(i, closeIdx + 2);
        i = closeIdx + 2;
        continue;
      }
      out += "$$";
      i += 2;
      continue;
    }

    // 4. 已有 $...$ 行内数学（未闭合时安全回退，避免吞掉后文公式）
    if (ch === "$" && hasEvenPrecedingBackslashes(content, i)) {
      const closeIdx = findUnescapedSingleDollar(content, i + 1);
      if (closeIdx !== -1 && closeIdx > i + 1) {
        out += content.slice(i, closeIdx + 1);
        i = closeIdx + 1;
        continue;
      }
      out += "$";
      i += 1;
      continue;
    }

    // 5. 正文中的 \[...\] 与 \(...\)（校验前置偶数个反斜杠）
    if (ch === "\\" && hasEvenPrecedingBackslashes(content, i)) {
      const nextCh = content[i + 1];
      if (nextCh === "[") {
        const closeIdx = findEscapedDelimiter(content, i + 2, "]");
        if (closeIdx !== -1) {
          const inner = content.slice(i + 2, closeIdx);
          out += inline
            ? formatInlineSafeDisplayMath(inner, out)
            : formatBlockMath(inner, out);
          i = closeIdx + 2;
          continue;
        }
      } else if (nextCh === "(") {
        const closeIdx = findEscapedDelimiter(content, i + 2, ")");
        if (closeIdx !== -1) {
          const inner = content.slice(i + 2, closeIdx).trim();
          out += `$${inner}$`;
          i = closeIdx + 2;
          continue;
        }
      }
    }

    out += ch;
    i += 1;
  }

  return out;
}

let mermaidLoader: Promise<MermaidBundle> | null = null;

function getMermaid(): Promise<MermaidBundle> {
  if (!mermaidLoader) {
    mermaidLoader = Promise.all([import("mermaid"), import("dompurify")]).then(
      ([{ default: mermaid }, { default: domPurify }]) => {
        mermaid.initialize({
          startOnLoad: false,
          theme: "default",
          suppressErrorRendering: true,
        });
        return { mermaid, domPurify };
      },
    );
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
        const { mermaid, domPurify } = await getMermaid();
        const preparedCode = stabilizeMermaidCode(code);
        const renderId = renderIdRef.current ?? createMermaidRenderId();
        renderIdRef.current = renderId;
        const { svg } = await mermaid.render(renderId, preparedCode);
        if (!cancelled) {
          setSvgMarkup(domPurify.sanitize(svg));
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
    div({ children, className: divClassName, node: _node, ...props }) {
      void _node;
      return (
        <span
          className={["inline", divClassName].filter(Boolean).join(" ")}
          {...props}
        >
          {children}
        </span>
      );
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
      return (
        <p className="whitespace-pre-line break-words leading-relaxed">{children}</p>
      );
    },
    h1({ children }) {
      return (
        <h1 className={`${compact ? "mt-2.5 mb-1 text-sm" : "mt-3.5 mb-1.5 text-base"} font-semibold text-foreground`}>
          {children}
        </h1>
      );
    },
    h2({ children }) {
      return (
        <h2 className={`${compact ? "mt-2 mb-1 text-[13px]" : "mt-3 mb-1.5 text-[15px]"} font-semibold text-foreground`}>
          {children}
        </h2>
      );
    },
    h3({ children }) {
      return (
        <h3 className={`${compact ? "mt-2 mb-0.5 text-xs" : "mt-2.5 mb-1 text-sm"} font-semibold text-foreground`}>
          {children}
        </h3>
      );
    },
    h4({ children }) {
      return (
        <h4 className={`${compact ? "mt-1.5 mb-0.5 text-xs" : "mt-2 mb-1 text-sm"} font-medium text-foreground`}>
          {children}
        </h4>
      );
    },
    blockquote({ children }) {
      return (
        <blockquote
          className={`${compact ? "my-1.5 pl-3 py-0.5" : "my-2.5 pl-3.5 py-1"} border-l-2 border-brand/40 bg-muted/25 rounded-r-lg text-muted-foreground`}
        >
          {children}
        </blockquote>
      );
    },
    hr() {
      return <hr className="my-3 border-border/60" />;
    },
    li({ children }) {
      return <li className="whitespace-pre-line break-words leading-relaxed">{children}</li>;
    },
    strong({ children }) {
      return <strong className="font-semibold text-foreground">{children}</strong>;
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

export const MarkdownRenderer = memo(function MarkdownRenderer({
  content,
  className,
  inline = false,
  compact = false,
  disableLinks = false,
}: MarkdownRendererProps) {
  const normalizedContent = useMemo(
    () => normalizeMathDelimiters(content, inline),
    [content, inline],
  );

  if (inline) {
    return (
      <span
        className={[
          "[&_.katex-display]:inline-block [&_.katex-display]:my-0",
          className,
        ]
          .filter(Boolean)
          .join(" ")}
      >
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={REHYPE_PLUGINS}
          components={INLINE_COMPONENTS}
        >
          {normalizedContent}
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

  const blockSpacing = compact
    ? "[&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p+p]:mt-2 [&_.katex-display]:overflow-x-auto [&_.katex-display]:py-1"
    : "[&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_p+p]:mt-2.5 [&_.katex-display]:overflow-x-auto [&_.katex-display]:py-1";

  return (
    <div
      role="article"
      className={[blockSpacing, className].filter(Boolean).join(" ") || undefined}
    >
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
        components={components}
      >
        {normalizedContent}
      </ReactMarkdown>
    </div>
  );
});
