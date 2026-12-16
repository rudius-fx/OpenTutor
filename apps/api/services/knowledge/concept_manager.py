"""M1b 概念观测与 D7 概念管理服务（列表+指标、改名、多源安全合并、显式删除）。"""

from __future__ import annotations

import uuid
from typing import Iterable

from sqlalchemy import delete as sa_delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.content import CourseContentTree
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptAnchor, ConceptMastery, KnowledgeEdge, KnowledgeNode
from models.practice import PracticeProblem
from services.knowledge.concept_extractor import (
    canonicalize_concept_name,
    needs_concept_extraction,
)


def _rewrite_knowledge_points(
    raw_points,
    *,
    old_canonicals: set[str],
    new_name: str,
) -> tuple[list, bool]:
    """按 canonical 名替换 knowledge_points 列表并去重保序，返回 ``(new_list, changed)``。

    始终构造全新 list 对象以保证 SQLAlchemy 脏字段追踪生效，并容错非字符串项。
    """
    if not isinstance(raw_points, list) or not raw_points:
        return (list(raw_points) if isinstance(raw_points, list) else []), False

    new_canon = canonicalize_concept_name(new_name)
    out: list = []
    seen_str_canonicals: set[str] = set()
    changed = False

    for item in raw_points:
        if not isinstance(item, str):
            out.append(item)
            continue
        item_canon = canonicalize_concept_name(item)
        if item_canon in old_canonicals:
            changed = True
            if new_canon and new_canon not in seen_str_canonicals:
                out.append(new_name)
                seen_str_canonicals.add(new_canon)
        else:
            if item_canon:
                if item_canon in seen_str_canonicals:
                    changed = True
                    continue
                seen_str_canonicals.add(item_canon)
            out.append(item)

    return out, changed


async def _sync_problem_and_wrong_answer_tags(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    old_canonicals: set[str],
    new_name: str,
) -> tuple[int, int]:
    """同步重写本课程 PracticeProblem 与 WrongAnswer 中的 knowledge_points 快照。"""
    problems_updated = 0
    problems = (
        await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course_id))
    ).scalars().all()
    for prob in problems:
        updated_list, changed = _rewrite_knowledge_points(
            prob.knowledge_points,
            old_canonicals=old_canonicals,
            new_name=new_name,
        )
        if changed:
            prob.knowledge_points = updated_list
            problems_updated += 1

    wrong_answers_updated = 0
    wrong_answers = (
        await db.execute(select(WrongAnswer).where(WrongAnswer.course_id == course_id))
    ).scalars().all()
    for wa in wrong_answers:
        updated_list, changed = _rewrite_knowledge_points(
            wa.knowledge_points,
            old_canonicals=old_canonicals,
            new_name=new_name,
        )
        if changed:
            wa.knowledge_points = updated_list
            wrong_answers_updated += 1

    return problems_updated, wrong_answers_updated


async def list_course_concepts_with_metrics(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    user_id: uuid.UUID,
) -> dict:
    """列出课程全部概念（含多锚点、掌握度、关联题目数）及 §5 观测指标。"""
    nodes = (
        await db.execute(
            select(KnowledgeNode)
            .where(KnowledgeNode.course_id == course_id)
            .order_by(KnowledgeNode.created_at.asc(), KnowledgeNode.name.asc())
        )
    ).scalars().all()

    node_ids = [n.id for n in nodes]
    canon_to_node_ids: dict[str, list[uuid.UUID]] = {}
    for n in nodes:
        canon = n.canonical_name or canonicalize_concept_name(n.name)
        if canon:
            canon_to_node_ids.setdefault(canon, []).append(n.id)

    # 加载活跃锚点（过滤软退役内容节点）
    anchors_by_kn: dict[uuid.UUID, list[dict]] = {nid: [] for nid in node_ids}
    if node_ids:
        anchor_rows = (
            await db.execute(
                select(ConceptAnchor, CourseContentTree.title)
                .join(CourseContentTree, ConceptAnchor.content_node_id == CourseContentTree.id)
                .where(
                    ConceptAnchor.knowledge_node_id.in_(node_ids),
                    CourseContentTree.retired_at.is_(None),
                )
                .order_by(ConceptAnchor.is_primary.desc(), ConceptAnchor.created_at.asc())
            )
        ).all()
        for anc, chapter_title in anchor_rows:
            anchors_by_kn.setdefault(anc.knowledge_node_id, []).append(
                {
                    "id": str(anc.id),
                    "content_node_id": str(anc.content_node_id),
                    "chapter_title": chapter_title,
                    "source_anchor": anc.source_anchor,
                    "is_primary": bool(anc.is_primary),
                }
            )

    # 加载当前用户掌握度
    mastery_by_kn: dict[uuid.UUID, ConceptMastery] = {}
    if node_ids:
        mastery_rows = (
            await db.execute(
                select(ConceptMastery).where(
                    ConceptMastery.user_id == user_id,
                    ConceptMastery.knowledge_node_id.in_(node_ids),
                )
            )
        ).scalars().all()
        mastery_by_kn = {m.knowledge_node_id: m for m in mastery_rows}

    # 计算 §5 观测指标：每概念关联活跃题数 & 无概念归属活跃题数
    active_problems = (
        await db.execute(
            select(PracticeProblem.id, PracticeProblem.knowledge_points).where(
                PracticeProblem.course_id == course_id,
                PracticeProblem.is_archived.is_(False),
            )
        )
    ).all()

    problem_count_by_kn: dict[uuid.UUID, int] = {nid: 0 for nid in node_ids}
    problems_without_concept = 0
    for _pid, kp_list in active_problems:
        matched_kn_ids: set[uuid.UUID] = set()
        if isinstance(kp_list, list):
            for kp in kp_list:
                if isinstance(kp, str):
                    c = canonicalize_concept_name(kp)
                    for kn_id in canon_to_node_ids.get(c, ()):
                        matched_kn_ids.add(kn_id)
        if not matched_kn_ids:
            problems_without_concept += 1
        else:
            for kn_id in matched_kn_ids:
                problem_count_by_kn[kn_id] = problem_count_by_kn.get(kn_id, 0) + 1

    # 未抽取内容节点数（复用与抽取器完全一致的判定纯函数）
    active_content_nodes = (
        await db.execute(
            select(CourseContentTree).where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
        )
    ).scalars().all()
    unextracted_content_nodes = sum(
        1 for cn in active_content_nodes if needs_concept_extraction(cn, force=False)
    )

    items: list[dict] = []
    concepts_without_problem = 0
    for n in nodes:
        prob_cnt = problem_count_by_kn.get(n.id, 0)
        if prob_cnt == 0:
            concepts_without_problem += 1
        mastery = mastery_by_kn.get(n.id)
        items.append(
            {
                "id": str(n.id),
                "name": n.name,
                "canonical_name": n.canonical_name or canonicalize_concept_name(n.name),
                "description": n.description,
                "content_node_id": str(n.content_node_id) if n.content_node_id else None,
                "anchors": anchors_by_kn.get(n.id, []),
                "problem_count": prob_cnt,
                "mastery": (
                    {
                        "mastery_score": round(mastery.mastery_score, 4),
                        "practice_count": mastery.practice_count,
                        "correct_count": mastery.correct_count,
                        "wrong_count": mastery.wrong_count,
                        "stability_days": round(mastery.stability_days, 2),
                        "next_review_at": mastery.next_review_at.isoformat() if mastery.next_review_at else None,
                    }
                    if mastery is not None
                    else None
                ),
                "created_at": n.created_at.isoformat() if n.created_at else None,
            }
        )

    return {
        "course_id": str(course_id),
        "concepts": items,
        "metrics": {
            "total_concepts": len(nodes),
            "concepts_without_problem": concepts_without_problem,
            "problems_without_concept": problems_without_concept,
            "total_active_problems": len(active_problems),
            "unextracted_content_nodes": unextracted_content_nodes,
        },
    }


async def rename_concept(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
    new_name: str,
    description: str | None = None,
) -> dict:
    """D7 概念改名/编辑：canonical 唯一校验（排除自身）+ 同步题目/错题快照。"""
    cleaned_name = (new_name or "").strip()
    new_canonical = canonicalize_concept_name(cleaned_name)
    if not cleaned_name or not new_canonical or len(cleaned_name) > 200:
        raise ValidationError("Invalid concept name")

    node = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id == concept_id,
                KnowledgeNode.course_id == course_id,
            )
        )
    ).scalar_one_or_none()
    if node is None:
        raise NotFoundError("Concept not found")

    other_nodes = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.course_id == course_id,
                KnowledgeNode.id != concept_id,
            )
        )
    ).scalars().all()
    for other in other_nodes:
        other_canon = other.canonical_name or canonicalize_concept_name(other.name)
        if other_canon == new_canonical:
            raise ConflictError(
                f"Concept '{other.name}' already exists in this course; use merge instead."
            )

    old_canonical = node.canonical_name or canonicalize_concept_name(node.name)
    old_name = node.name
    node.name = cleaned_name
    node.canonical_name = new_canonical
    if description is not None:
        node.description = description.strip()[:500] or None

    problems_updated = 0
    wrong_answers_updated = 0
    if old_name != cleaned_name:
        problems_updated, wrong_answers_updated = await _sync_problem_and_wrong_answer_tags(
            db,
            course_id=course_id,
            old_canonicals={old_canonical},
            new_name=cleaned_name,
        )

    await db.flush()
    return {
        "id": str(node.id),
        "old_name": old_name,
        "name": node.name,
        "canonical_name": node.canonical_name,
        "description": node.description,
        "problems_updated": problems_updated,
        "wrong_answers_updated": wrong_answers_updated,
    }


async def merge_concepts(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    source_ids: Iterable[uuid.UUID],
    target_id: uuid.UUID,
) -> dict:
    """D7 概念多源安全合并：锚点/边去重与断环、掌握度 UTC 聚合、快照同步，flush 后再删源节点。"""
    unique_source_ids = [sid for sid in dict.fromkeys(source_ids) if sid != target_id]
    if not unique_source_ids:
        raise ValidationError("At least one source_concept_id distinct from target_concept_id is required")

    target = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id == target_id,
                KnowledgeNode.course_id == course_id,
            )
        )
    ).scalar_one_or_none()
    if target is None:
        raise NotFoundError("Target concept not found")

    sources = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.course_id == course_id,
                KnowledgeNode.id.in_(unique_source_ids),
            )
        )
    ).scalars().all()
    if len(sources) != len(unique_source_ids):
        raise NotFoundError("One or more source concepts not found in this course")

    source_id_set = {s.id for s in sources}
    source_canonicals = {s.canonical_name or canonicalize_concept_name(s.name) for s in sources}
    if not target.canonical_name:
        target.canonical_name = canonicalize_concept_name(target.name)

    # 1. 合并 ConceptAnchor（维护 seen_content_node_ids 防多源冲突）
    target_anchors = (
        await db.execute(
            select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id == target_id)
        )
    ).scalars().all()
    seen_content_node_ids: set[uuid.UUID] = {a.content_node_id for a in target_anchors}

    source_anchors = (
        await db.execute(
            select(ConceptAnchor).where(ConceptAnchor.knowledge_node_id.in_(source_id_set))
        )
    ).scalars().all()
    anchors_moved = 0
    anchors_deduped = 0
    for anc in source_anchors:
        if anc.content_node_id in seen_content_node_ids:
            await db.delete(anc)
            anchors_deduped += 1
        else:
            anc.knowledge_node_id = target_id
            anc.is_primary = False
            seen_content_node_ids.add(anc.content_node_id)
            anchors_moved += 1
            if target.content_node_id is None:
                target.content_node_id = anc.content_node_id

    if target.content_node_id is None:
        for s in sources:
            if s.content_node_id is not None:
                target.content_node_id = s.content_node_id
                break

    await db.flush()

    # 2. 合并 KnowledgeEdge（先删自环与重复边 flush，再改绑，最后对 prerequisite 断环）
    involved_ids = source_id_set | {target_id}
    involved_edges = (
        await db.execute(
            select(KnowledgeEdge).where(
                or_(
                    KnowledgeEdge.source_id.in_(involved_ids),
                    KnowledgeEdge.target_id.in_(involved_ids),
                )
            )
        )
    ).scalars().all()

    seen_edge_keys: set[tuple[uuid.UUID, uuid.UUID, str]] = set()
    edges_to_delete: list[KnowledgeEdge] = []
    edges_to_rebind: list[tuple[KnowledgeEdge, uuid.UUID, uuid.UUID]] = []

    # 优先保留已经直接连在 target 上的边，再处理源边
    ordered_edges = sorted(
        involved_edges,
        key=lambda e: (e.source_id in source_id_set or e.target_id in source_id_set),
    )
    for edge in ordered_edges:
        new_src = target_id if edge.source_id in source_id_set else edge.source_id
        new_dst = target_id if edge.target_id in source_id_set else edge.target_id
        if new_src == new_dst:
            edges_to_delete.append(edge)
            continue
        key = (new_src, new_dst, edge.relation_type)
        if key in seen_edge_keys:
            edges_to_delete.append(edge)
            continue
        seen_edge_keys.add(key)
        if new_src != edge.source_id or new_dst != edge.target_id:
            edges_to_rebind.append((edge, new_src, new_dst))

    for edge in edges_to_delete:
        await db.delete(edge)
    await db.flush()

    for edge, new_src, new_dst in edges_to_rebind:
        edge.source_id = new_src
        edge.target_id = new_dst
    await db.flush()

    # 合并后对课程内所有 prerequisite 边做 DAG 断环校验
    from services.loom_graph import resolve_prerequisite_cycles

    course_kn_ids = set(
        (
            await db.execute(select(KnowledgeNode.id).where(KnowledgeNode.course_id == course_id))
        )
        .scalars()
        .all()
    ) - source_id_set
    prereq_edges = (
        await db.execute(
            select(KnowledgeEdge).where(
                KnowledgeEdge.relation_type == "prerequisite",
                KnowledgeEdge.source_id.in_(course_kn_ids),
                KnowledgeEdge.target_id.in_(course_kn_ids),
            )
        )
    ).scalars().all()
    cycles_broken = 0
    if prereq_edges:
        _cycles, broken = resolve_prerequisite_cycles(course_kn_ids, prereq_edges)
        for edge in broken:
            await db.delete(edge)
            cycles_broken += 1
        if broken:
            await db.flush()

    # 3. 合并 ConceptMastery（按 user_id 聚合多源 + 目标，统一 as_utc 比较时间，防除零）
    all_masteries = (
        await db.execute(
            select(ConceptMastery).where(ConceptMastery.knowledge_node_id.in_(involved_ids))
        )
    ).scalars().all()
    mastery_by_user: dict[uuid.UUID, list[ConceptMastery]] = {}
    for m in all_masteries:
        mastery_by_user.setdefault(m.user_id, []).append(m)

    masteries_merged = 0
    for _uid, rows in mastery_by_user.items():
        target_row = next((r for r in rows if r.knowledge_node_id == target_id), None)
        source_rows = [r for r in rows if r.knowledge_node_id != target_id]
        if not source_rows:
            continue

        if target_row is None:
            keeper = source_rows[0]
            rest = source_rows[1:]
        else:
            keeper = target_row
            rest = source_rows

        all_group = [keeper, *rest]
        total_practice = sum(r.practice_count for r in all_group)
        total_correct = sum(r.correct_count for r in all_group)
        total_wrong = sum(r.wrong_count for r in all_group)
        if total_practice > 0:
            weighted_score = (
                sum(r.mastery_score * r.practice_count for r in all_group) / total_practice
            )
        else:
            weighted_score = max(r.mastery_score for r in all_group)

        max_stability = max(r.stability_days for r in all_group)
        practiced_times = [as_utc(r.last_practiced_at) for r in all_group if r.last_practiced_at is not None]
        review_times = [as_utc(r.next_review_at) for r in all_group if r.next_review_at is not None]

        # 先删多余行 flush 再更新/改绑 keeper，防止唯一约束冲突
        for extra in rest:
            await db.delete(extra)
        await db.flush()

        keeper.knowledge_node_id = target_id
        keeper.practice_count = total_practice
        keeper.correct_count = total_correct
        keeper.wrong_count = total_wrong
        keeper.mastery_score = max(0.0, min(1.0, weighted_score))
        keeper.stability_days = max_stability
        keeper.last_practiced_at = max(practiced_times) if practiced_times else None
        keeper.next_review_at = min(review_times) if review_times else None
        masteries_merged += 1

    await db.flush()

    # 4. 同步 PracticeProblem 与 WrongAnswer 的 knowledge_points 快照
    problems_updated, wrong_answers_updated = await _sync_problem_and_wrong_answer_tags(
        db,
        course_id=course_id,
        old_canonicals=source_canonicals,
        new_name=target.name,
    )

    # 5. 所有子表改绑与删重均已 flush，最后安全删除源 KnowledgeNode（绝不触发 CASCADE 误删）
    for src in sources:
        await db.delete(src)
    await db.flush()

    return {
        "target_concept_id": str(target.id),
        "target_name": target.name,
        "merged_source_count": len(sources),
        "anchors_moved": anchors_moved,
        "anchors_deduped": anchors_deduped,
        "edges_rebound": len(edges_to_rebind),
        "edges_deleted": len(edges_to_delete),
        "cycles_broken": cycles_broken,
        "masteries_merged": masteries_merged,
        "problems_updated": problems_updated,
        "wrong_answers_updated": wrong_answers_updated,
    }


async def delete_concept(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
) -> dict:
    """D7 删除概念：显式清理子表并统计条数，不依赖连接是否开启 foreign_keys=ON。"""
    node = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id == concept_id,
                KnowledgeNode.course_id == course_id,
            )
        )
    ).scalar_one_or_none()
    if node is None:
        raise NotFoundError("Concept not found")

    anchors_res = await db.execute(
        sa_delete(ConceptAnchor).where(ConceptAnchor.knowledge_node_id == concept_id)
    )
    edges_res = await db.execute(
        sa_delete(KnowledgeEdge).where(
            or_(
                KnowledgeEdge.source_id == concept_id,
                KnowledgeEdge.target_id == concept_id,
            )
        )
    )
    mastery_res = await db.execute(
        sa_delete(ConceptMastery).where(ConceptMastery.knowledge_node_id == concept_id)
    )
    deleted_name = node.name
    await db.delete(node)
    await db.flush()

    return {
        "deleted_id": str(concept_id),
        "deleted_name": deleted_name,
        "anchors_deleted": int(anchors_res.rowcount or 0),
        "edges_deleted": int(edges_res.rowcount or 0),
        "masteries_deleted": int(mastery_res.rowcount or 0),
    }
