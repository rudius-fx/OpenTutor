"""导入原题 ↔ 课程笔记覆盖核对服务。

核心职责：
1. 纯离线确定性核对（不依赖 embedding / 外部 LLM），检查原题考点是否出现在本课程知识笔记中；
2. 默认排除 ``INFO_CATEGORIES``（考纲/日程/作业说明），防止非知识页造成误覆盖；
3. 支持用户一键裁决为「超纲（out_of_scope）」「漏记（missing_note）」或「人工确认已覆盖（covered）」；
4. 支持补写/同步笔记后批量重检，默认保留用户已标「超纲」的裁决。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import re
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import ValidationError
from models.content import CourseContentTree, INFO_CATEGORIES
from models.practice import PracticeProblem
from services.practice.source_policy import (
    USER_DECIDABLE_COVERAGE_STATUSES,
    extract_note_coverage,
    is_imported_problem,
)

_EN_STOPWORDS = frozenset(
    {
        "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
        "what", "which", "when", "where", "who", "why", "how", "does", "not", "all",
        "any", "can", "will", "into", "about", "following", "statement", "statements",
        "correct", "incorrect", "true", "false", "select", "choose", "given", "find",
        "calculate", "compute", "explain", "describe", "question", "option", "answer",
    }
)

_ZH_SPLIT_PATTERN = re.compile(
    r"(?:下列|以下|关于|说法|正确的是|错误的是|不正确的是|哪一项|哪个|哪些|请问|选项|"
    r"已知|若有定义|有定义|已定义为|执行语句|程序段|的值为|的结果为|输出结果|"
    r"设|若|则|求|计算|证明|判断|简述|试述|分析|说明|比较|属于|不是|的是|中|"
    r"只有在|作为结束标志|才结束循环|存储时|进阶|基础概念|"
    r"[，。！？；：、（）()【】\[\]《》“”\"'`\s\d\+\-\*/=<>%]+)"
)

_QUOTED_TERM_PATTERN = re.compile(r"[《「『\"`']([^《》「」『』\"`'\n]{2,32})[》」』\"`']")
_EN_TERM_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_+#\-]{2,30}\b")
_ZH_TERM_PATTERN = re.compile(r"[\u4e00-\u9fff]{2,12}")
_NOISE_LITERAL_RE = re.compile(r"(?:%[dfscx]|\\n|\.(?:dat|txt|csv|log|out)\b|cannot\s+open|enter\s+a\s+)", re.IGNORECASE)
_PLACEHOLDER_CONCEPTS = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "general concept", "concept", "topic"}
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _compact_text(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", (text or "").lower())


def extract_candidate_concepts(problem: PracticeProblem) -> tuple[list[str], bool]:
    """提取题目待核对考点词列表。

    返回 ``(concepts, is_explicit)``：
    - ``is_explicit=True`` 表示来自 ``knowledge_points`` 或 ``problem_metadata.core_concept``；
    - ``is_explicit=False`` 表示题干自动提取的候选术语。
    """
    explicit: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any, target: list[str]) -> None:
        cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()
        key = cleaned.lower()
        if len(cleaned) < 2 or key in _PLACEHOLDER_CONCEPTS or key in seen:
            return
        seen.add(key)
        target.append(cleaned)

    if isinstance(problem.knowledge_points, list):
        for kp in problem.knowledge_points:
            _add(kp, explicit)
    elif isinstance(problem.knowledge_points, str):
        _add(problem.knowledge_points, explicit)

    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    if meta.get("core_concept"):
        _add(meta.get("core_concept"), explicit)

    if explicit:
        return explicit[:8], True

    # 无显式知识点时，从题干提取候选术语（引号/书名号术语 > 英文专词 > 中文短语）
    inferred: list[str] = []
    qtext = problem.question or ""

    for match in _QUOTED_TERM_PATTERN.findall(qtext):
        if not _NOISE_LITERAL_RE.search(match):
            _add(match, inferred)

    for match in _EN_TERM_PATTERN.findall(qtext):
        if match.lower() not in _EN_STOPWORDS:
            _add(match, inferred)

    for seg in _ZH_SPLIT_PATTERN.split(qtext):
        for zh_match in _ZH_TERM_PATTERN.findall(seg):
            if 2 <= len(zh_match) <= 10:
                _add(zh_match, inferred)

    return inferred[:6], False


def _concept_matches_text(concept: str, norm_text: str, compact_text: str) -> bool:
    norm_concept = _normalize_text(concept)
    if not norm_concept:
        return False
    if norm_concept in norm_text:
        return True
    compact_concept = _compact_text(concept)
    if len(compact_concept) >= 2 and compact_concept in compact_text:
        return True

    # 多词复合考点按有效 token 命中率判定（>= 0.7 且至少 2 个 token）
    tokens = [
        tok for tok in re.split(r"[\s/,，、;；·\-]+", norm_concept)
        if len(tok) >= 2 and tok not in _EN_STOPWORDS
    ]
    if len(tokens) >= 2:
        hits = sum(1 for tok in tokens if tok in norm_text or _compact_text(tok) in compact_text)
        if hits / len(tokens) >= 0.7:
            return True
    return False


def evaluate_note_coverage(
    problem: PracticeProblem,
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    checked_at: str | None = None,
) -> dict[str, Any]:
    """纯计算：评估单道题目相对于课程知识节点的覆盖情况。"""
    timestamp = checked_at or _utcnow_iso()
    concepts, is_explicit = extract_candidate_concepts(problem)

    if not knowledge_nodes:
        return {
            "status": "uncovered",
            "matched_node_ids": [],
            "matched_node_titles": [],
            "matched_keywords": [],
            "missing_concepts": concepts,
            "checked_at": timestamp,
            "user_confirmed_at": None,
            "note": "no_course_notes",
        }

    prepared_nodes = []
    for node in knowledge_nodes:
        combined = f"{node.title or ''}\n{node.content or ''}"
        norm = _normalize_text(combined)
        if not norm:
            continue
        prepared_nodes.append((node, norm, _compact_text(combined)))

    if not prepared_nodes:
        return {
            "status": "uncovered",
            "matched_node_ids": [],
            "matched_node_titles": [],
            "matched_keywords": [],
            "missing_concepts": concepts,
            "checked_at": timestamp,
            "user_confirmed_at": None,
            "note": "no_course_notes",
        }

    if not concepts:
        return {
            "status": "uncovered",
            "matched_node_ids": [],
            "matched_node_titles": [],
            "matched_keywords": [],
            "missing_concepts": [],
            "checked_at": timestamp,
            "user_confirmed_at": None,
            "note": "no_extractable_concepts",
        }

    matched_node_ids: list[str] = []
    matched_node_titles: list[str] = []
    seen_nodes: set[str] = set()
    matched_keywords: list[str] = []
    missing_concepts: list[str] = []

    for concept in concepts:
        concept_hit = False
        for node, norm, compact in prepared_nodes:
            if _concept_matches_text(concept, norm, compact):
                concept_hit = True
                nid = str(node.id)
                if nid not in seen_nodes:
                    seen_nodes.add(nid)
                    matched_node_ids.append(nid)
                    matched_node_titles.append(node.title or "")
        if concept_hit:
            matched_keywords.append(concept)
        else:
            missing_concepts.append(concept)

    if is_explicit:
        is_covered = len(missing_concepts) == 0 and len(matched_keywords) > 0
    else:
        ratio = len(matched_keywords) / max(len(concepts), 1)
        is_covered = len(matched_keywords) > 0 and ratio >= 0.6

    return {
        "status": "covered" if is_covered else "uncovered",
        "matched_node_ids": matched_node_ids[:10],
        "matched_node_titles": matched_node_titles[:10],
        "matched_keywords": matched_keywords,
        "missing_concepts": missing_concepts,
        "checked_at": timestamp,
        "user_confirmed_at": None,
        "note": None,
    }


def apply_note_coverage(problem: PracticeProblem, coverage: dict[str, Any]) -> None:
    """将覆盖检查结果写入 ``problem_metadata``（构造新字典触发脏检查）。"""
    meta = dict(problem.problem_metadata or {})
    meta["note_coverage"] = coverage
    problem.problem_metadata = meta


def set_problem_coverage_status(
    problem: PracticeProblem,
    *,
    status: str,
    note: str | None = None,
) -> dict[str, Any]:
    """记录用户对题目笔记覆盖状态的人工裁决（超纲 / 漏记 / 已覆盖）。"""
    if status not in USER_DECIDABLE_COVERAGE_STATUSES:
        raise ValidationError(
            f"Unsupported coverage status '{status}'. Expected one of: covered, out_of_scope, missing_note."
        )
    existing = extract_note_coverage(problem.problem_metadata) or {
        "status": status,
        "matched_node_ids": [],
        "matched_node_titles": [],
        "matched_keywords": [],
        "missing_concepts": [],
        "checked_at": _utcnow_iso(),
        "user_confirmed_at": None,
        "note": None,
    }
    updated = {
        **existing,
        "status": status,
        "user_confirmed_at": _utcnow_iso(),
        "note": note.strip() if isinstance(note, str) and note.strip() else existing.get("note"),
    }
    apply_note_coverage(problem, updated)
    return updated


async def load_course_knowledge_nodes(
    db: AsyncSession,
    course_id: uuid.UUID,
) -> list[CourseContentTree]:
    """加载课程下用于覆盖核对的非空知识节点（默认排除考纲/日程等 INFO_CATEGORIES）。"""
    result = await db.execute(
        select(CourseContentTree)
        .where(CourseContentTree.course_id == course_id)
        .order_by(CourseContentTree.level, CourseContentTree.order_index)
    )
    all_nodes = list(result.scalars().all())
    knowledge_nodes = [
        node
        for node in all_nodes
        if (node.content_category or "") not in INFO_CATEGORIES
        and ((node.title or "").strip() or (node.content or "").strip())
    ]
    return knowledge_nodes


async def check_course_note_coverage(
    db: AsyncSession,
    course_id: uuid.UUID,
    *,
    problem_ids: Sequence[uuid.UUID] | None = None,
    only_imported: bool = True,
    include_out_of_scope: bool = False,
) -> dict[str, Any]:
    """批量核对课程内原题（或指定题）与课程笔记的覆盖关系（不提交事务）。"""
    stmt = select(PracticeProblem).where(
        PracticeProblem.course_id == course_id,
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )
    if problem_ids:
        stmt = stmt.where(PracticeProblem.id.in_(list(problem_ids)))
    stmt = stmt.order_by(PracticeProblem.order_index)

    problems = list((await db.execute(stmt)).scalars().all())
    if only_imported and not problem_ids:
        problems = [p for p in problems if is_imported_problem(p.source)]

    knowledge_nodes = await load_course_knowledge_nodes(db, course_id)
    now_iso = _utcnow_iso()

    counts = {
        "checked": 0,
        "covered": 0,
        "uncovered": 0,
        "skipped_out_of_scope": 0,
    }
    updated_items: list[dict[str, Any]] = []

    for problem in problems:
        existing = extract_note_coverage(problem.problem_metadata)
        if (
            not include_out_of_scope
            and existing is not None
            and existing.get("status") == "out_of_scope"
        ):
            counts["skipped_out_of_scope"] += 1
            continue

        coverage = evaluate_note_coverage(problem, knowledge_nodes, checked_at=now_iso)
        # 若此前人工标为 missing_note 且重检仍未覆盖，则保留 missing_note 状态提醒用户继续补记
        if (
            existing is not None
            and existing.get("status") == "missing_note"
            and coverage["status"] == "uncovered"
        ):
            coverage["status"] = "missing_note"
            coverage["user_confirmed_at"] = existing.get("user_confirmed_at")

        apply_note_coverage(problem, coverage)
        counts["checked"] += 1
        if coverage["status"] == "covered":
            counts["covered"] += 1
        else:
            counts["uncovered"] += 1
        updated_items.append({"problem_id": str(problem.id), "note_coverage": coverage})

    return {
        **counts,
        "knowledge_node_count": len(knowledge_nodes),
        "items": updated_items,
    }
