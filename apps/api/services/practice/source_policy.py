"""练习题来源分类、五级优先级、入库状态与笔记覆盖策略（纯函数模块，无 IO）。

遵循决策 D14 / D15：
- 五级来源优先级：``past_exam``（真题）> ``predicted``（押题）> ``mock``（模拟题）>
  ``exercise``（练习题）> ``ai_generated``（AI 生成题）；
- D14 日常隔离：``past_exam`` / ``predicted`` / ``mock`` 仅限模拟考试使用，
  日常测验与今日复习队列只拉取 ``exercise`` 及以下；
- D15 AI 题入库规则：外部导入题默认 ``in_bank``；新 AI 生成题默认 ``staging``，
  首次作答后自动升格为 ``in_bank``；历史未标记 ``bank_status`` 的存量题向后兼容视为 ``in_bank``。
"""

from __future__ import annotations

import re
from typing import Any, Literal

SourceCategory = Literal["imported", "ai_generated"]
SourcePriority = Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"]
BankStatus = Literal["in_bank", "staging"]
CoverageStatus = Literal["covered", "uncovered", "out_of_scope", "missing_note"]
CoverageFilterStatus = Literal["covered", "uncovered", "out_of_scope", "missing_note", "unchecked"]

SOURCE_IMPORTED = "imported"
SOURCE_CANVAS_IMPORT = "canvas_import"
SOURCE_AI_GENERATED = "ai_generated"
EXTERNAL_IMPORT_SOURCES: frozenset[str] = frozenset({SOURCE_IMPORTED, SOURCE_CANVAS_IMPORT})

IMPORTED_SOURCE_WEIGHT = 1.5
AI_SOURCE_WEIGHT = 1.0

SOURCE_PRIORITY_WEIGHTS: dict[SourcePriority, float] = {
    "past_exam": 2.2,
    "predicted": 2.0,
    "mock": 1.8,
    "exercise": 1.5,
    "ai_generated": 1.0,
}

SOURCE_PRIORITY_ORDER: tuple[SourcePriority, ...] = (
    "past_exam",
    "predicted",
    "mock",
    "exercise",
    "ai_generated",
)

VALID_SOURCE_PRIORITIES: frozenset[str] = frozenset(SOURCE_PRIORITY_ORDER)
EXAM_ONLY_PRIORITIES: frozenset[str] = frozenset({"past_exam", "predicted", "mock"})

VALID_COVERAGE_STATUSES: frozenset[str] = frozenset(
    {"covered", "uncovered", "out_of_scope", "missing_note"}
)
USER_DECIDABLE_COVERAGE_STATUSES: frozenset[str] = frozenset(
    {"covered", "out_of_scope", "missing_note"}
)
VALID_COVERAGE_FILTER_STATUSES: frozenset[str] = VALID_COVERAGE_STATUSES | {"unchecked"}

DEFAULT_DIFFICULTY_STRUCTURE: dict[str, int] = {"1": 5, "2": 3, "3": 2}


def is_imported_problem(source: str | None) -> bool:
    """判断题目是否属于用户/外部导入的原题（含 imported 与 canvas_import）。"""
    return (source or "").strip().lower() in EXTERNAL_IMPORT_SOURCES


def problem_source_category(source: str | None) -> SourceCategory:
    """将数据库中的历史/当前 ``source`` 字段归类为 ``imported`` 或 ``ai_generated``。"""
    if is_imported_problem(source):
        return SOURCE_IMPORTED
    return SOURCE_AI_GENERATED


def normalize_source_priority(
    raw: Any,
    *,
    source: str | None = None,
) -> SourcePriority:
    """规范化五级来源优先级；缺失或非法时按 source 推断默认值。"""
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in VALID_SOURCE_PRIORITIES:
            return cleaned  # type: ignore[return-value]
    return "exercise" if is_imported_problem(source) else "ai_generated"


def problem_source_priority(
    source: str | None,
    metadata: dict[str, Any] | None = None,
) -> SourcePriority:
    """读取题目的五级来源优先级（metadata 显式值优先，否则按 source 回退）。"""
    raw = metadata.get("source_priority") if isinstance(metadata, dict) else None
    return normalize_source_priority(raw, source=source)


def is_daily_eligible_priority(
    source: str | None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """D14 守卫：日常测验与今日复习队列仅允许练习题及以下，真题/押题/模拟题仅限考试。"""
    return problem_source_priority(source, metadata) not in EXAM_ONLY_PRIORITIES


def problem_source_weight(
    source: str | None,
    metadata: dict[str, Any] | None = None,
) -> float:
    """返回题源优先级权重（向后兼容单参数调用）。"""
    priority = problem_source_priority(source, metadata)
    return SOURCE_PRIORITY_WEIGHTS.get(priority, AI_SOURCE_WEIGHT)


def problem_bank_status(
    source: str | None,
    metadata: dict[str, Any] | None = None,
    *,
    total_attempts: int = 0,
) -> BankStatus:
    """D15 入库状态判定：外部导入题恒入库；新 AI 题默认 staging、首次作答后入库；老题兼容入库。"""
    if is_imported_problem(source):
        return "in_bank"
    raw = metadata.get("bank_status") if isinstance(metadata, dict) else None
    if raw == "in_bank":
        return "in_bank"
    if raw == "staging":
        return "in_bank" if total_attempts > 0 else "staging"
    # 兼容历史存量 AI 题（未写 bank_status 字段）：默认视为已入库
    return "in_bank"


def promote_staging_problem_if_needed(problem: Any) -> bool:
    """首次作答后将处于 staging 状态的 AI 题自动升格为 in_bank（构造新 dict 触发脏检查）。"""
    meta = getattr(problem, "problem_metadata", None)
    if not isinstance(meta, dict) or meta.get("bank_status") != "staging":
        return False
    updated = dict(meta)
    updated["bank_status"] = "in_bank"
    problem.problem_metadata = updated
    return True


def extract_difficulty_structure(course_metadata: dict[str, Any] | None) -> dict[str, int]:
    """从课程 metadata 提取单知识点 1/2/3 级难度结构（D16），缺失时返回默认 5/3/2。"""
    result = dict(DEFAULT_DIFFICULTY_STRUCTURE)
    if not isinstance(course_metadata, dict):
        return result
    raw = course_metadata.get("difficulty_structure")
    if not isinstance(raw, dict):
        return result
    for key in ("1", "2", "3"):
        val = raw.get(key)
        if val is None and int(key) in raw:
            val = raw[int(key)]
        if isinstance(val, int) and not isinstance(val, bool):
            result[key] = max(0, min(20, val))
    return result


def extract_note_coverage(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """从 ``problem_metadata`` 中安全提取结构化的 ``note_coverage`` 字典。"""
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("note_coverage")
    if not isinstance(raw, dict):
        return None
    status = raw.get("status")
    if status not in VALID_COVERAGE_STATUSES:
        return None
    return {
        "status": status,
        "matched_node_ids": [str(x) for x in (raw.get("matched_node_ids") or []) if x],
        "matched_node_titles": [str(x) for x in (raw.get("matched_node_titles") or []) if x],
        "matched_keywords": [str(x) for x in (raw.get("matched_keywords") or []) if x],
        "missing_concepts": [str(x) for x in (raw.get("missing_concepts") or []) if x],
        "checked_at": raw.get("checked_at"),
        "user_confirmed_at": raw.get("user_confirmed_at"),
        "note": raw.get("note"),
    }


def problem_coverage_status(metadata: dict[str, Any] | None) -> CoverageFilterStatus:
    """返回题目的覆盖筛选状态；从未核对过的题目归类为 ``unchecked``。"""
    coverage = extract_note_coverage(metadata)
    if coverage is None:
        return "unchecked"
    return coverage["status"]


MAX_SOURCE_LABEL_LENGTH = 80
MAX_COURSE_SOURCE_LABELS = 200


def normalize_source_label(value: Any) -> str | None:
    """规范化具体出处标签（如「2026年408真题」）：去首尾空白、折叠连续空白、限长 80。"""
    if value is None:
        return None
    cleaned = re.sub(r"\s+", " ", str(value)).strip()
    if not cleaned:
        return None
    return cleaned[:MAX_SOURCE_LABEL_LENGTH]


def problem_source_label(metadata: dict[str, Any] | None = None) -> str | None:
    """读取题目 metadata 中的具体出处标签。"""
    if not isinstance(metadata, dict):
        return None
    return normalize_source_label(metadata.get("source_label"))


def register_course_source_label(course: Any, label: Any) -> bool:
    """将新出处标签登记到 Course.metadata_['source_labels']（构造新 dict，幂等去重）。"""
    cleaned = normalize_source_label(label)
    if not cleaned:
        return False
    old_meta = dict(getattr(course, "metadata_", None) or {})
    raw_list = old_meta.get("source_labels")
    existing: list[str] = []
    seen_lower: set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            norm = normalize_source_label(item)
            if norm and norm.lower() not in seen_lower:
                seen_lower.add(norm.lower())
                existing.append(norm)
    if cleaned.lower() in seen_lower:
        return False
    if len(existing) >= MAX_COURSE_SOURCE_LABELS:
        return False
    existing.append(cleaned)
    old_meta["source_labels"] = existing
    course.metadata_ = old_meta
    return True
