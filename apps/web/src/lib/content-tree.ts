import type { ContentNode } from "@/lib/api";

export function findFirstContentNode(nodes: ContentNode[]): ContentNode | null {
  for (const node of nodes) {
    if (node.content?.trim()) return node;
    const child = findFirstContentNode(node.children ?? []);
    if (child) return child;
  }
  return null;
}

export function findNodeById(nodes: ContentNode[], nodeId: string | null): ContentNode | null {
  if (!nodeId) return null;
  for (const node of nodes) {
    if (node.id === nodeId) return node;
    const child = findNodeById(node.children ?? [], nodeId);
    if (child) return child;
  }
  return null;
}

export function collectContentNodes(nodes: ContentNode[]): ContentNode[] {
  const result: ContentNode[] = [];
  for (const node of nodes) {
    if (node.content?.trim()) result.push(node);
    if (node.children?.length) {
      result.push(...collectContentNodes(node.children));
    }
  }
  return result;
}

export function findPathToNode(nodes: ContentNode[], nodeId: string): ContentNode[] {
  const walk = (items: ContentNode[], trail: ContentNode[]): ContentNode[] | null => {
    for (const item of items) {
      const nextTrail = [...trail, item];
      if (item.id === nodeId) return nextTrail;
      if (item.children?.length) {
        const found = walk(item.children, nextTrail);
        if (found) return found;
      }
    }
    return null;
  };

  return walk(nodes, []) ?? [];
}

function collectTitles(node: ContentNode): string[] {
  const titles: string[] = [node.title];
  for (const child of node.children ?? []) {
    titles.push(...collectTitles(child));
  }
  return titles;
}

export function buildFocusTerms(node: ContentNode): string[] {
  const tokens = collectTitles(node)
    .flatMap((title) =>
      title
        .toLowerCase()
        .split(/[^a-z0-9\u4e00-\u9fa5]+/)
        .map((part) => part.trim())
        .filter((part) => part.length >= 2),
    )
    .filter((token, idx, arr) => arr.indexOf(token) === idx);

  return tokens.slice(0, 12);
}

export interface FlatChapterOption {
  id: string;
  label: string;
}

export interface FlatChapterDepthItem {
  id: string;
  title: string;
  depth: number;
}

/** 扁平化课程目录树为带缩进前缀的下拉选项列表。 */
export function flattenChapters(
  nodes: ContentNode[],
  depth = 0,
): FlatChapterOption[] {
  const out: FlatChapterOption[] = [];
  for (const node of nodes) {
    out.push({ id: node.id, label: `${"— ".repeat(depth)}${node.title}` });
    if (node.children?.length) {
      out.push(...flattenChapters(node.children, depth + 1));
    }
  }
  return out;
}

/** 扁平化课程目录树并保留原始标题与嵌套深度（供组卷工作台等复用）。 */
export function flattenContentTreeWithDepth(
  nodes: ContentNode[],
  depth = 0,
): FlatChapterDepthItem[] {
  const out: FlatChapterDepthItem[] = [];
  for (const node of nodes) {
    out.push({ id: node.id, title: node.title, depth });
    if (node.children?.length) {
      out.push(...flattenContentTreeWithDepth(node.children, depth + 1));
    }
  }
  return out;
}
