"""测试题与闪卡的统一动态章节归属及增量协调服务。

核心职责与双铁律：
1. 动态按知识点匹配最具体的知识叶子节点，笔记未覆盖时宁缺毋滥返回 ``None``；
2. 章节变动增量协调时：
   - 铁律 1：原有 ``content_node_id`` 仍在课程树中有效（或人工指定 ``manual``）时严格不动；
   - 铁律 2：仅对未归属（``None``）或原节点已删除/失效的孤儿条目寻找合适的新知识章节。
3. 严守包边界与 SQLite 写锁安全：
   - 不反向导入 ``services.practice``，零跨包私有导入；
   - 闪卡 JSON/metadata 读写全部收口至 ``flashcard_store``；
   - 两阶段无写锁执行（纯读收集候选 → 无锁批量 LLM 匹配 → 短事务回写）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
import re
from typing import Any, Literal
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import resolve_import_llm_concurrency
from libs.exceptions import ValidationError
from libs.text_utils import parse_llm_json
from models.content import CourseContentTree, INFO_CATEGORIES
from models.practice import PracticeProblem
from services.llm.router import get_llm_client
from services.spaced_repetition.flashcard_store import (
    asset_metadata_dict,
    extract_asset_content_and_cards,
    iter_active_cards,
    list_course_active_flashcard_batches,
    resolve_card_node_id,
    write_flashcard_batch_updates,
)

logger = logging.getLogger(__name__)

_MAX_NOTES_CONTEXT_CHARS = 18000
_LLM_ASSIGN_BATCH_SIZE = 20
_LLM_ASSIGN_TIMEOUT_SECONDS = 45.0
_LLM_MIN_CONFIDENCE = 0.7
_OFFLINE_MIN_SCORE = 4.0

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
    r"有什么关系|有什么区别|是什么意思|是什么|为什么|怎么|如何|和|与|及|"
    r"只有在|作为结束标志|才结束循环|存储时|进阶|基础概念|"
    r"[，。！？；：、（）()【】\[\]《》“”\"'`\s\d\+\-\*/=<>%]+)"
)
_TITLE_PREFIX_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十百]+[章节讲课节部分篇]\s*[:：、.\-\s]*|"
    r"(?:chapter|section|unit|lesson|part)\s*\d+\s*[:：.\-\s]*|"
    r"\d+(?:\.\d+)*\s*[\.、:：\-]\s*)",
    re.IGNORECASE,
)
_GENERIC_TITLES = frozenset(
    {
        "概览", "概述", "引言", "简介", "导论", "前言", "目录", "总结", "小结", "复习", "练习", "习题", "作业",
        "overview", "introduction", "intro", "summary", "review", "notes", "chapter", "section", "unit", "untitled",
    }
)
_QUOTED_TERM_PATTERN = re.compile(r"[《「『\"`']([^《》「」『』\"`'\n]{2,32})[》」』\"`']")
_EN_TERM_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_+#\-]{2,30}\b")
_ZH_TERM_PATTERN = re.compile(r"[\u4e00-\u9fff]{2,12}")
_CODE_ANCHOR_RE = re.compile(
    r"'(?:\\[0ntr'\"\\])'|\\0|\b(?:malloc|free|scanf|printf|fopen|fclose|fputc|fgets|strlen|strcmp|strcpy|strcat|strstr|strchr|sizeof|struct|enum)\b"
)
_ZH_CONCEPT_SUFFIX_RE = re.compile(
    r"(?:结束符|终止符|结束标志|存储|概念|规则|原理|用法|操作|机制|特性|区别|条件|定义|语法)$"
)
_PLACEHOLDER_CONCEPTS = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "general concept", "concept", "topic"}
)

_LLM_ASSIGN_PROMPT = """You are a curriculum organizer assigning each practice problem or flashcard to the single MOST SPECIFIC course knowledge chapter that genuinely teaches its core concept(s).

Rules:
1. Choose ONLY from the provided course knowledge nodes (N1, N2, ...). NEVER invent a ref.
2. Specificity rule: Prefer the deepest, most specific leaf subsection (higher level / child node) over a broad parent chapter whenever that subsection teaches the concept.
3. Strict evidence rule (no forced guessing):
   - Assign "node_ref" ONLY when that chapter genuinely explains the item's core knowledge point(s) with confidence >= 0.7.
   - If the course notes do NOT teach this item's core concept (even if a generic word like `int` or `for` appears incidentally), you MUST return "node_ref": null and confidence < 0.7.
4. For each input item, return an object:
   - "item_id": exact item_id from input
   - "node_ref": e.g. "N6" or null
   - "confidence": float between 0.0 and 1.0

Output ONLY a valid JSON array matching the input items."""

_LLM_OUTLINE_ASSIGN_PROMPT = """You are a curriculum organizer assigning each practice problem or flashcard to the single MOST SPECIFIC course chapter in the provided outline.

Note: The course currently has a chapter outline (titles only, without full note bodies yet).
Rules:
1. Choose ONLY from the provided chapter nodes (N1, N2, ...). NEVER invent a ref.
2. Specificity rule: Prefer the deepest, most specific leaf subsection (higher level / child node) over a broad parent chapter whenever it fits the item's topic.
3. Topic alignment rule:
   - Assign "node_ref" when the chapter title/topic scope clearly covers the item's subject matter (confidence >= 0.7).
   - Only return "node_ref": null when the item clearly does not belong to any chapter in the outline.
4. For each input item, return an object:
   - "item_id": exact item_id from input
   - "node_ref": e.g. "N6" or null
   - "confidence": float between 0.0 and 1.0

Output ONLY a valid JSON array matching the input items."""


@dataclass(frozen=True)
class AssignableItem:
    """待分配章节的题目或闪卡统一抽象。"""

    item_id: str
    kind: Literal["problem", "flashcard"]
    text: str
    answer: str | None = None
    knowledge_points: Sequence[str] = ()


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _compact_text(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", (text or "").lower())


def _is_valid_knowledge_node(node: CourseContentTree) -> bool:
    return (node.content_category or "") not in INFO_CATEGORIES and bool(
        (node.title or "").strip() or (node.content or "").strip()
    )


def _extract_item_concepts(item: AssignableItem) -> tuple[list[str], bool]:
    explicit: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any, target: list[str]) -> None:
        cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()
        key = cleaned.lower()
        if len(cleaned) < 2 or key in _PLACEHOLDER_CONCEPTS or key in seen:
            return
        seen.add(key)
        target.append(cleaned)

    for kp in item.knowledge_points or ():
        _add(kp, explicit)
    if explicit:
        return explicit[:8], True

    inferred: list[str] = []
    blob = item.text or ""
    for match in _QUOTED_TERM_PATTERN.findall(blob):
        _add(match, inferred)
    for match in _EN_TERM_PATTERN.findall(blob):
        if match.lower() not in _EN_STOPWORDS:
            _add(match, inferred)
    for seg in _ZH_SPLIT_PATTERN.split(blob):
        for zh_match in _ZH_TERM_PATTERN.findall(seg):
            if 2 <= len(zh_match) <= 10:
                _add(zh_match, inferred)
    return inferred[:6], False


def _extract_code_anchors(item: AssignableItem) -> list[str]:
    blob = f"{item.text or ''}\n{item.answer or ''}"
    anchors: list[str] = []
    seen: set[str] = set()
    for match in _CODE_ANCHOR_RE.findall(blob):
        low = match.lower()
        if low not in seen:
            seen.add(low)
            anchors.append(low)
    return anchors


def pick_most_specific_node(
    matched_node_ids: Sequence[uuid.UUID | str],
    knowledge_nodes: Sequence[CourseContentTree],
) -> uuid.UUID | None:
    """从多个命中的知识节点中按 ``(is_leaf, level, -index)`` 选出最具体的节点。"""
    if not matched_node_ids or not knowledge_nodes:
        return None
    parent_ids = {node.parent_id for node in knowledge_nodes if node.parent_id is not None}
    by_str_id: dict[str, tuple[int, CourseContentTree]] = {
        str(node.id): (idx, node) for idx, node in enumerate(knowledge_nodes)
    }

    candidates: list[tuple[int, CourseContentTree]] = []
    seen: set[str] = set()
    for raw_id in matched_node_ids:
        key = str(raw_id)
        if key in seen:
            continue
        pair = by_str_id.get(key)
        if pair is not None:
            seen.add(key)
            candidates.append(pair)

    if not candidates:
        return None

    _, best_node = max(
        candidates,
        key=lambda pair: (
            pair[1].id not in parent_ids,
            pair[1].level or 0,
            -pair[0],
        ),
    )
    return best_node.id


def _build_nodes_context(
    items: Sequence[AssignableItem],
    knowledge_nodes: Sequence[CourseContentTree],
) -> tuple[str, dict[str, CourseContentTree]]:
    """构建带短编号与层级标注的知识节点上下文，超长时保留完整目录并按相关性召回 Top-20 全文。"""
    parent_ids = {node.parent_id for node in knowledge_nodes if node.parent_id is not None}
    ref_map: dict[str, CourseContentTree] = {
        f"N{idx}": node for idx, node in enumerate(knowledge_nodes, start=1)
    }

    def _header(ref: str, node: CourseContentTree) -> str:
        level = node.level or 0
        leaf_tag = ", leaf" if node.id not in parent_ids else ""
        title = (node.title or "").strip()
        return f"[{ref}] (L{level}{leaf_tag}) {title}"

    full_blocks: list[str] = []
    total_chars = 0
    for ref, node in ref_map.items():
        content = (node.content or "").strip()
        header = _header(ref, node)
        block = f"{header}\n{content}" if content else header
        full_blocks.append(block)
        total_chars += len(block) + 2

    if total_chars <= _MAX_NOTES_CONTEXT_CHARS:
        return "\n\n".join(full_blocks), ref_map

    query_terms: set[str] = set()
    for item in items:
        concepts, _ = _extract_item_concepts(item)
        for c in concepts:
            compact = _compact_text(c)
            if compact:
                query_terms.add(compact)
            stem = _ZH_CONCEPT_SUFFIX_RE.sub("", compact)
            if len(stem) >= 2:
                query_terms.add(stem)
        for anchor in _extract_code_anchors(item):
            query_terms.add(_compact_text(anchor))

    scored: list[tuple[int, str, CourseContentTree]] = []
    for ref, node in ref_map.items():
        t_compact = _compact_text(node.title or "")
        c_compact = _compact_text(node.content or "")
        score = 0
        for term in query_terms:
            if not term:
                continue
            if term in t_compact:
                score += 5
            elif term in c_compact:
                score += 2
        scored.append((score, ref, node))

    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    selected_refs = {ref for _score, ref, _node in scored[:20]}

    toc_lines = [f"- {_header(ref, node)}" for ref, node in ref_map.items()]
    sections = [
        "=== Course Knowledge Chapters Outline ===\n" + "\n".join(toc_lines),
        "=== Relevant Chapter Excerpts ===",
    ]
    used_chars = sum(len(s) for s in sections)
    for _score, ref, node in scored:
        if ref not in selected_refs:
            continue
        content = (node.content or "").strip()
        if not content:
            continue
        block = f"{_header(ref, node)}\n{content[:900]}"
        if used_chars + len(block) > _MAX_NOTES_CONTEXT_CHARS:
            break
        sections.append(block)
        used_chars += len(block) + 2

    return "\n\n".join(sections), ref_map


def _clean_chapter_title(title: str) -> str:
    """剥离章节编号前缀（如 '1. 指针' / '第3章 字符串'），提取核心主题词。"""
    stripped = _TITLE_PREFIX_RE.sub("", (title or "").strip()).strip()
    return stripped or (title or "").strip()


def _match_item_offline(
    item: AssignableItem,
    prepared_nodes: Sequence[tuple[int, CourseContentTree, str, str, str, str]],
    parent_ids: set[uuid.UUID],
) -> uuid.UUID | None:
    """无 LLM / Mock / 异常时的确定性离线兜底匹配。"""
    concepts, is_explicit = _extract_item_concepts(item)
    code_anchors = _extract_code_anchors(item)
    item_text_compact = _compact_text(item.text or "")
    item_ans_compact = _compact_text(item.answer or "")
    if not concepts and not code_anchors and not item_text_compact:
        return None

    best_score = 0.0
    scored: list[tuple[float, bool, int, int, CourseContentTree]] = []

    for idx, node, title_norm, title_compact, body_norm, body_compact in prepared_nodes:
        combined_norm = f"{title_norm}\n{body_norm}"
        combined_compact = f"{title_compact}{body_compact}"
        score = 0.0
        concept_hits = 0

        # 反向标题核心词命中（例如节点「1. 指针」对应题干「指针和数组有什么关系？」）
        clean_title_compact = _compact_text(_clean_chapter_title(node.title or ""))
        if len(clean_title_compact) >= 2 and clean_title_compact not in _GENERIC_TITLES:
            if clean_title_compact in item_text_compact:
                score += 4.5
                concept_hits += 1
            elif item_ans_compact and clean_title_compact in item_ans_compact:
                score += 2.5
                concept_hits += 1

        for concept in concepts:
            norm_c = _normalize_text(concept)
            compact_c = _compact_text(concept)
            if not norm_c:
                continue

            in_title = norm_c in title_norm or (len(compact_c) >= 2 and compact_c in title_compact)
            in_body = norm_c in body_norm or (len(compact_c) >= 2 and compact_c in body_compact)
            if in_title:
                score += 8.0 if is_explicit else 4.5
                concept_hits += 1
                continue
            if in_body:
                score += 4.5 if is_explicit else 2.0
                concept_hits += 1
                continue

            tokens = [
                tok
                for tok in re.split(r"[\s/,，、;；·\-]+", norm_c)
                if len(tok) >= 2 and tok not in _EN_STOPWORDS
            ]
            if len(tokens) >= 2:
                tok_hits = sum(
                    1 for tok in tokens if tok in combined_norm or _compact_text(tok) in combined_compact
                )
                if tok_hits / len(tokens) >= 0.7:
                    score += 4.0 if is_explicit else 2.5
                    concept_hits += 1
                    continue

            if code_anchors:
                stem = _ZH_CONCEPT_SUFFIX_RE.sub("", compact_c).strip()
                if len(stem) >= 2 and stem in combined_compact:
                    if any(
                        anchor in combined_norm or _compact_text(anchor) in combined_compact
                        for anchor in code_anchors
                    ):
                        score += 5.0
                        concept_hits += 1

        if code_anchors and concept_hits > 0:
            for anchor in code_anchors:
                if anchor in combined_norm or _compact_text(anchor) in combined_compact:
                    score += 1.5

        if score >= _OFFLINE_MIN_SCORE:
            if score > best_score:
                best_score = score
            scored.append((score, node.id not in parent_ids, node.level or 0, -idx, node))

    if not scored or best_score < _OFFLINE_MIN_SCORE:
        return None

    # 在高分区间内优先选择更具体的叶子子节点
    top_tier = [entry for entry in scored if entry[0] >= best_score - 1e-6]
    chosen = max(top_tier, key=lambda entry: (entry[1], entry[2], entry[0], entry[3]))
    return chosen[4].id


async def _match_batches_with_llm(
    items: Sequence[AssignableItem],
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[str, uuid.UUID | None] | None:
    """并发分批调用真实 LLM 做语义章节归属；单批异常仅该批回退兜底，不作废其他成功批次。"""
    try:
        client = get_llm_client()
    except Exception:
        return None
    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return None

    notes_context, ref_map = _build_nodes_context(items, knowledge_nodes)
    if not ref_map:
        return None

    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    has_note_body = any(bool((node.content or "").strip()) for node in knowledge_nodes)
    base_system_prompt = _LLM_ASSIGN_PROMPT if has_note_body else _LLM_OUTLINE_ASSIGN_PROMPT
    # 将跨批不变的课程章节/笔记上下文放入 system_prompt 固定前缀以命中 Prompt Caching
    effective_system_prompt = f"{base_system_prompt}\n\n{notes_context}"
    batches = [
        items[start : start + _LLM_ASSIGN_BATCH_SIZE]
        for start in range(0, len(items), _LLM_ASSIGN_BATCH_SIZE)
    ]

    async def _run_batch(batch: Sequence[AssignableItem]) -> dict[str, uuid.UUID | None]:
        batch_item_ids = {item.item_id for item in batch}
        payload = [
            {
                "item_id": item.item_id,
                "kind": item.kind,
                "text": (item.text or "")[:600],
                "answer": (item.answer or "")[:200] if item.answer else None,
                "knowledge_points": list(item.knowledge_points or [])[:8],
            }
            for item in batch
        ]
        user_msg = (
            f"=== Items to Assign ===\n"
            f"{json.dumps(payload, ensure_ascii=False)}"
        )

        try:
            async with sem:
                raw, _ = await asyncio.wait_for(
                    client.chat(effective_system_prompt, user_msg),
                    timeout=_LLM_ASSIGN_TIMEOUT_SECONDS,
                )
        except Exception as exc:
            logger.warning(
                "Chapter assignment LLM call failed (%s), falling back to deterministic rules for batch",
                type(exc).__name__,
            )
            return {}

        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
        if isinstance(parsed, dict):
            for key in ("items", "results", "assignments"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
        if not isinstance(parsed, list):
            logger.warning("Chapter assignment LLM returned non-list payload, falling back to rules for batch")
            return {}

        batch_results: dict[str, uuid.UUID | None] = {}
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            item_id = str(entry.get("item_id") or "").strip()
            if item_id not in batch_item_ids:
                continue

            raw_conf = entry.get("confidence")
            if isinstance(raw_conf, (int, float)) and float(raw_conf) < _LLM_MIN_CONFIDENCE:
                batch_results[item_id] = None
                continue

            raw_ref = entry.get("node_ref")
            if raw_ref is None or str(raw_ref).strip() == "":
                batch_results[item_id] = None
                continue
            ref_key = str(raw_ref).strip().upper()
            node = ref_map.get(ref_key)
            batch_results[item_id] = node.id if node is not None else None
        return batch_results

    tasks = [asyncio.create_task(_run_batch(batch)) for batch in batches]
    try:
        batch_maps = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    results: dict[str, uuid.UUID | None] = {}
    for bmap in batch_maps:
        results.update(bmap)
    return results


async def match_items_to_chapters(
    items: Sequence[AssignableItem],
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    use_llm: bool = True,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[str, uuid.UUID | None]:
    """将一组题目或闪卡动态匹配到最具体的课程知识章节（未覆盖返回 ``None``）。"""
    if not items:
        return {}

    valid_nodes = [node for node in knowledge_nodes if _is_valid_knowledge_node(node)]
    if not valid_nodes:
        return {item.item_id: None for item in items}

    llm_results: dict[str, uuid.UUID | None] | None = None
    if use_llm:
        llm_results = await _match_batches_with_llm(
            items,
            valid_nodes,
            max_concurrency=max_concurrency,
            semaphore=semaphore,
        )

    parent_ids = {node.parent_id for node in valid_nodes if node.parent_id is not None}
    prepared_nodes: list[tuple[int, CourseContentTree, str, str, str, str]] = []
    if llm_results is None or len(llm_results) < len(items):
        for idx, node in enumerate(valid_nodes):
            t_norm = _normalize_text(node.title or "")
            t_compact = _compact_text(node.title or "")
            b_norm = _normalize_text(node.content or "")
            b_compact = _compact_text(node.content or "")
            prepared_nodes.append((idx, node, t_norm, t_compact, b_norm, b_compact))

    final: dict[str, uuid.UUID | None] = {}
    for item in items:
        if llm_results is not None and item.item_id in llm_results:
            final[item.item_id] = llm_results[item.item_id]
        else:
            final[item.item_id] = _match_item_offline(item, prepared_nodes, parent_ids)
    return final


async def reconcile_course_chapters(
    db: AsyncSession,
    course_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    mode: Literal["unassigned_only", "reclassify_auto"] = "unassigned_only",
    use_llm: bool = True,
    problem_ids: Sequence[uuid.UUID] | None = None,
    override_manual: bool = False,
) -> dict[str, Any]:
    """增量协调课程下所有活跃题目与闪卡的章节归属（不提交事务）。

    双铁律：
    - ``mode == "unassigned_only"``：所有原有有效章节严格跳过不动；仅对 ``None`` 或已失效孤儿节点重新匹配；
    - ``mode == "reclassify_auto"``：跳过用户手动指定（``manual``）的有效章节，其余自动归属条目与孤儿/未归属条目统一重算；
    - 传入 ``problem_ids`` 时进入定向题目批量模式：仅处理目标题目、跳过闪卡，支持显式 ``override_manual=True``；
      定向模式下未命中时保留原有有效章节，仅清理失效孤儿节点。
    """
    if mode not in {"unassigned_only", "reclassify_auto"}:
        raise ValidationError(f"Unsupported reconcile mode '{mode}'.")
    if override_manual and problem_ids is None:
        raise ValidationError("override_manual requires explicit problem_ids.")

    target_problem_ids: list[uuid.UUID] | None = None
    if problem_ids is not None:
        raw_ids = list(problem_ids)
        if not raw_ids or len(raw_ids) > 200:
            raise ValidationError("problem_ids must contain between 1 and 200 items.")
        target_problem_ids = list(dict.fromkeys(raw_ids))

    # 阶段 1：纯读加载课程树、活跃题目与闪卡，收集候选（无任何写操作）
    nodes_result = await db.execute(
        select(CourseContentTree)
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
        .order_by(CourseContentTree.level, CourseContentTree.order_index, CourseContentTree.created_at)
    )
    all_nodes = list(nodes_result.scalars().all())
    all_existing_node_ids = {node.id for node in all_nodes}
    all_existing_node_id_strs = {str(node.id) for node in all_nodes}
    knowledge_nodes = [node for node in all_nodes if _is_valid_knowledge_node(node)]

    from models.problem_set import ProblemSet
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_problem_content_node_id,
        load_course_problem_bindings,
        set_course_problem_chapter,
    )

    problems_stmt = (
        select(PracticeProblem, ProblemSet)
        .outerjoin(ProblemSet, PracticeProblem.problem_set_id == ProblemSet.id)
        .where(
            course_visible_problem_filter(course_id),
            PracticeProblem.is_archived.is_(False),
            PracticeProblem.is_diagnostic.is_(False),
        )
    )
    if target_problem_ids is not None:
        problems_stmt = problems_stmt.where(PracticeProblem.id.in_(target_problem_ids))
    problems_result = await db.execute(
        problems_stmt.order_by(PracticeProblem.order_index, PracticeProblem.created_at)
    )
    problem_pairs = list(problems_result.all())
    problems = [p for p, _ps in problem_pairs]
    ps_by_pid = {p.id: ps for p, ps in problem_pairs}
    bindings_by_pid = await load_course_problem_bindings(db, course_id, [p.id for p in problems])

    flashcard_batches = (
        []
        if target_problem_ids is not None
        else await list_course_active_flashcard_batches(
            db,
            course_id=course_id,
            user_id=user_id,
        )
    )

    problems_unchanged = 0
    problem_candidates: list[tuple[PracticeProblem, bool, bool]] = []  # (problem, is_stale_orphan, was_valid)
    for problem in problems:
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        assign_source = meta.get("chapter_assignment_source")
        eff_nid = effective_problem_content_node_id(course_id, problem, bindings_by_pid.get(problem.id))
        has_valid = eff_nid is not None and eff_nid in all_existing_node_ids
        is_stale = eff_nid is not None and eff_nid not in all_existing_node_ids

        if has_valid:
            if mode == "unassigned_only" or (assign_source == "manual" and not override_manual):
                problems_unchanged += 1
                continue
            problem_candidates.append((problem, False, True))
        else:
            problem_candidates.append((problem, is_stale, False))

    flashcards_unchanged = 0
    # (batch, card_index, card, is_stale_orphan, was_valid)
    card_candidates: list[tuple[Any, int, dict[str, Any], bool, bool]] = []
    stale_metadata_batches: list[Any] = []
    for batch in flashcard_batches:
        raw_batch_nid = asset_metadata_dict(batch).get("content_node_id")
        if raw_batch_nid is not None:
            cleaned_bnid = str(raw_batch_nid).strip()
            if cleaned_bnid and cleaned_bnid not in all_existing_node_id_strs:
                stale_metadata_batches.append(batch)

        for card_idx, card in iter_active_cards(batch):
            resolved_nid = resolve_card_node_id(card, batch)
            has_valid = resolved_nid is not None and resolved_nid in all_existing_node_id_strs
            is_stale = resolved_nid is not None and resolved_nid not in all_existing_node_id_strs
            assign_source = card.get("chapter_assignment_source")

            if has_valid:
                if mode == "unassigned_only" or assign_source == "manual":
                    flashcards_unchanged += 1
                    continue
                card_candidates.append((batch, card_idx, card, False, True))
            else:
                card_candidates.append((batch, card_idx, card, is_stale, False))

    # 0 候选早退：无待匹配项且无悬空批次元数据，零 LLM 调用、零写操作
    if not problem_candidates and not card_candidates and not stale_metadata_batches:
        return {
            "problems_assigned": 0,
            "problems_still_unassigned": 0,
            "problems_unchanged": problems_unchanged,
            "flashcards_assigned": 0,
            "flashcards_still_unassigned": 0,
            "flashcards_unchanged": flashcards_unchanged,
            "knowledge_node_count": len(knowledge_nodes),
        }

    # 阶段 2：无写锁批量语义匹配
    assignable_items: list[AssignableItem] = []
    for problem, _is_stale, _was_valid in problem_candidates:
        kps = list(problem.knowledge_points) if isinstance(problem.knowledge_points, list) else []
        meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
        if meta.get("core_concept") and str(meta["core_concept"]) not in kps:
            kps.append(str(meta["core_concept"]))
        assignable_items.append(
            AssignableItem(
                item_id=f"p:{problem.id}",
                kind="problem",
                text=problem.question or "",
                answer=problem.correct_answer,
                knowledge_points=kps,
            )
        )

    for batch, card_idx, card, _is_stale, _was_valid in card_candidates:
        kps = card.get("knowledge_points") or card.get("concepts") or []
        if isinstance(kps, str):
            kps = [kps]
        front = str(card.get("front") or "")
        back = str(card.get("back") or "")
        assignable_items.append(
            AssignableItem(
                item_id=f"c:{batch.batch_id}:{card_idx}",
                kind="flashcard",
                text=front,
                answer=back,
                knowledge_points=[str(k) for k in kps if str(k or "").strip()],
            )
        )

    matched_map = (
        await match_items_to_chapters(assignable_items, knowledge_nodes, use_llm=use_llm)
        if knowledge_nodes
        else {}
    )

    # 阶段 3：短事务回写（外部挂载题只写 CourseProblemBinding，不篡改原作者题目）
    problems_assigned = 0
    problems_still_unassigned = 0
    for problem, is_stale, was_valid in problem_candidates:
        ps = ps_by_pid.get(problem.id)
        can_edit_prob = (
            (ps.owner_id == user_id and not ps.is_archived)
            if ps is not None
            else (problem.course_id == course_id)
        )
        new_node_id = matched_map.get(f"p:{problem.id}")
        if new_node_id is not None:
            await set_course_problem_chapter(
                db,
                course_id=course_id,
                problem=problem,
                content_node_id=new_node_id,
                user_can_edit_problem=can_edit_prob,
                assignment_source="auto",
            )
            problems_assigned += 1
        else:
            if target_problem_ids is not None and was_valid and not is_stale:
                # 定向重匹配未命中时保留原有效章节，避免因 LLM 异常或拿不准误清空
                problems_unchanged += 1
            else:
                if is_stale or was_valid:
                    await set_course_problem_chapter(
                        db,
                        course_id=course_id,
                        problem=problem,
                        content_node_id=None,
                        user_can_edit_problem=can_edit_prob,
                        assignment_source="auto",
                    )
                problems_still_unassigned += 1

    cards_by_batch: dict[uuid.UUID, list[tuple[Any, int, dict[str, Any], bool, bool]]] = {}
    for entry in card_candidates:
        cards_by_batch.setdefault(entry[0].batch_id, []).append(entry)
    for batch in stale_metadata_batches:
        cards_by_batch.setdefault(batch.batch_id, [])

    batch_lookup = {batch.batch_id: batch for batch in flashcard_batches}
    stale_batch_ids = {batch.batch_id for batch in stale_metadata_batches}

    flashcards_assigned = 0
    flashcards_still_unassigned = 0
    for batch_id, entries in cards_by_batch.items():
        batch = batch_lookup[batch_id]
        content, raw_cards = extract_asset_content_and_cards(batch)
        cards_copy = list(raw_cards)
        batch_is_stale = batch_id in stale_batch_ids
        batch_mutated = batch_is_stale
        clear_batch_meta = batch_is_stale

        for _batch, card_idx, card, is_stale, was_valid in entries:
            new_node_id = matched_map.get(f"c:{batch_id}:{card_idx}")
            if new_node_id is not None:
                cards_copy[card_idx] = {
                    **card,
                    "content_node_id": str(new_node_id),
                    "chapter_assignment_source": "auto",
                }
                batch_mutated = True
                clear_batch_meta = True
                flashcards_assigned += 1
            else:
                if is_stale or was_valid or "content_node_id" not in card:
                    cards_copy[card_idx] = {
                        **card,
                        "content_node_id": None,
                        "chapter_assignment_source": "auto",
                    }
                    batch_mutated = True
                    clear_batch_meta = True
                flashcards_still_unassigned += 1

        if batch_mutated:
            write_flashcard_batch_updates(
                batch,
                content=content,
                cards_copy=cards_copy,
                clear_batch_node_id=clear_batch_meta,
                backfill_batch_node_id=not batch_is_stale,
            )

    return {
        "problems_assigned": problems_assigned,
        "problems_still_unassigned": problems_still_unassigned,
        "problems_unchanged": problems_unchanged,
        "flashcards_assigned": flashcards_assigned,
        "flashcards_still_unassigned": flashcards_still_unassigned,
        "flashcards_unchanged": flashcards_unchanged,
        "knowledge_node_count": len(knowledge_nodes),
    }
