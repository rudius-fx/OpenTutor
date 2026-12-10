import type { BlockType, BlockSize } from "./types";

export interface BlockComponentProps {
  courseId: string;
  blockId: string;
  config: Record<string, unknown>;
  aiActionsEnabled: boolean;
}

export interface BlockRegistryEntry {
  type: BlockType;
  label: string;
  labelZh: string;
  icon: string;
  description: string;
  defaultSize: BlockSize;
  defaultConfig: Record<string, unknown>;
}

/**
 * The block's title in the current locale.
 *
 * Every block carries both names, but until now nothing read `labelZh`, so the
 * workspace showed "Chapters" / "Notes" in a Chinese UI. Use this everywhere a
 * block name is rendered instead of touching `entry.label` directly.
 */
export function blockLabel(entry: BlockRegistryEntry, locale: string): string {
  return locale === "zh" && entry.labelZh ? entry.labelZh : entry.label;
}

const entry = (
  type: BlockType,
  label: string,
  labelZh: string,
  icon: string,
  description: string,
  defaultSize: BlockSize,
  defaultConfig: Record<string, unknown>,
): BlockRegistryEntry => ({
  type,
  label,
  labelZh,
  icon,
  description,
  defaultSize,
  defaultConfig,
});

/**
 * 纯静态块元数据注册表（零 React 组件依赖，避免与 store/components 形成循环引用）。
 * 组件懒加载映射位于 `@/components/blocks/block-components`。
 */
export const BLOCK_REGISTRY: Record<BlockType, BlockRegistryEntry> = {
  chapter_list: entry(
    "chapter_list", "Chapters", "章节目录", "BookOpen",
    "Course content outline",
    "full", {},
  ),
  notes: entry(
    "notes", "Notes", "笔记", "FileText",
    "AI-generated study notes",
    "large", {},
  ),
  quiz: entry(
    "quiz", "Quiz", "测验", "CircleHelp",
    "Practice questions and quizzes",
    "medium", { difficulty: "adaptive" },
  ),
  flashcards: entry(
    "flashcards", "Flashcards", "闪卡", "Layers",
    "Spaced repetition flashcards",
    "medium", {},
  ),
  progress: entry(
    "progress", "Progress", "学习进度", "BarChart3",
    "Mastery and completion stats",
    "small", {},
  ),
  knowledge_graph: entry(
    "knowledge_graph", "Knowledge Graph", "知识图谱", "GitBranch",
    "LOOM concept relationship map",
    "medium", {},
  ),
  review: entry(
    "review", "Review", "复习", "RotateCcw",
    "LECTOR-driven spaced review",
    "medium", {},
  ),
  plan: entry(
    "plan", "Study Plan", "学习计划", "CalendarDays",
    "Goals, tasks, and deadlines",
    "medium", {},
  ),
  wrong_answers: entry(
    "wrong_answers", "Weak Spots", "薄弱点", "AlertTriangle",
    "Error patterns and misconceptions",
    "medium", {},
  ),
  forecast: entry(
    "forecast", "Forecast", "预测", "TrendingUp",
    "Learning trajectory forecast",
    "small", {},
  ),
  agent_insight: entry(
    "agent_insight", "Agent Insight", "助手洞察", "Sparkles",
    "Proactive suggestions from your AI tutor",
    "full", {},
  ),
  summary: entry(
    "summary", "Daily Digest", "学习摘要", "Newspaper",
    "Today's learning snapshot: mastery, quiz accuracy, review due",
    "small", {},
  ),
};

/** Block types available for user to add manually (excludes agent_insight) */
export const USER_ADDABLE_BLOCKS: BlockType[] = [
  "notes", "quiz", "flashcards", "review", "plan",
  "knowledge_graph", "progress", "wrong_answers", "forecast", "summary",
];
