"""导入原题 ↔ 课程笔记覆盖核对服务（批量 LLM 语义优先 + 增强离线兜底）。

核心职责：
1. 真实 LLM 就绪时默认执行批量语义覆盖核对：基于课程真实知识节点原文判断同义表述与代码示例覆盖，
   采用短编号（N1..Nk）防 UUID 幻觉，并附带一句简洁判定依据；
2. 无 LLM / Mock / 异常时平滑降级为增强离线确定性匹配（支持复合考点词干 + 代码特征符共现）；
3. 默认排除 ``INFO_CATEGORIES``（考纲/日程/作业说明），防止非知识页造成误覆盖；
4. 支持用户一键裁决为「超纲（out_of_scope）」「漏记（missing_note）」或「人工确认已覆盖（covered）」；
5. 支持补写/同步笔记后批量重检，默认保留用户已标「超纲」的裁决。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import resolve_import_llm_concurrency
from libs.exceptions import ValidationError
from models.content import CourseContentTree, INFO_CATEGORIES
from models.practice import PracticeProblem
from services.llm.router import get_llm_client
from services.practice.source_policy import (
    USER_DECIDABLE_COVERAGE_STATUSES,
    extract_note_coverage,
    is_imported_problem,
)

logger = logging.getLogger(__name__)

_MAX_NOTES_CONTEXT_CHARS = 18000
_LLM_COVERAGE_BATCH_SIZE = 15
_LLM_COVERAGE_TIMEOUT_SECONDS = 45.0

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
_NOISE_LITERAL_RE = re.compile(
    r"(?:%[dfscx]|\\n|\.(?:dat|txt|csv|log|out)\b|cannot\s+open|enter\s+a\s+)",
    re.IGNORECASE,
)
_CODE_ANCHOR_RE = re.compile(r"'(?:\\[0ntr'\"\\])'|\\0|\b(?:malloc|free|scanf|printf|fopen|fclose|fputc|fgets|strlen|strcmp|strcpy|strcat|strstr|strchr|sizeof|struct|enum)\b")
_ZH_CONCEPT_SUFFIX_RE = re.compile(r"(?:结束符|终止符|结束标志|存储|概念|规则|原理|用法|操作|机制|特性|区别|条件|定义|语法)$")

_PLACEHOLDER_CONCEPTS = frozenset(
    {"", "n/a", "na", "none", "null", "unknown", "general concept", "concept", "topic"}
)

_LLM_COVERAGE_PROMPT = """You are a strict, evidence-based curriculum auditor checking whether each practice problem's core knowledge point(s) are ACTUALLY TAUGHT in the provided course notes.

Rules:
1. Judge ONLY against the provided course notes (N1, N2, ...). NEVER assume a concept is covered using outside knowledge.
2. Recognize semantic equivalence and different phrasing!
   - Example: If a problem tests "字符串结束符" / "字符串存储" with answer `'\\0'`, and note N6 explains "当一个字符数组的最后一项为 0 或 '\\0' 时意味着这个字符数组为字符串", then that concept IS COVERED by N6 even if the exact phrase "字符串结束符" never appears verbatim.
3. Do NOT mark a concept covered merely because a generic keyword (like `int`, `for`, `while`, `printf`) happens to appear incidentally in an unrelated code snippet without explaining the tested rule/behavior.
4. Status rule:
   - "covered": ALL core knowledge points required to solve this problem are genuinely explained in the notes.
   - "uncovered": At least one core knowledge point required to solve this problem is missing or only tangentially mentioned in the notes.
5. For each problem, return:
   - "problem_id": exact problem_id from input
   - "status": "covered" or "uncovered"
   - "matched_node_refs": list of matching note refs like ["N6"] (empty list if none; ONLY use refs present in the provided notes)
   - "matched_keywords": concise list of concepts that ARE covered in notes
   - "missing_concepts": concise list of core concepts NOT covered in notes (MUST be empty [] when status is "covered"; MUST be non-empty when status is "uncovered")
   - "reason": one short sentence (<= 30 Chinese chars or <= 20 English words, matching the problem language) explaining the verdict based on the notes.

Output ONLY a valid JSON array matching the input problems."""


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


def _extract_code_anchors(problem: PracticeProblem) -> list[str]:
    """从题干与标准答案中提取高区分度代码锚点（如 `'\\0'`、`malloc`、`fopen`）。"""
    blob = f"{problem.question or ''}\n{problem.correct_answer or ''}"
    anchors: list[str] = []
    seen: set[str] = set()
    for match in _CODE_ANCHOR_RE.findall(blob):
        low = match.lower()
        if low not in seen:
            seen.add(low)
            anchors.append(low)
    return anchors


def _concept_matches_node(
    concept: str,
    norm_text: str,
    compact_text: str,
    code_anchors: Sequence[str],
) -> bool:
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

    # 离线语义共现兜底：如考点为「字符串结束符」/「字符串存储」，拆出词干「字符串」
    # 且同节点内同时出现题干/答案中的高区分度代码锚点（如 '\0'），判定该节点覆盖了该考点
    if code_anchors:
        stem = _ZH_CONCEPT_SUFFIX_RE.sub("", compact_concept).strip()
        if len(stem) >= 2 and stem in compact_text:
            if any(anchor in norm_text or _compact_text(anchor) in compact_text for anchor in code_anchors):
                return True

    return False


def evaluate_note_coverage(
    problem: PracticeProblem,
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    checked_at: str | None = None,
) -> dict[str, Any]:
    """纯离线计算：评估单道题目相对于课程知识节点的覆盖情况（作为无 LLM 时的确定性兜底）。"""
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

    code_anchors = _extract_code_anchors(problem)
    matched_node_ids: list[str] = []
    matched_node_titles: list[str] = []
    seen_nodes: set[str] = set()
    matched_keywords: list[str] = []
    missing_concepts: list[str] = []

    for concept in concepts:
        concept_hit = False
        for node, norm, compact in prepared_nodes:
            if _concept_matches_node(concept, norm, compact, code_anchors):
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


def _build_notes_context(
    problems: Sequence[PracticeProblem],
    knowledge_nodes: Sequence[CourseContentTree],
) -> tuple[str, dict[str, CourseContentTree]]:
    """构造带短编号（N1..Nk）的课程笔记上下文，超长时按相关性召回全文并保留全部目录。"""
    non_empty = [
        node for node in knowledge_nodes
        if (node.title or "").strip() or (node.content or "").strip()
    ]
    ref_map: dict[str, CourseContentTree] = {
        f"N{idx}": node for idx, node in enumerate(non_empty, start=1)
    }

    full_blocks: list[str] = []
    total_chars = 0
    for ref, node in ref_map.items():
        title = (node.title or "").strip()
        content = (node.content or "").strip()
        block = f"[{ref}] {title}\n{content}" if content else f"[{ref}] {title}"
        full_blocks.append(block)
        total_chars += len(block) + 2

    if total_chars <= _MAX_NOTES_CONTEXT_CHARS:
        return "\n\n".join(full_blocks), ref_map

    # 超长课程笔记：收集本批次题目的关键词与代码锚点，按匹配度选 Top-20 节点给全文，其余只给标题目录
    query_terms: set[str] = set()
    for p in problems:
        concepts, _ = extract_candidate_concepts(p)
        for c in concepts:
            query_terms.add(_compact_text(c))
            stem = _ZH_CONCEPT_SUFFIX_RE.sub("", _compact_text(c))
            if len(stem) >= 2:
                query_terms.add(stem)
        for anchor in _extract_code_anchors(p):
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

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected_refs = {ref for _score, ref, _node in scored[:20]}

    toc_lines = [f"- [{ref}] {(node.title or '').strip()}" for ref, node in ref_map.items()]
    sections = ["=== Course Notes Outline ===\n" + "\n".join(toc_lines), "=== Relevant Note Excerpts ==="]
    used_chars = sum(len(s) for s in sections)
    for _score, ref, node in scored:
        if ref not in selected_refs:
            continue
        title = (node.title or "").strip()
        content = (node.content or "").strip()
        if not content:
            continue
        snippet = content[:900]
        block = f"[{ref}] {title}\n{snippet}"
        if used_chars + len(block) > _MAX_NOTES_CONTEXT_CHARS:
            break
        sections.append(block)
        used_chars += len(block) + 2

    return "\n\n".join(sections), ref_map


async def _evaluate_batch_with_llm(
    problems: Sequence[PracticeProblem],
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    checked_at: str,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[uuid.UUID, dict[str, Any]] | None:
    """用真实 LLM 并发分批做语义覆盖核对；单批超时/异常仅该批回退离线，绝不作废其他成功批次。"""
    try:
        client = get_llm_client()
    except Exception:
        return None
    if (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    ):
        return None

    notes_context, ref_map = _build_notes_context(problems, knowledge_nodes)
    if not ref_map:
        return None

    from libs.text_utils import parse_llm_json

    sem = (
        semaphore
        if semaphore is not None
        else asyncio.Semaphore(resolve_import_llm_concurrency(max_concurrency))
    )
    batches = [
        problems[start : start + _LLM_COVERAGE_BATCH_SIZE]
        for start in range(0, len(problems), _LLM_COVERAGE_BATCH_SIZE)
    ]
    # 将跨批不变的课程笔记放入 system_prompt 固定前缀以吃满 Prompt Caching（100% 保持 LLM 裁决）
    effective_system_prompt = f"{_LLM_COVERAGE_PROMPT}\n\n{notes_context}"

    async def _run_batch(batch: Sequence[PracticeProblem]) -> dict[uuid.UUID, dict[str, Any]]:
        batch_problem_by_str_id = {str(p.id): p for p in batch}
        problems_payload = [
            {
                "problem_id": str(p.id),
                "question_type": p.question_type,
                "question": (p.question or "")[:600],
                "correct_answer": (p.correct_answer or "")[:200] if p.correct_answer else None,
                "knowledge_points": p.knowledge_points or [],
            }
            for p in batch
        ]
        user_msg = (
            f"=== Practice Problems to Audit ===\n"
            f"{json.dumps(problems_payload, ensure_ascii=False)}"
        )

        try:
            async with sem:
                raw, _ = await asyncio.wait_for(
                    client.chat(effective_system_prompt, user_msg),
                    timeout=_LLM_COVERAGE_TIMEOUT_SECONDS,
                )
        except Exception as exc:
            logger.warning("Semantic note coverage LLM call failed (%s), falling back to rules for batch", type(exc).__name__)
            return {}

        parsed = parse_llm_json(raw) if isinstance(raw, str) else None
        if isinstance(parsed, dict):
            for key in ("items", "results", "problems"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
        if not isinstance(parsed, list):
            logger.warning("Semantic note coverage returned non-list payload, falling back to rules for batch")
            return {}

        batch_results: dict[uuid.UUID, dict[str, Any]] = {}
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            pid_str = str(entry.get("problem_id") or "").strip()
            prob = batch_problem_by_str_id.get(pid_str)
            if prob is None:
                continue

            status = str(entry.get("status") or "").strip().lower()
            if status not in {"covered", "uncovered"}:
                continue

            # 严格校验短索引，绝不接受模型编造的节点 ID
            raw_refs = entry.get("matched_node_refs") or entry.get("matched_node_ids") or []
            matched_ids: list[str] = []
            matched_titles: list[str] = []
            seen_ids: set[str] = set()
            if isinstance(raw_refs, list):
                for raw_ref in raw_refs:
                    ref_key = str(raw_ref or "").strip().upper()
                    node = ref_map.get(ref_key)
                    if node is not None:
                        nid = str(node.id)
                        if nid not in seen_ids:
                            seen_ids.add(nid)
                            matched_ids.append(nid)
                            matched_titles.append(node.title or "")

            matched_kws = [
                str(k).strip()
                for k in (entry.get("matched_keywords") or [])
                if str(k or "").strip()
            ][:8]
            missing = [
                str(k).strip()
                for k in (entry.get("missing_concepts") or [])
                if str(k or "").strip()
            ][:8]

            # 事实一致性防护：如果声称 covered 却未引用任何有效笔记节点，回退为 uncovered
            if status == "covered" and not matched_ids:
                status = "uncovered"
            if status == "covered":
                missing = []

            reason = str(entry.get("reason") or "").strip()[:160] or None

            batch_results[prob.id] = {
                "status": status,
                "matched_node_ids": matched_ids[:10],
                "matched_node_titles": matched_titles[:10],
                "matched_keywords": matched_kws,
                "missing_concepts": missing,
                "checked_at": checked_at,
                "user_confirmed_at": None,
                "note": reason,
            }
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

    results: dict[uuid.UUID, dict[str, Any]] = {}
    for bmap in batch_maps:
        results.update(bmap)
    return results


async def evaluate_problems_note_coverage(
    problems: Sequence[PracticeProblem],
    knowledge_nodes: Sequence[CourseContentTree],
    *,
    use_llm: bool = True,
    checked_at: str | None = None,
    max_concurrency: int | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[uuid.UUID, dict[str, Any]]:
    """批量评估一组题目相对课程知识节点的覆盖情况（空正文目录短路零 LLM，有正文时并发 LLM 语义优先）。"""
    timestamp = checked_at or _utcnow_iso()
    if not problems:
        return {}

    has_note_body = any(bool((node.content or "").strip()) for node in knowledge_nodes)
    llm_results: dict[uuid.UUID, dict[str, Any]] | None = None
    if use_llm and knowledge_nodes and has_note_body:
        llm_results = await _evaluate_batch_with_llm(
            problems,
            knowledge_nodes,
            checked_at=timestamp,
            max_concurrency=max_concurrency,
            semaphore=semaphore,
        )

    final: dict[uuid.UUID, dict[str, Any]] = {}
    for problem in problems:
        if llm_results and problem.id in llm_results:
            final[problem.id] = llm_results[problem.id]
        else:
            final[problem.id] = evaluate_note_coverage(
                problem,
                knowledge_nodes,
                checked_at=timestamp,
            )
    return final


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
        .where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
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
    use_llm: bool = True,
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
    candidates: list[tuple[PracticeProblem, dict[str, Any] | None]] = []

    for problem in problems:
        existing = extract_note_coverage(problem.problem_metadata)
        if (
            not include_out_of_scope
            and existing is not None
            and existing.get("status") == "out_of_scope"
        ):
            counts["skipped_out_of_scope"] += 1
            continue
        candidates.append((problem, existing))

    coverage_map = await evaluate_problems_note_coverage(
        [p for p, _ in candidates],
        knowledge_nodes,
        use_llm=use_llm,
        checked_at=now_iso,
    )

    updated_items: list[dict[str, Any]] = []
    for problem, existing in candidates:
        coverage = coverage_map[problem.id]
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
