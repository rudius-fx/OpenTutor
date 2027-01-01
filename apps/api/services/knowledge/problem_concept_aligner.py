"""题目 → 概念规范名对齐服务与出题概念约束工具。

解决历史题目自由文本 ``knowledge_points`` 与课程规范 ``KnowledgeNode`` 名称偏差导致
概念级 FSRS 无法命中题目的问题，并在后续出题时注入本课已有概念白名单提示，防止再漂移。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.content import CourseContentTree
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.practice import PracticeProblem
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.llm.router import get_llm_client
from services.loom_mastery import extract_problem_concept_names

logger = logging.getLogger(__name__)

_ALIGN_SYSTEM_PROMPT = """You are aligning practice questions to an existing canonical list of course concepts.

For each question, pick 1 to 3 concepts STRICTLY from the provided candidate concept list.
Put the PRIMARY concept tested by the question FIRST.

Rules:
1. You MUST ONLY return exact strings that appear verbatim in the candidate concept list.
2. NEVER invent, paraphrase, shorten, or translate concept names.
3. If a question genuinely does not test ANY concept in the candidate list, return an empty list [].
4. Output ONLY a valid JSON array with no markdown commentary:
[
  {"problem_id": "<uuid>", "concepts": ["Exact Concept Name 1", "Exact Concept Name 2"]}
]
"""


async def load_course_concept_map(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    max_per_node: int = 30,
) -> tuple[list[str], dict[uuid.UUID, list[str]]]:
    """一次性查询本课所有概念名及按内容节点聚合的概念列表（供并发出题前安全只读加载）。"""
    nodes = (
        await db.execute(
            select(KnowledgeNode)
            .where(KnowledgeNode.course_id == course_id)
            .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.id.asc())
        )
    ).scalars().all()
    if not nodes:
        return [], {}

    all_names: list[str] = []
    node_by_id: dict[uuid.UUID, KnowledgeNode] = {}
    by_cnode: dict[uuid.UUID, list[str]] = {}
    for kn in nodes:
        all_names.append(kn.name)
        node_by_id[kn.id] = kn
        if kn.content_node_id is not None:
            by_cnode.setdefault(kn.content_node_id, []).append(kn.name)

    anchors = (
        await db.execute(
            select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id.in_(list(node_by_id.keys())))
        )
    ).scalars().all()
    for anchor in anchors:
        kn = node_by_id.get(anchor.knowledge_node_id)
        if kn is not None:
            bucket = by_cnode.setdefault(anchor.content_node_id, [])
            if kn.name not in bucket:
                bucket.append(kn.name)

    for cid, names in by_cnode.items():
        by_cnode[cid] = names[:max_per_node]
    return all_names, by_cnode


def select_prompt_concepts_for_node(
    all_names: list[str],
    by_cnode: dict[uuid.UUID, list[str]],
    content_node_id: uuid.UUID | None,
    *,
    max_concepts: int = 40,
) -> list[str]:
    """为指定内容节点挑选优先概念列表（本节点/锚点概念在前，全课其他概念补足上限）。"""
    if not all_names:
        return []
    ordered: list[str] = []
    seen: set[str] = set()
    if content_node_id is not None:
        for name in by_cnode.get(content_node_id, []):
            if name not in seen:
                seen.add(name)
                ordered.append(name)
    for name in all_names:
        if len(ordered) >= max_concepts:
            break
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered[:max_concepts]


def format_known_concepts_prompt_hint(concept_names: list[str]) -> str:
    """构造注入到出题 prompt 的已有规范概念白名单提示。"""
    cleaned = [str(n).strip() for n in concept_names if str(n or "").strip()]
    if not cleaned:
        return ""
    joined = ", ".join(f'"{name}"' for name in cleaned[:40])
    return (
        "\n\n[CANONICAL COURSE CONCEPTS — REQUIRED TAG ALIGNMENT]\n"
        "This course already has canonical concept nodes. For `knowledge_points`, "
        "you MUST reuse exact names from this list whenever applicable (put the primary tested concept FIRST):\n"
        f"[{joined}]"
    )


def _parse_json_array(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return []
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


async def align_course_problems_to_concepts(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    dry_run: bool = False,
    batch_size: int = 20,
) -> dict[str, Any]:
    """将课程内未精确命中 KnowledgeNode 的活跃题目批量对齐到本课规范概念名。

    - 已精确命中（``knowledge_points[0]`` 命中本课 ``KnowledgeNode.canonical_name``）的题目跳过，保证幂等；
    - 严格白名单校验：丢弃任何不在本课 ``KnowledgeNode`` 集合内的 LLM 输出；
    - 同步更新关联 ``WrongAnswer.knowledge_points`` 快照，保证错题本与题库标签一致。
    """
    nodes = (
        await db.execute(
            select(KnowledgeNode)
            .where(KnowledgeNode.course_id == course_id)
            .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.id.asc())
        )
    ).scalars().all()
    if not nodes:
        return {
            "course_id": str(course_id),
            "dry_run": dry_run,
            "knowledge_nodes": 0,
            "active_problems": 0,
            "already_aligned": 0,
            "aligned": 0,
            "unmatched": 0,
            "wrong_answers_updated": 0,
            "changes": [],
        }

    canon_to_exact: dict[str, str] = {}
    all_names: list[str] = []
    node_by_id: dict[uuid.UUID, KnowledgeNode] = {}
    by_cnode: dict[uuid.UUID, list[str]] = {}
    for kn in nodes:
        node_by_id[kn.id] = kn
        all_names.append(kn.name)
        canon = kn.canonical_name or canonicalize_concept_name(kn.name)
        if canon and canon not in canon_to_exact:
            canon_to_exact[canon] = kn.name
        if kn.content_node_id is not None:
            by_cnode.setdefault(kn.content_node_id, []).append(kn.name)

    anchors = (
        await db.execute(
            select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id.in_(list(node_by_id.keys())))
        )
    ).scalars().all()
    for anchor in anchors:
        kn = node_by_id.get(anchor.knowledge_node_id)
        if kn is not None:
            bucket = by_cnode.setdefault(anchor.content_node_id, [])
            if kn.name not in bucket:
                bucket.append(kn.name)

    content_titles = {
        row[0]: row[1]
        for row in (
            await db.execute(
                select(CourseContentTree.id, CourseContentTree.title).where(
                    CourseContentTree.course_id == course_id
                )
            )
        ).all()
    }

    problems = (
        await db.execute(
            select(PracticeProblem).where(
                PracticeProblem.course_id == course_id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalars().all()

    already_aligned = 0
    to_align: list[PracticeProblem] = []
    for p in problems:
        kps = extract_problem_concept_names(p.knowledge_points)
        if kps and canonicalize_concept_name(kps[0]) in canon_to_exact:
            already_aligned += 1
        else:
            to_align.append(p)

    aligned_count = 0
    unmatched_count = 0
    wrong_answers_updated = 0
    changes: list[dict[str, Any]] = []

    if to_align:
        client = get_llm_client()
        # 阶段 1：无写锁完成全部批次 LLM 概念对齐推断
        all_mapped: dict[str, list[str]] = {}
        for offset in range(0, len(to_align), max(1, batch_size)):
            batch = to_align[offset : offset + max(1, batch_size)]
            prioritized_candidates: list[str] = []
            seen_cands: set[str] = set()
            for p in batch:
                if p.content_node_id is not None:
                    for name in by_cnode.get(p.content_node_id, []):
                        if name not in seen_cands:
                            seen_cands.add(name)
                            prioritized_candidates.append(name)
            for name in all_names:
                if name not in seen_cands:
                    seen_cands.add(name)
                    prioritized_candidates.append(name)

            payload_items = [
                {
                    "problem_id": str(p.id),
                    "chapter": content_titles.get(p.content_node_id, "") if p.content_node_id else "",
                    "existing_tags": extract_problem_concept_names(p.knowledge_points),
                    "question": (p.question or "")[:400],
                }
                for p in batch
            ]

            user_msg = (
                "Candidate canonical concepts (ONLY pick verbatim strings from this list):\n"
                f"{json.dumps(prioritized_candidates, ensure_ascii=False)}\n\n"
                "Questions to align:\n"
                f"{json.dumps(payload_items, ensure_ascii=False, indent=2)}"
            )
            raw_resp, _ = await client.chat(_ALIGN_SYSTEM_PROMPT, user_msg)
            parsed = _parse_json_array(raw_resp)

            for entry in parsed:
                pid_str = str(entry.get("problem_id") or "").strip()
                raw_concepts = entry.get("concepts")
                if not pid_str or not isinstance(raw_concepts, list):
                    continue
                valid_exact: list[str] = []
                seen_exact: set[str] = set()
                for cand in raw_concepts:
                    canon = canonicalize_concept_name(str(cand or ""))
                    exact = canon_to_exact.get(canon)
                    if exact and exact not in seen_exact:
                        seen_exact.add(exact)
                        valid_exact.append(exact)
                    if len(valid_exact) >= 3:
                        break
                if valid_exact:
                    all_mapped[pid_str] = valid_exact

        # 阶段 2：单次短事务批量落库 PracticeProblem 与关联 WrongAnswer（彻底消除 N+1 与持锁等 LLM）
        updated_concepts_by_pid: dict[uuid.UUID, list[str]] = {}
        for p in to_align:
            pid_str = str(p.id)
            new_concepts = all_mapped.get(pid_str)
            if not new_concepts:
                unmatched_count += 1
                continue

            old_kps = list(p.knowledge_points or []) if isinstance(p.knowledge_points, list) else []
            p.knowledge_points = list(new_concepts)
            aligned_count += 1
            updated_concepts_by_pid[p.id] = list(new_concepts)
            changes.append(
                {
                    "problem_id": pid_str,
                    "old_knowledge_points": old_kps,
                    "new_knowledge_points": list(new_concepts),
                }
            )

        if updated_concepts_by_pid:
            updated_pids = list(updated_concepts_by_pid.keys())
            for chunk_start in range(0, len(updated_pids), 500):
                pid_chunk = updated_pids[chunk_start : chunk_start + 500]
                wa_rows = (
                    await db.execute(
                        select(WrongAnswer).where(WrongAnswer.problem_id.in_(pid_chunk))
                    )
                ).scalars().all()
                for wa in wa_rows:
                    new_kps = updated_concepts_by_pid.get(wa.problem_id)
                    if new_kps is not None:
                        wa.knowledge_points = list(new_kps)
                        wrong_answers_updated += 1

        await db.flush()

    if dry_run:
        await db.rollback()
    else:
        await db.commit()

    return {
        "course_id": str(course_id),
        "dry_run": dry_run,
        "knowledge_nodes": len(nodes),
        "active_problems": len(problems),
        "already_aligned": already_aligned,
        "aligned": aligned_count,
        "unmatched": unmatched_count,
        "wrong_answers_updated": wrong_answers_updated,
        "changes": changes,
    }
