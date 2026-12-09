"use client";

import Link from "next/link";
import { ArrowDownToLine, CornerLeftUp, FileText, FolderTree } from "lucide-react";
import type { ContentNode } from "@/lib/api";

export interface TocHeading {
  id: string;
  text: string;
  level: number;
}

interface UnitSidebarTocProps {
  courseId: string;
  node: ContentNode;
  parentNode: ContentNode | null;
  orderedSiblings: ContentNode[];
  headings: TocHeading[];
  onJumpToElement: (elementId: string) => void;
  t: (key: string) => string;
}

export function UnitSidebarToc({
  courseId,
  node,
  parentNode,
  orderedSiblings,
  headings,
  onJumpToElement,
  t,
}: UnitSidebarTocProps) {
  const hasChildren = Boolean(node.children && node.children.length > 0);

  return (
    <aside
      aria-label={t("unit.toc.ariaLabel")}
      data-testid="unit-sidebar-toc"
      className="rounded-2xl bg-card card-shadow border border-border/60 flex flex-col min-h-0 lg:h-full overflow-hidden"
    >
      <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin p-3 space-y-4">
        {/* Top half: Subsections (for parent) or Siblings (for leaf) */}
        <div className="space-y-1.5">
          <div className="flex items-center gap-1.5 px-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            <FolderTree className="size-3.5 shrink-0" />
            <span>{hasChildren ? t("unit.subsections") : t("unit.toc.siblings")}</span>
          </div>

          {parentNode ? (
            <Link
              href={`/course/${courseId}/unit/${parentNode.id}`}
              className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground transition-colors"
            >
              <CornerLeftUp className="size-3.5 shrink-0" />
              <span className="truncate">{parentNode.title}</span>
            </Link>
          ) : null}

          {hasChildren ? (
            <div className="space-y-0.5">
              {node.children!.map((child) => (
                <div
                  key={child.id}
                  className="group flex items-center gap-1 rounded-lg hover:bg-muted/60 transition-colors"
                >
                  <Link
                    href={`/course/${courseId}/unit/${child.id}`}
                    className="flex-1 min-w-0 px-2 py-1.5 text-xs text-foreground/90 hover:text-brand truncate"
                    title={child.title}
                  >
                    {child.title}
                  </Link>
                  <button
                    type="button"
                    onClick={() => onJumpToElement(`unit-node-${child.id}`)}
                    title={t("unit.toc.scrollHere")}
                    aria-label={`${t("unit.toc.scrollHere")}: ${child.title}`}
                    className="p-1.5 text-muted-foreground hover:text-foreground opacity-60 group-hover:opacity-100 shrink-0"
                  >
                    <ArrowDownToLine className="size-3" />
                  </button>
                </div>
              ))}
            </div>
          ) : orderedSiblings.length > 0 ? (
            <div className="space-y-0.5">
              {orderedSiblings.map((sibling) => {
                const isCurrent = sibling.id === node.id;
                return (
                  <Link
                    key={sibling.id}
                    href={`/course/${courseId}/unit/${sibling.id}`}
                    aria-current={isCurrent ? "page" : undefined}
                    className={`block rounded-lg px-2 py-1.5 text-xs truncate transition-colors ${
                      isCurrent
                        ? "bg-brand-muted text-brand font-medium"
                        : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                    }`}
                    title={sibling.title}
                  >
                    {sibling.title}
                  </Link>
                );
              })}
            </div>
          ) : (
            <p className="px-2 text-xs text-muted-foreground">{t("unit.noSiblings")}</p>
          )}
        </div>

        {/* Bottom half: In-page Markdown headings */}
        {headings.length > 0 ? (
          <div className="space-y-1.5 pt-3 border-t border-border/60">
            <div className="flex items-center gap-1.5 px-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              <FileText className="size-3.5 shrink-0" />
              <span>{t("unit.toc.inPage")}</span>
            </div>
            <div className="space-y-0.5">
              {headings.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  onClick={() => onJumpToElement(h.id)}
                  style={{ paddingLeft: `${8 + Math.max(0, h.level - 2) * 10}px` }}
                  className="w-full text-left rounded-lg py-1 pr-2 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground truncate transition-colors"
                  title={h.text}
                >
                  {h.text}
                </button>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </aside>
  );
}
