/**
 * 工作区块组件懒加载映射表。
 *
 * 与 `@/lib/block-system/registry` 的纯元数据分离，彻底切断
 * `lib/block-system -> components/blocks -> sections -> store -> lib/block-system` 的循环依赖。
 */

import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import type { BlockComponentProps } from "@/lib/block-system/registry";
import type { BlockType } from "@/lib/block-system/types";

export const BLOCK_COMPONENTS: Record<
  BlockType,
  LazyExoticComponent<ComponentType<BlockComponentProps>>
> = {
  chapter_list: lazy(() => import("./blocks/chapter-list-block")),
  notes: lazy(() => import("./blocks/notes-block")),
  quiz: lazy(() => import("./blocks/quiz-block")),
  flashcards: lazy(() => import("./blocks/flashcards-block")),
  progress: lazy(() => import("./blocks/progress-block")),
  knowledge_graph: lazy(() => import("./blocks/knowledge-graph-block")),
  review: lazy(() => import("./blocks/review-block")),
  plan: lazy(() => import("./blocks/plan-block")),
  wrong_answers: lazy(() => import("./blocks/wrong-answers-block")),
  forecast: lazy(() => import("./blocks/forecast-block")),
  agent_insight: lazy(() => import("./blocks/agent-insight-block")),
  summary: lazy(() => import("./blocks/summary-block")),
};
