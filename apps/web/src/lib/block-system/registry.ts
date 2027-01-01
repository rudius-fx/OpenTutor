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
  descriptionZh: string;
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

export function blockDescription(entry: BlockRegistryEntry, locale: string): string {
  return locale === "zh" && entry.descriptionZh ? entry.descriptionZh : entry.description;
}

const entry = (
  type: BlockType,
  label: string,
  labelZh: string,
  icon: string,
  description: string,
  descriptionZh: string,
  defaultSize: BlockSize,
  defaultConfig: Record<string, unknown>,
): BlockRegistryEntry => ({
  type,
  label,
  labelZh,
  icon,
  description,
  descriptionZh,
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
    "Course content outline", "课程内容大纲与章节结构",
    "full", {},
  ),
  notes: entry(
    "notes", "Notes", "笔记", "FileText",
    "AI-generated study notes", "AI 生成的课程学习笔记",
    "large", {},
  ),
  quiz: entry(
    "quiz", "Quiz", "测验", "CircleHelp",
    "Practice questions and quizzes", "练习题与自适应测验",
    "medium", { difficulty: "adaptive" },
  ),
  flashcards: entry(
    "flashcards", "Flashcards", "闪卡", "Layers",
    "Spaced repetition flashcards", "间隔重复记忆闪卡",
    "medium", {},
  ),
  progress: entry(
    "progress", "Progress", "学习进度", "BarChart3",
    "Mastery and completion stats", "掌握度与完成进度统计",
    "small", {},
  ),
  knowledge_graph: entry(
    "knowledge_graph", "Knowledge Graph", "知识图谱", "GitBranch",
    "LOOM concept relationship map", "LOOM 知识点关系图谱",
    "medium", {},
  ),
  review: entry(
    "review", "Review", "复习", "RotateCcw",
    "LECTOR-driven spaced review", "LECTOR 驱动的智能间隔复习",
    "medium", {},
  ),
  plan: entry(
    "plan", "Study Plan", "学习计划", "CalendarDays",
    "Goals, tasks, and deadlines", "学习目标、任务与截止提醒",
    "medium", {},
  ),
  wrong_answers: entry(
    "wrong_answers", "Weak Spots", "薄弱点", "AlertTriangle",
    "Error patterns and misconceptions", "错题模式与易错薄弱诊断",
    "medium", {},
  ),
  forecast: entry(
    "forecast", "Forecast", "预测", "TrendingUp",
    "Learning trajectory forecast", "记忆衰减与复习趋势预测",
    "small", {},
  ),
  agent_insight: entry(
    "agent_insight", "Agent Insight", "助手洞察", "Sparkles",
    "Proactive suggestions from your AI tutor", "AI 导师的主动学习建议",
    "full", {},
  ),
  summary: entry(
    "summary", "Daily Digest", "学习摘要", "Newspaper",
    "Today's learning snapshot: mastery, quiz accuracy, review due",
    "今日学习速览：掌握度、测验正确率与待复习",
    "small", {},
  ),
};

/** Block types available for user to add manually (excludes agent_insight) */
export const USER_ADDABLE_BLOCKS: BlockType[] = [
  "notes", "quiz", "flashcards", "review", "plan",
  "knowledge_graph", "progress", "wrong_answers", "forecast", "summary",
];
