/**
 * P3 前端统一题型注册表（Single Source of Truth）。
 *
 * 集中维护题型 canonical 名、历史别名（true_false / code_external）、本地化文案键、
 * 答题输入形态（inputKind）、访客可用性与选项解析规则，消除各页面的 if-else 长链。
 */

export type QuestionInputKind =
  | "single_choice"
  | "multi_choice"
  | "single_line"
  | "multiline"
  | "code"
  | "matching_text"
  | "free_response";

export interface QuestionTypeConfig {
  canonical: string;
  aliases: readonly string[];
  labelKey: string;
  inputKind: QuestionInputKind;
  guestPracticeAllowed: boolean;
}

export const QUESTION_TYPE_REGISTRY: readonly QuestionTypeConfig[] = [
  {
    canonical: "mc",
    aliases: [],
    labelKey: "questionType.mc",
    inputKind: "single_choice",
    guestPracticeAllowed: true,
  },
  {
    canonical: "select_all",
    aliases: [],
    labelKey: "questionType.select_all",
    inputKind: "multi_choice",
    guestPracticeAllowed: true,
  },
  {
    canonical: "tf",
    aliases: ["true_false"],
    labelKey: "questionType.tf",
    inputKind: "single_choice",
    guestPracticeAllowed: true,
  },
  {
    canonical: "fill_blank",
    aliases: [],
    labelKey: "questionType.fill_blank",
    inputKind: "single_line",
    guestPracticeAllowed: true,
  },
  {
    canonical: "short_answer",
    aliases: [],
    labelKey: "questionType.short_answer",
    inputKind: "multiline",
    guestPracticeAllowed: true,
  },
  {
    canonical: "matching",
    aliases: [],
    labelKey: "questionType.matching",
    inputKind: "matching_text",
    guestPracticeAllowed: true,
  },
  {
    canonical: "ordering",
    aliases: [],
    labelKey: "questionType.ordering",
    inputKind: "matching_text",
    guestPracticeAllowed: true,
  },
  {
    canonical: "calculation",
    aliases: ["calc"],
    labelKey: "questionType.calculation",
    inputKind: "multiline",
    guestPracticeAllowed: false,
  },
  {
    canonical: "coding",
    aliases: ["code_external"],
    labelKey: "questionType.coding",
    inputKind: "code",
    guestPracticeAllowed: false,
  },
  {
    canonical: "free_response",
    aliases: [],
    labelKey: "questionType.free_response",
    inputKind: "free_response",
    guestPracticeAllowed: false,
  },
] as const;

export const PRACTICE_QUESTION_TYPE_ORDER: readonly string[] = QUESTION_TYPE_REGISTRY.filter(
  (cfg) => cfg.canonical !== "free_response",
).map((cfg) => cfg.canonical);

const UNKNOWN_CONFIG: QuestionTypeConfig = {
  canonical: "unknown",
  aliases: [],
  labelKey: "questionType.unknown",
  inputKind: "single_choice",
  guestPracticeAllowed: true,
};

const BY_CANONICAL = new Map<string, QuestionTypeConfig>();
const ALIAS_TO_CANONICAL = new Map<string, string>();

for (const cfg of QUESTION_TYPE_REGISTRY) {
  BY_CANONICAL.set(cfg.canonical, cfg);
  ALIAS_TO_CANONICAL.set(cfg.canonical, cfg.canonical);
  for (const alias of cfg.aliases) {
    ALIAS_TO_CANONICAL.set(alias, cfg.canonical);
  }
}

export function normalizeQuestionType(questionType: string | null | undefined): string {
  const key = (questionType ?? "").trim().toLowerCase();
  if (!key) return "unknown";
  return ALIAS_TO_CANONICAL.get(key) ?? key;
}

export function getQuestionTypeConfig(questionType: string | null | undefined): QuestionTypeConfig {
  const canonical = normalizeQuestionType(questionType);
  return BY_CANONICAL.get(canonical) ?? UNKNOWN_CONFIG;
}

export function getQuestionTypeLabel(
  questionType: string | null | undefined,
  t: (key: string) => string,
): string {
  const normalized = normalizeQuestionType(questionType);
  if (normalized === "unknown") return t("questionType.unknown");
  const cfg = BY_CANONICAL.get(normalized);
  if (!cfg) return questionType ?? t("questionType.unknown");
  return t(cfg.labelKey);
}

export interface ResolvedQuestionOptions {
  optionKeys: string[];
  options: Record<string, string>;
}

/**
 * 统一解析题目选项：
 * - tf / true_false 若无选项则自动补齐 { True, False }，并保证 True 永远排在 False 前；
 * - 其他题型若有选项则返回按字母序排列的 optionKeys，无选项返回 null。
 */
export function resolveQuestionOptions(
  questionType: string | null | undefined,
  rawOptions: Record<string, string> | null | undefined,
  t: (key: string) => string,
): ResolvedQuestionOptions | null {
  const canonical = normalizeQuestionType(questionType);
  const hasRaw = Boolean(rawOptions && Object.keys(rawOptions).length > 0);

  if (canonical === "tf") {
    const options: Record<string, string> = hasRaw
      ? (rawOptions as Record<string, string>)
      : { True: t("quiz.trueOption"), False: t("quiz.falseOption") };
    const optionKeys = Object.keys(options).sort((a, b) => {
      const aTrue = a.toLowerCase() === "true" ? 0 : 1;
      const bTrue = b.toLowerCase() === "true" ? 0 : 1;
      if (aTrue !== bTrue) return aTrue - bTrue;
      return a.localeCompare(b);
    });
    return { optionKeys, options };
  }

  if (!hasRaw) return null;
  const options = rawOptions as Record<string, string>;
  return {
    optionKeys: Object.keys(options).sort(),
    options,
  };
}
