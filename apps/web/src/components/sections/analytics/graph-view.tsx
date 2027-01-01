"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Maximize2, ZoomIn, ZoomOut } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import {
  getKnowledgeGraph,
  type KnowledgeGraphEdge,
  type KnowledgeGraphNode,
} from "@/lib/api";
import { trackApiFailure } from "@/lib/error-telemetry";
import { Button } from "@/components/ui/button";
import {
  buildFocusedGraph,
  computeStaticLayout,
  WIDTH,
  HEIGHT,
  type GraphBounds,
  type SimNode,
} from "./graph-simulation";

interface GraphViewProps {
  courseId: string;
  focusTerms?: string[];
  maxNodes?: number;
  /** 可选节点白名单（例如按章节筛选），传入时仅渲染白名单内节点与边。 */
  allowedNodeIds?: Set<string> | null;
  selectedNodeId?: string | null;
  onSelectNodeId?: (id: string | null) => void;
}

interface ViewportTransform {
  x: number;
  y: number;
  scale: number;
}

function getNodeFill(node: SimNode): string {
  if (node.status === "not_started" || node.mastery <= 0.001) {
    return "#94a3b8"; // 未练习：浅灰蓝
  }
  if (node.mastery >= 0.8) {
    return "#10b981"; // 已掌握：翠绿
  }
  if (node.mastery >= 0.5) {
    return "#3b82f6"; // 巩固中：天蓝
  }
  return "#f59e0b"; // 薄弱：琥珀橙
}

function computeFitTransform(bounds: GraphBounds): ViewportTransform {
  const scaleX = WIDTH / bounds.width;
  const scaleY = HEIGHT / bounds.height;
  const scale = Math.max(0.25, Math.min(1.6, Math.min(scaleX, scaleY)));
  const cx = (bounds.minX + bounds.maxX) / 2;
  const cy = (bounds.minY + bounds.maxY) / 2;
  return {
    x: WIDTH / 2 - cx * scale,
    y: HEIGHT / 2 - cy * scale,
    scale,
  };
}

export function GraphView({
  courseId,
  focusTerms,
  maxNodes = 20,
  allowedNodeIds,
  selectedNodeId,
  onSelectNodeId,
}: GraphViewProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const [rawNodes, setRawNodes] = useState<KnowledgeGraphNode[]>([]);
  const [rawEdges, setRawEdges] = useState<KnowledgeGraphEdge[]>([]);
  const [selected, setSelected] = useState<SimNode | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const requestKey = `${courseId}:${reloadTick}`;
  const [resolvedKey, setResolvedKey] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{ key: string; message: string } | null>(null);

  const loading = resolvedKey !== requestKey;
  const error = errorState?.key === requestKey ? errorState.message : null;

  // 缩放与平移状态（按 layoutKey 自动复位，无需在 effect 中同步 setState）
  const [manualTransform, setManualTransform] = useState<{
    key: string;
    value: ViewportTransform;
  } | null>(null);
  const dragRef = useRef<{ active: boolean; startX: number; startY: number; origX: number; origY: number }>({
    active: false,
    startX: 0,
    startY: 0,
    origX: 0,
    origY: 0,
  });
  const svgRef = useRef<SVGSVGElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    getKnowledgeGraph(courseId)
      .then((data) => {
        if (cancelled) return;
        setRawNodes(data.nodes ?? []);
        setRawEdges(data.edges ?? []);
        setErrorState(null);
        setResolvedKey(requestKey);
      })
      .catch((err) => {
        if (!cancelled) {
          trackApiFailure("graph", err, {
            endpoint: `/progress/courses/${courseId}/knowledge-graph`,
            courseId,
          });
          setRawNodes([]);
          setRawEdges([]);
          setErrorState({
            key: requestKey,
            message: err instanceof Error ? err.message : tRef.current("graph.loadFailed"),
          });
          setResolvedKey(requestKey);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [courseId, requestKey]);

  // 过滤 + 预计算稳定力导向布局
  const { nodes, edges, bounds, hubIds } = useMemo(() => {
    let baseNodes = rawNodes;
    let baseEdges = rawEdges;
    if (allowedNodeIds) {
      baseNodes = rawNodes.filter((n) => allowedNodeIds.has(n.id));
      baseEdges = rawEdges.filter(
        (e) => allowedNodeIds.has(e.source) && allowedNodeIds.has(e.target),
      );
    }
    const focused = buildFocusedGraph(baseNodes, baseEdges, focusTerms, maxNodes);
    const layout = computeStaticLayout(focused.nodes, focused.edges);

    // 节点过多时，找出连接度最高的前 14 个核心枢纽节点用于默认展示标签
    const topHubs = new Set(
      [...layout.nodes]
        .sort((a, b) => (b.degree ?? 0) - (a.degree ?? 0))
        .slice(0, 14)
        .map((n) => n.id),
    );
    return {
      nodes: layout.nodes,
      edges: focused.edges,
      bounds: layout.bounds,
      hubIds: topHubs,
    };
  }, [rawNodes, rawEdges, allowedNodeIds, focusTerms, maxNodes]);

  const layoutKey = `${requestKey}:${nodes.length}:${Math.round(bounds.minX)}:${Math.round(bounds.maxX)}`;
  const defaultTransform = useMemo(() => computeFitTransform(bounds), [bounds]);
  const transform =
    manualTransform?.key === layoutKey ? manualTransform.value : defaultTransform;

  const updateTransform = useCallback(
    (updater: (prev: ViewportTransform) => ViewportTransform) => {
      setManualTransform((prev) => {
        const base = prev?.key === layoutKey ? prev.value : defaultTransform;
        return { key: layoutKey, value: updater(base) };
      });
    },
    [layoutKey, defaultTransform],
  );

  const activeSelectedId = selectedNodeId !== undefined ? selectedNodeId : (selected?.id ?? null);
  const focusId = hoveredId ?? activeSelectedId;

  // 计算当前聚焦节点的 1-hop 邻接集合
  const neighborIds = useMemo(() => {
    if (!focusId) return null;
    const set = new Set<string>([focusId]);
    for (const edge of edges) {
      if (edge.source === focusId) set.add(edge.target);
      if (edge.target === focusId) set.add(edge.source);
    }
    return set;
  }, [edges, focusId]);

  const handleNodeClick = useCallback(
    (node: SimNode) => {
      const next = activeSelectedId === node.id ? null : node;
      setSelected(next);
      onSelectNodeId?.(next?.id ?? null);
    },
    [activeSelectedId, onSelectNodeId],
  );

  const zoomBy = useCallback(
    (factor: number) => {
      updateTransform((prev) => {
        const nextScale = Math.max(0.2, Math.min(4.0, prev.scale * factor));
        const ratio = nextScale / prev.scale;
        return {
          scale: nextScale,
          x: WIDTH / 2 - (WIDTH / 2 - prev.x) * ratio,
          y: HEIGHT / 2 - (HEIGHT / 2 - prev.y) * ratio,
        };
      });
    },
    [updateTransform],
  );

  const resetView = useCallback(() => {
    setManualTransform(null);
  }, []);

  // 在原生 SVG 元素上注册 { passive: false } 的 wheel 监听，避免 React 被动事件下 preventDefault 失效
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || loading || error || nodes.length === 0) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      const rect = svg.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / Math.max(rect.width, 1)) * WIDTH;
      const py = ((e.clientY - rect.top) / Math.max(rect.height, 1)) * HEIGHT;
      updateTransform((prev) => {
        const nextScale = Math.max(0.2, Math.min(4.0, prev.scale * factor));
        const ratio = nextScale / prev.scale;
        return {
          scale: nextScale,
          x: px - (px - prev.x) * ratio,
          y: py - (py - prev.y) * ratio,
        };
      });
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      svg.removeEventListener("wheel", onWheel);
    };
  }, [error, loading, nodes.length, updateTransform]);

  const handlePointerDown = useCallback((e: React.PointerEvent<SVGSVGElement>) => {
    // 仅拖拽空白画布（忽略点击节点圆球）
    if ((e.target as HTMLElement)?.closest?.("[data-graph-node]")) return;
    dragRef.current = {
      active: true,
      startX: e.clientX,
      startY: e.clientY,
      origX: transform.x,
      origY: transform.y,
    };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  }, [transform.x, transform.y]);

  const handlePointerMove = useCallback(
    (e: React.PointerEvent<SVGSVGElement>) => {
      if (!dragRef.current.active) return;
      const svg = svgRef.current;
      const rect = svg?.getBoundingClientRect();
      const scaleFactorX = rect && rect.width > 0 ? WIDTH / rect.width : 1;
      const scaleFactorY = rect && rect.height > 0 ? HEIGHT / rect.height : 1;
      const dx = (e.clientX - dragRef.current.startX) * scaleFactorX;
      const dy = (e.clientY - dragRef.current.startY) * scaleFactorY;
      updateTransform((prev) => ({
        ...prev,
        x: dragRef.current.origX + dx,
        y: dragRef.current.origY + dy,
      }));
    },
    [updateTransform],
  );

  const handlePointerUp = useCallback((e: React.PointerEvent<SVGSVGElement>) => {
    if (dragRef.current.active) {
      dragRef.current.active = false;
      e.currentTarget.releasePointerCapture?.(e.pointerId);
    }
  }, []);

  if (loading) {
    return (
      <div
        className="flex-1 flex items-center justify-center p-8"
        data-testid="graph-panel"
      >
        <p className="text-xs text-muted-foreground">{t("graph.loading")}</p>
      </div>
    );
  }

  if (error) {
    return (
      <div
        className="flex-1 flex flex-col items-center justify-center p-8 text-center gap-3"
        data-testid="graph-panel"
      >
        <h3 className="text-sm font-medium">{t("graph.loadFailed")}</h3>
        <p className="text-xs text-muted-foreground max-w-xs">{error}</p>
        <Button variant="outline" size="sm" onClick={() => setReloadTick((value) => value + 1)}>
          {t("graph.retry")}
        </Button>
      </div>
    );
  }

  if (nodes.length === 0) {
    return (
      <div
        className="flex-1 flex flex-col items-center justify-center p-8 text-center"
        data-testid="graph-panel"
      >
        <h3 className="text-sm font-medium mb-1">{t("course.graph")}</h3>
        <p className="text-xs text-muted-foreground max-w-xs">
          {t("graph.emptyHint")}
        </p>
      </div>
    );
  }

  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const showAllLabels = nodes.length <= 28 || transform.scale >= 1.35;

  return (
    <div
      role="region"
      aria-label={t("a11y.knowledgeGraph")}
      className="relative flex-1 flex flex-col overflow-hidden select-none"
      data-testid="graph-panel"
    >
      {/* 右上角缩放与复位工具条 */}
      <div className="absolute top-3 right-3 z-10 flex items-center gap-1 rounded-xl border border-border/80 bg-card/90 p-1 shadow-sm backdrop-blur-sm">
        <button
          type="button"
          onClick={() => zoomBy(1.25)}
          aria-label={t("graph.zoomIn")}
          title={t("graph.zoomIn")}
          className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
        >
          <ZoomIn className="size-3.5" />
        </button>
        <button
          type="button"
          onClick={() => zoomBy(1 / 1.25)}
          aria-label={t("graph.zoomOut")}
          title={t("graph.zoomOut")}
          className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
        >
          <ZoomOut className="size-3.5" />
        </button>
        <button
          type="button"
          onClick={resetView}
          aria-label={t("graph.resetView")}
          title={t("graph.resetView")}
          className="rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
        >
          <Maximize2 className="size-3.5" />
        </button>
      </div>

      {/* 左下角颜色图例与缩放提示 */}
      <div className="absolute bottom-3 left-3 z-10 flex flex-wrap items-center gap-3 rounded-xl border border-border/70 bg-card/85 px-3 py-1.5 text-[11px] text-muted-foreground backdrop-blur-sm pointer-events-none">
        <span className="inline-flex items-center gap-1">
          <span className="size-2 rounded-full bg-[#94a3b8]" />
          {t("graph.legend.notStarted")}
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="size-2 rounded-full bg-[#f59e0b]" />
          {t("graph.legend.weak")}
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="size-2 rounded-full bg-[#3b82f6]" />
          {t("graph.legend.learning")}
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="size-2 rounded-full bg-[#10b981]" />
          {t("graph.legend.mastered")}
        </span>
        <span className="hidden sm:inline opacity-75">· {t("graph.panZoomHint")}</span>
      </div>

      <svg
        ref={svgRef}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        className="w-full h-full min-h-0 bg-background cursor-grab active:cursor-grabbing"
        role="img"
        aria-label={t("a11y.knowledgeGraph")}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        <g transform={`translate(${transform.x}, ${transform.y}) scale(${transform.scale})`}>
          {edges.map((edge, idx) => {
            const source = nodeById.get(edge.source);
            const target = nodeById.get(edge.target);
            if (!source || !target) return null;
            const isHighlighted =
              focusId != null && (edge.source === focusId || edge.target === focusId);
            const dimmed = focusId != null && !isHighlighted;
            return (
              <line
                key={`${edge.source}-${edge.target}-${idx}`}
                x1={source.x}
                y1={source.y}
                x2={target.x}
                y2={target.y}
                stroke={isHighlighted ? "#6366f1" : "var(--border, #cbd5e1)"}
                strokeWidth={isHighlighted ? 2 / Math.sqrt(transform.scale) : 1.1 / Math.sqrt(transform.scale)}
                strokeOpacity={dimmed ? 0.12 : isHighlighted ? 0.85 : 0.45}
              />
            );
          })}

          {nodes.map((node) => {
            const isSelected = activeSelectedId === node.id;
            const isHovered = hoveredId === node.id;
            const inFocus = !neighborIds || neighborIds.has(node.id);
            const radius = Math.max(
              7,
              Math.min(16, 7 + Math.sqrt((node.degree ?? 0) + 1) * 2.2),
            );
            const showLabel =
              showAllLabels ||
              isSelected ||
              isHovered ||
              (neighborIds != null && neighborIds.has(node.id)) ||
              (focusId == null && hubIds.has(node.id));
            const fontSize = Math.max(9, Math.min(13, 11 / Math.sqrt(transform.scale)));

            return (
              <g
                key={node.id}
                data-graph-node="true"
                onClick={() => handleNodeClick(node)}
                onMouseEnter={() => setHoveredId(node.id)}
                onMouseLeave={() => setHoveredId((prev) => (prev === node.id ? null : prev))}
                className="cursor-pointer"
                opacity={inFocus ? 1 : 0.18}
              >
                <circle
                  cx={node.x}
                  cy={node.y}
                  r={isSelected || isHovered ? radius + 2.5 : radius}
                  fill={getNodeFill(node)}
                  stroke={isSelected ? "#4f46e5" : isHovered ? "#6366f1" : "var(--background, #fff)"}
                  strokeWidth={isSelected ? 3 : 1.5}
                />
                {showLabel && (
                  <text
                    x={node.x}
                    y={node.y + radius + fontSize + 2}
                    textAnchor="middle"
                    fontSize={fontSize}
                    fontWeight={isSelected || isHovered ? 600 : 400}
                    fill="var(--foreground, #1e293b)"
                    paintOrder="stroke"
                    stroke="var(--background, #ffffff)"
                    strokeWidth={3}
                    strokeLinejoin="round"
                  >
                    {node.label.length > 16 && !isSelected && !isHovered
                      ? `${node.label.slice(0, 15)}…`
                      : node.label}
                  </text>
                )}
              </g>
            );
          })}
        </g>
      </svg>

      {!onSelectNodeId && selected ? (
        <div className="absolute bottom-14 left-4 bg-card rounded-2xl card-shadow p-3.5 max-w-xs border border-border">
          <h4 className="text-sm font-semibold mb-1">{selected.label}</h4>
          <p className="text-xs text-muted-foreground">
            {t("graph.nodeSummary")
              .replace("{mastery}", String(Math.round(selected.mastery * 100)))
              .replace("{level}", String(selected.level))
              .replace("{status}", String(selected.status))}
          </p>
        </div>
      ) : null}
    </div>
  );
}
