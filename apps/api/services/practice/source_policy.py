"""练习题来源分类、权重与笔记覆盖状态策略（纯函数模块，无 IO）。

用于统一识别用户导入原题（``imported``，默认权重 1.5）与 AI 生成题
（``ai_generated``，默认权重 1.0），以及读取规范化后的笔记覆盖核对信息。
"""

from __future__ import annotations

from typing import Any, Literal

SourceCategory = Literal["imported", "ai_generated"]
CoverageStatus = Literal["covered", "uncovered", "out_of_scope", "missing_note"]
CoverageFilterStatus = Literal["covered", "uncovered", "out_of_scope", "missing_note", "unchecked"]

SOURCE_IMPORTED = "imported"
SOURCE_AI_GENERATED = "ai_generated"

IMPORTED_SOURCE_WEIGHT = 1.5
AI_SOURCE_WEIGHT = 1.0

VALID_COVERAGE_STATUSES: frozenset[str] = frozenset(
    {"covered", "uncovered", "out_of_scope", "missing_note"}
)
USER_DECIDABLE_COVERAGE_STATUSES: frozenset[str] = frozenset(
    {"covered", "out_of_scope", "missing_note"}
)
VALID_COVERAGE_FILTER_STATUSES: frozenset[str] = VALID_COVERAGE_STATUSES | {"unchecked"}


def is_imported_problem(source: str | None) -> bool:
    """判断题目是否属于用户导入的原题/真题/模拟题。"""
    return (source or "").strip().lower() == SOURCE_IMPORTED


def problem_source_category(source: str | None) -> SourceCategory:
    """将数据库中的历史/当前 ``source`` 字段归类为 ``imported`` 或 ``ai_generated``。"""
    if is_imported_problem(source):
        return SOURCE_IMPORTED
    return SOURCE_AI_GENERATED


def problem_source_weight(source: str | None) -> float:
    """返回题源默认权重（导入原题高于 AI 生成题）。"""
    return IMPORTED_SOURCE_WEIGHT if is_imported_problem(source) else AI_SOURCE_WEIGHT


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
