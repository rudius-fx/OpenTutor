import type { KnowledgeGraphNode, KnowledgeGraphEdge } from "@/lib/api";

export const WIDTH = 800;
export const HEIGHT = 600;
export const REPULSION = 2400;
export const SPRING_K = 0.015;
export const SPRING_LEN = 95;
export const DAMPING = 0.82;
export const MAX_ITER = 140;

export interface SimNode extends KnowledgeGraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
  degree?: number;
}

export interface GraphBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  width: number;
  height: number;
}

export function buildFocusedGraph(
  nodes: KnowledgeGraphNode[],
  edges: KnowledgeGraphEdge[],
  focusTerms?: string[],
  maxNodes = 20,
): { nodes: KnowledgeGraphNode[]; edges: KnowledgeGraphEdge[] } {
  const normalizedTerms = (focusTerms ?? [])
    .map((term) => term.trim().toLowerCase())
    .filter((term) => term.length >= 2);
  if (normalizedTerms.length === 0) {
    return { nodes, edges };
  }

  const seedIds = new Set(
    nodes
      .filter((node) =>
        normalizedTerms.some((term) => node.label.toLowerCase().includes(term)),
      )
      .map((node) => node.id),
  );

  // If no direct matches, fall back to the full graph.
  if (seedIds.size === 0) {
    return { nodes, edges };
  }

  const included = new Set(seedIds);
  for (const edge of edges) {
    if (seedIds.has(edge.source) || seedIds.has(edge.target)) {
      included.add(edge.source);
      included.add(edge.target);
    }
  }

  let focusedNodes = nodes.filter((node) => included.has(node.id));
  let focusedEdges = edges.filter(
    (edge) => included.has(edge.source) && included.has(edge.target),
  );

  if (focusedNodes.length > maxNodes) {
    const prioritized = [...focusedNodes].sort((a, b) => {
      const aSeed = seedIds.has(a.id) ? 0 : 1;
      const bSeed = seedIds.has(b.id) ? 0 : 1;
      if (aSeed !== bSeed) return aSeed - bSeed;
      return a.mastery - b.mastery;
    });
    focusedNodes = prioritized.slice(0, maxNodes);
    const allowed = new Set(focusedNodes.map((node) => node.id));
    focusedEdges = focusedEdges.filter(
      (edge) => allowed.has(edge.source) && allowed.has(edge.target),
    );
  }

  return { nodes: focusedNodes, edges: focusedEdges };
}

export function runSimulationStep(
  nodes: SimNode[],
  edges: KnowledgeGraphEdge[],
  nodeMap: Map<string, number>,
): SimNode[] {
  const nextNodes = nodes.map((n) => ({ ...n }));
  const count = nextNodes.length;
  if (count === 0) return nextNodes;

  const cx = WIDTH / 2;
  const cy = HEIGHT / 2;
  const gravity = count > 40 ? 0.012 : 0.008;
  const minSep = 36;

  // 1. 节点间斥力 + 最小间距碰撞分离
  for (let i = 0; i < count; i++) {
    for (let j = i + 1; j < count; j++) {
      const dx = nextNodes[i].x - nextNodes[j].x;
      const dy = nextNodes[i].y - nextNodes[j].y;
      const distSq = dx * dx + dy * dy;
      const dist = Math.sqrt(distSq) || 0.5;
      const clampedDist = Math.max(dist, 18);
      const force = Math.min(REPULSION / (clampedDist * clampedDist), 12);
      const ux = dx / dist;
      const uy = dy / dist;
      let fx = ux * force;
      let fy = uy * force;

      if (dist < minSep) {
        const push = (minSep - dist) * 0.25;
        fx += ux * push;
        fy += uy * push;
      }

      nextNodes[i].vx += fx;
      nextNodes[i].vy += fy;
      nextNodes[j].vx -= fx;
      nextNodes[j].vy -= fy;
    }
  }

  // 2. 关系边弹簧引力
  for (const edge of edges) {
    const si = nodeMap.get(edge.source);
    const ti = nodeMap.get(edge.target);
    if (si === undefined || ti === undefined || si === ti) continue;
    const dx = nextNodes[ti].x - nextNodes[si].x;
    const dy = nextNodes[ti].y - nextNodes[si].y;
    const dist = Math.sqrt(dx * dx + dy * dy) || 1;
    const displacement = dist - SPRING_LEN;
    const fx = SPRING_K * displacement * (dx / dist);
    const fy = SPRING_K * displacement * (dy / dist);
    nextNodes[si].vx += fx;
    nextNodes[si].vy += fy;
    nextNodes[ti].vx -= fx;
    nextNodes[ti].vy -= fy;
  }

  // 3. 温和向心力 + 阻尼积分（不硬截断在 800x600，改由视图自动 fitView）
  for (const node of nextNodes) {
    node.vx += (cx - node.x) * gravity;
    node.vy += (cy - node.y) * gravity;
    node.vx *= DAMPING;
    node.vy *= DAMPING;
    // 限速防数值震荡
    const speed = Math.sqrt(node.vx * node.vx + node.vy * node.vy);
    if (speed > 28) {
      node.vx = (node.vx / speed) * 28;
      node.vy = (node.vy / speed) * 28;
    }
    node.x += node.vx;
    node.y += node.vy;
  }

  return nextNodes;
}

/**
 * 一次性预计算稳定的力导向布局（黄金角螺旋初始分布 + 多轮迭代），
 * 彻底避免节点卡在初始圆环上或实时动画抖动。
 */
export function computeStaticLayout(
  rawNodes: KnowledgeGraphNode[],
  edges: KnowledgeGraphEdge[],
  iterations = MAX_ITER,
): { nodes: SimNode[]; bounds: GraphBounds; degrees: Map<string, number> } {
  const degrees = new Map<string, number>();
  for (const node of rawNodes) {
    degrees.set(node.id, 0);
  }
  for (const edge of edges) {
    if (degrees.has(edge.source) && degrees.has(edge.target)) {
      degrees.set(edge.source, (degrees.get(edge.source) ?? 0) + 1);
      degrees.set(edge.target, (degrees.get(edge.target) ?? 0) + 1);
    }
  }

  // 按连接度降序排列，让高连接度核心概念居中展开
  const sorted = [...rawNodes].sort((a, b) => {
    const diff = (degrees.get(b.id) ?? 0) - (degrees.get(a.id) ?? 0);
    if (diff !== 0) return diff;
    return a.id.localeCompare(b.id);
  });

  const cx = WIDTH / 2;
  const cy = HEIGHT / 2;
  const goldenAngle = 2.399963229728653;
  const spacing = sorted.length > 40 ? 42 : 56;

  let simNodes: SimNode[] = sorted.map((node, index) => {
    const r = spacing * Math.sqrt(index + 1);
    const angle = index * goldenAngle;
    return {
      ...node,
      x: cx + r * Math.cos(angle),
      y: cy + r * Math.sin(angle),
      vx: 0,
      vy: 0,
      degree: degrees.get(node.id) ?? 0,
    };
  });

  const nodeMap = new Map<string, number>();
  simNodes.forEach((n, idx) => nodeMap.set(n.id, idx));

  const steps = simNodes.length <= 1 ? 0 : Math.min(iterations, simNodes.length > 80 ? 110 : 140);
  for (let i = 0; i < steps; i++) {
    simNodes = runSimulationStep(simNodes, edges, nodeMap);
  }

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const n of simNodes) {
    if (n.x < minX) minX = n.x;
    if (n.x > maxX) maxX = n.x;
    if (n.y < minY) minY = n.y;
    if (n.y > maxY) maxY = n.y;
  }
  if (!Number.isFinite(minX)) {
    minX = 0;
    maxX = WIDTH;
    minY = 0;
    maxY = HEIGHT;
  }

  const pad = 64;
  minX -= pad;
  maxX += pad;
  minY -= pad;
  maxY += pad;

  return {
    nodes: simNodes,
    bounds: {
      minX,
      maxX,
      minY,
      maxY,
      width: Math.max(100, maxX - minX),
      height: Math.max(100, maxY - minY),
    },
    degrees,
  };
}
