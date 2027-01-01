import type { ReactNode } from "react";
import type {
  ApplySolutionFixesResponse,
  AuditSolutionsResponse,
  BankPracticeOrder,
  BankPracticeSetResponse,
  ContentNode,
  ProblemSetSection,
  QuestionBankItem,
  ShieldedPaperSummary,
  SolutionFixItemPayload,
  SourceLabelItem,
  SourcePriority,
} from "@/lib/api";

export type ProblemBankMode = "course" | "problem_set";

export interface ProblemBankFilterState {
  q: string;
  questionType: string;
  difficulty: string;
  sourcePriority: "all" | SourcePriority;
  sourceLabel: string;
  attemptStatus: "all" | "unanswered" | "attempted" | "wrong_ever" | "low_accuracy";
  missingSolutionOnly: boolean;
  includeExamProtected: boolean;
  sortBy: "order_index" | "question_type" | "priority" | "difficulty" | "accuracy" | "created_at";
  // 课程专属
  chapterId: string;
  problemSetId: string;
  concept: string;
  hiddenFilter: "active" | "include" | "only";
  unclassifiedOnly: boolean;
  includeStaging: boolean;
  // 题目集专属
  sectionId: string;
  unassignedSectionOnly: boolean;
}

export interface ProblemBankListResult {
  total: number;
  items: QuestionBankItem[];
  examProtectedHiddenCount: number;
  shieldedPapers: ShieldedPaperSummary[];
}

export interface ProblemBankAdapter {
  mode: ProblemBankMode;
  scopeKey: string;
  courseId?: string;
  problemSetId?: string;
  problemSetVisibility?: string;
  isGuest: boolean;
  canEdit: boolean;
  aiActionsEnabled: boolean;
  /** 题目集章节列表（仅 section_type === "chapter"） */
  setChapters?: ProblemSetSection[];
  /** 课程大纲树 */
  courseChapters?: ContentNode[];
  /** 课程来源标签 */
  sourceLabels?: SourceLabelItem[];
  /** 知识点选项 */
  knowledgePoints?: string[];
  /** 列表加载（服务端真分页） */
  loadProblems: (
    filters: ProblemBankFilterState,
    pagination: { limit: number; offset: number; signal?: AbortSignal },
  ) => Promise<ProblemBankListResult>;
  /** 构建原地刷题题单 */
  buildPracticeSet: (opts: {
    filters: ProblemBankFilterState;
    problemIds?: string[];
    limit: number;
    order: BankPracticeOrder;
    attemptStatusOverride?: "all" | "unanswered" | "wrong_ever";
    includeExamProtected?: boolean;
  }) => Promise<BankPracticeSetResponse>;
  /** 批量更新 */
  batchUpdate?: (
    problemIds: string[],
    patch: {
      sectionId?: string | null;
      clearSection?: boolean;
      contentNodeId?: string | null;
      clearContentNode?: boolean;
      difficultyLayer?: number;
      sourcePriority?: SourcePriority;
      sourceLabel?: string | null;
      clearSourceLabel?: boolean;
    },
  ) => Promise<{ updated: number; skipped?: number }>;
  /** 批量删除/归档 */
  batchDelete?: (problemIds: string[]) => Promise<{ deleted: number }>;
  /** 批量 AI 补全答案与解析 */
  batchCompleteSolutions?: (problemIds?: string[]) => Promise<{ updated: number; message?: string }>;
  /** AI 独立核验所选题目答案与解析（只读预览） */
  auditSolutions?: (problemIds: string[]) => Promise<AuditSolutionsResponse>;
  /** 应用用户确认后的答案与解析修复 */
  applySolutionFixes?: (fixes: SolutionFixItemPayload[]) => Promise<ApplySolutionFixesResponse>;
  /** 课程端批量隐藏/恢复 */
  batchSetHidden?: (problemIds: string[], isHidden: boolean) => Promise<{ updated: number }>;
  /** 课程端批量 AI 章节协调 */
  batchReconcileChapters?: (problemIds: string[]) => Promise<void>;
  /** 切换单套卷个人模考保护偏好 */
  onTogglePaperShield?: (
    paper: ShieldedPaperSummary,
    override: "lock" | "unlock" | null,
  ) => Promise<void>;
  /** 刷新外层摘要/统计 */
  onMutated?: () => void;
  /** 原地启动刷题会话回调 */
  onStartPracticeSession?: (res: BankPracticeSetResponse) => void;
  /** 打开导入弹窗 */
  onOpenImport?: () => void;
  /** 打开新建章节/套卷 */
  onOpenCreateSection?: (type: "chapter" | "paper") => void;
  /** 课程端挂载管理抽屉 */
  onOpenMountedSets?: () => void;
  /** 顶部单行可点击状态统计条（课程题库与题目集共享） */
  statusSummary?: {
    totalInBank: number;
    unclassifiedCount?: number;
    missingSolutionCount?: number;
    stagingAiCount?: number;
  } | null;
  /** 跨页全选当前筛选的全部题目 ID（可选，未提供时内核自动分批拉取） */
  selectAllFilteredIds?: (filters: ProblemBankFilterState) => Promise<string[]>;
  /** 顶部工具栏右侧外壳专属操作插槽（如课程挂载抽屉、章节协调、概念对齐等） */
  extraHeaderActions?: ReactNode;
  /** 额外筛选插槽（如课程挂载题集选择、隐藏筛选等） */
  extraPrimaryFilters?: (
    filters: ProblemBankFilterState,
    patch: (p: Partial<ProblemBankFilterState>) => void,
  ) => ReactNode;
  extraSecondaryFilters?: (
    filters: ProblemBankFilterState,
    patch: (p: Partial<ProblemBankFilterState>) => void,
  ) => ReactNode;
}
