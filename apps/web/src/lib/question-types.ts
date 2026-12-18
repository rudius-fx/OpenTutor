/**
 * 题型枚举 -> 本地化显示名称统一映射，避免前端直接裸露英文枚举（mc / select_all / tf 等）。
 */

const QUESTION_TYPE_I18N_KEYS: Record<string, string> = {
  mc: "questionType.mc",
  select_all: "questionType.select_all",
  tf: "questionType.tf",
  fill_blank: "questionType.fill_blank",
  short_answer: "questionType.short_answer",
  matching: "questionType.matching",
  ordering: "questionType.ordering",
  coding: "questionType.coding",
  code_external: "questionType.coding",
  free_response: "questionType.free_response",
};

export function getQuestionTypeLabel(
  questionType: string | null | undefined,
  t: (key: string) => string,
): string {
  const normalized = (questionType ?? "").trim().toLowerCase();
  if (!normalized) return t("questionType.unknown");
  const key = QUESTION_TYPE_I18N_KEYS[normalized];
  if (!key) return questionType ?? t("questionType.unknown");
  return t(key);
}
