"""独立题库领域服务（v0.15.0：D14 / D15 / D16 / D23）。

职责：
1. 多条件组合筛选题库列表 + 单条 ``GROUP BY`` 聚合当前用户作答统计（严禁 N+1，严禁泄漏答案解析）；
2. 题库概览统计（按题型、难度、五级来源优先级、未分类知识点、缺答案解析导入题、AI 草稿数）；
3. D16 按单知识点难度结构抽取未答原题，支持可选 LLM 精准补齐与一键创建 ``quiz`` 轮次。
"""

from __future__ import annotations

import random
from types import SimpleNamespace
import uuid
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import ConflictError, NotFoundError, ValidationError
from libs.sql_utils import chunked_values
from models.content import CourseContentTree
from models.course import Course
from models.knowledge_graph import ConceptAnchor, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.quiz_round import QuizRound
from services.content.subtree import resolve_allowed_node_ids, resolve_allowed_node_ids_multi
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import extract_problem_concept_names
from services.parser.quiz import generate_concept_questions
from services.practice.annotation import normalize_question_options
from services.practice.question_types import (
    expand_question_type_aliases,
    expand_question_types_aliases,
    get_default_type_order,
    get_question_type_spec,
    is_auto_gradable_problem,
    normalize_question_type,
)
from services.practice.quiz_rounds import abandon_quiz_round, start_quiz_round
from services.practice.source_policy import (
    SOURCE_PRIORITY_ORDER,
    extract_difficulty_structure,
    extract_note_coverage,
    is_daily_eligible_priority,
    is_imported_problem,
    normalize_source_label,
    problem_bank_status,
    problem_source_category,
    problem_source_label,
    problem_source_priority,
    problem_source_weight,
    register_course_source_label,
)

DEFAULT_TYPE_ORDER: tuple[str, ...] = get_default_type_order()


async def _load_user_problem_stats(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
) -> dict[uuid.UUID, tuple[int, int, int]]:
    """单条 GROUP BY SQL 聚合当前用户在目标题目集合上的 (total_attempts, correct_attempts, graded_attempts)。

    - total_attempts：全部作答（含 manual 自评），决定「已答/未做过」；
    - correct_attempts：判对次数；
    - graded_attempts：已自动判分的作答（排除 manual），作为正确率与「曾答错」的分母。
    """
    if not problem_ids:
        return {}
    graded_expr = case(
        (or_(PracticeResult.judge_mode.is_(None), PracticeResult.judge_mode != "manual"), 1),
        else_=0,
    )
    out: dict[uuid.UUID, tuple[int, int, int]] = {}
    for pid_chunk in chunked_values(problem_ids):
        rows = (
            await db.execute(
                select(
                    PracticeResult.problem_id,
                    func.count(PracticeResult.id),
                    func.sum(case((PracticeResult.is_correct.is_(True), 1), else_=0)),
                    func.sum(graded_expr),
                )
                .where(
                    PracticeResult.user_id == user_id,
                    PracticeResult.problem_id.in_(pid_chunk),
                )
                .group_by(PracticeResult.problem_id)
            )
        ).all()
        for pid, total, correct, graded in rows:
            out[pid] = (int(total or 0), int(correct or 0), int(graded or 0))
    return out


async def _load_course_concept_canonicals(
    db: AsyncSession,
    course_id: uuid.UUID,
) -> set[str]:
    nodes = (
        await db.execute(
            select(KnowledgeNode.name, KnowledgeNode.canonical_name).where(
                KnowledgeNode.course_id == course_id
            )
        )
    ).all()
    out: set[str] = set()
    for name, canon in nodes:
        c = canon or canonicalize_concept_name(name)
        if c:
            out.add(c)
    return out


def _is_unclassified_problem(problem: PracticeProblem, known_canonicals: set[str]) -> bool:
    kps = extract_problem_concept_names(problem.knowledge_points)
    if not kps:
        return True
    if not known_canonicals:
        return False
    return not any(canonicalize_concept_name(kp) in known_canonicals for kp in kps)


def _is_missing_solution_imported(problem: PracticeProblem) -> bool:
    if not is_imported_problem(problem.source):
        return False
    has_answer = bool((problem.correct_answer or "").strip())
    has_exp = bool((problem.explanation or "").strip())
    return (not has_answer) or (not has_exp)


async def _load_user_suspended_problem_ids(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    problem_ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    """按用户批量查询在 ProblemSRS 中标记为暂停复习的题目 ID 集合。"""
    if not problem_ids:
        return set()
    out: set[uuid.UUID] = set()
    for pid_chunk in chunked_values(problem_ids):
        rows = (
            await db.execute(
                select(ProblemSRS.problem_id).where(
                    ProblemSRS.user_id == user_id,
                    ProblemSRS.problem_id.in_(pid_chunk),
                    ProblemSRS.review_suspended.is_(True),
                )
            )
        ).scalars().all()
        out.update(rows)
    return out


def _serialize_bank_item(
    problem: PracticeProblem,
    *,
    chapter_titles: dict[uuid.UUID, str],
    stats_by_pid: dict[uuid.UUID, tuple[int, int, int]],
    known_canonicals: set[str],
    suspended_pids: set[uuid.UUID] | None = None,
    effective_content_node_id: uuid.UUID | None = None,
    problem_set_title: str | None = None,
    section_title: str | None = None,
    is_external: bool = False,
    can_edit: bool = True,
    is_hidden: bool = False,
    shield_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """D23 零泄露序列化：列表项绝不返回 correct_answer / explanation 正文。"""
    total, correct, graded = stats_by_pid.get(problem.id, (0, 0, 0))
    accuracy = round(correct / graded, 4) if graded > 0 else None
    meta = problem.problem_metadata if isinstance(problem.problem_metadata, dict) else {}
    priority = problem_source_priority(problem.source, meta)
    bank_status = problem_bank_status(problem.source, meta, total_attempts=total)
    kps = extract_problem_concept_names(problem.knowledge_points)
    node_id = effective_content_node_id
    shield = shield_payload or {
        "is_exam_protected": False,
        "protected_paper_ids": [],
        "protected_paper_titles": [],
    }

    return {
        "id": str(problem.id),
        "course_id": str(problem.course_id) if problem.course_id else None,
        "problem_set_id": str(problem.problem_set_id) if problem.problem_set_id else None,
        "problem_set_title": problem_set_title,
        "section_id": str(problem.section_id) if problem.section_id else None,
        "section_title": section_title,
        "is_external": is_external,
        "can_edit": can_edit,
        "is_hidden": is_hidden,
        "content_node_id": str(node_id) if node_id else None,
        "chapter_title": chapter_titles.get(node_id) if node_id else None,
        "question_type": normalize_question_type(problem.question_type),
        "question": problem.question,
        "options": normalize_question_options(problem.options),
        "difficulty_layer": problem.difficulty_layer or 2,
        "knowledge_points": kps,
        "source": problem.source,
        "source_category": problem_source_category(problem.source),
        "source_priority": priority,
        "source_label": problem_source_label(meta),
        "source_weight": problem_source_weight(problem.source, meta),
        "bank_status": bank_status,
        "is_daily_eligible": not shield["is_exam_protected"],
        "is_exam_protected": shield["is_exam_protected"],
        "protected_paper_ids": shield["protected_paper_ids"],
        "protected_paper_titles": shield["protected_paper_titles"],
        "has_answer": bool((problem.correct_answer or "").strip()),
        "has_explanation": bool((problem.explanation or "").strip()),
        "is_unclassified": _is_unclassified_problem(problem, known_canonicals),
        "review_suspended": bool(suspended_pids and problem.id in suspended_pids),
        "note_coverage": extract_note_coverage(meta),
        "total_attempts": total,
        "correct_attempts": correct,
        "accuracy": accuracy,
        "created_at": problem.created_at.isoformat() if problem.created_at else None,
    }


def _type_sort_rank(qtype: str, custom_order: list[str] | None = None) -> int:
    order = tuple(custom_order) if custom_order else DEFAULT_TYPE_ORDER
    canonical = normalize_question_type(qtype)
    try:
        return order.index(canonical)
    except ValueError:
        try:
            return order.index(qtype)
        except ValueError:
            return len(order)


async def _load_course_problem_set_context(
    db: AsyncSession,
    course_id: uuid.UUID,
    problem_set_ids: set[uuid.UUID],
    section_ids: set[uuid.UUID],
) -> tuple[uuid.UUID | None, dict[uuid.UUID, Any], dict[uuid.UUID, str]]:
    """加载课程默认题集 ID、涉及到的 ProblemSet 对象映射与 Section 标题映射。"""
    from models.problem_set import CourseProblemSet, ProblemSet, ProblemSetSection

    default_ps_id = (
        await db.execute(
            select(CourseProblemSet.problem_set_id)
            .where(
                CourseProblemSet.course_id == course_id,
                CourseProblemSet.is_default.is_(True),
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    ps_by_id: dict[uuid.UUID, ProblemSet] = {}
    if problem_set_ids:
        rows = (
            await db.execute(select(ProblemSet).where(ProblemSet.id.in_(list(problem_set_ids))))
        ).scalars().all()
        ps_by_id = {ps.id: ps for ps in rows}

    sec_titles: dict[uuid.UUID, str] = {}
    if section_ids:
        sec_rows = (
            await db.execute(
                select(ProblemSetSection.id, ProblemSetSection.title).where(
                    ProblemSetSection.id.in_(list(section_ids))
                )
            )
        ).all()
        sec_titles = {sid: title for sid, title in sec_rows}

    return default_ps_id, ps_by_id, sec_titles


async def list_question_bank(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
    include_hidden: bool = False,
    hidden_only: bool = False,
    content_node_id: uuid.UUID | None = None,
    include_descendants: bool = True,
    unassigned_chapter_only: bool = False,
    concept: str | None = None,
    question_type: str | None = None,
    difficulty_layer: int | None = None,
    source_priority: str | None = None,
    source_label: str | None = None,
    attempt_status: str = "all",
    exam_eligible_only: bool = False,
    unclassified_only: bool = False,
    missing_solution_only: bool = False,
    include_staging: bool = False,
    q: str | None = None,
    sort_by: str = "question_type",
    limit: int = 50,
    offset: int = 0,
    is_guest: bool = False,
    user: Any | None = None,
    include_exam_protected: bool = False,
    unlocked_paper_ids: Any = (),
    locked_paper_ids: Any = (),
    dedupe_across_sets: bool = True,
) -> dict[str, Any]:
    """查询课程独立题库（含挂载题集、课程绑定章节、单题隐藏筛选、D23 零泄露）。"""
    from models.problem_set import (
        CourseProblemBinding,
        CourseProblemSet,
        ProblemSet,
        ProblemSetSection,
    )
    from services.practice.exam_papers import is_exam_paper_eligible_problem
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        effective_problem_content_node_id,
        left_join_course_binding,
        load_course_problem_bindings,
    )
    from services.problem_sets.access import can_edit_problem_set
    from services.problem_sets.service import (
        extract_paper_problem_ids,
        resolve_section_subtree_ids,
    )

    has_answer_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.correct_answer, ""))) > 0, 1),
        else_=0,
    )
    has_exp_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.explanation, ""))) > 0, 1),
        else_=0,
    )
    q_norm = (q or "").strip().lower()
    select_cols: list[Any] = [
        PracticeProblem.id,
        PracticeProblem.course_id,
        PracticeProblem.problem_set_id,
        PracticeProblem.section_id,
        PracticeProblem.content_node_id,
        PracticeProblem.question_type,
        PracticeProblem.difficulty_layer,
        PracticeProblem.source,
        PracticeProblem.problem_metadata,
        PracticeProblem.knowledge_points,
        PracticeProblem.created_at,
        has_answer_expr.label("has_answer"),
        has_exp_expr.label("has_explanation"),
        CourseProblemBinding.is_hidden.label("binding_hidden"),
        CourseProblemBinding.content_node_id.label("binding_node_id"),
    ]
    if q_norm:
        select_cols.append(PracticeProblem.question)
    if exam_eligible_only:
        select_cols.append(PracticeProblem.options)
        select_cols.append(PracticeProblem.correct_answer)

    stmt = left_join_course_binding(select(*select_cols), course_id).where(
        course_visible_problem_filter(course_id, include_hidden=(include_hidden or hidden_only)),
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )
    if problem_set_id is not None:
        stmt = stmt.where(PracticeProblem.problem_set_id == problem_set_id)

    if section_id is not None:
        # 严格校验 section_id 归属于已挂载到本课程且对课程所有者可见的未归档题目集（防跨题集探测）
        sec_stmt = (
            select(ProblemSetSection)
            .join(
                CourseProblemSet,
                CourseProblemSet.problem_set_id == ProblemSetSection.problem_set_id,
            )
            .join(ProblemSet, ProblemSet.id == ProblemSetSection.problem_set_id)
            .join(Course, Course.id == CourseProblemSet.course_id)
            .where(
                CourseProblemSet.course_id == course_id,
                ProblemSetSection.id == section_id,
                ProblemSet.is_archived.is_(False),
                or_(
                    ProblemSet.owner_id == Course.user_id,
                    ProblemSet.visibility.in_(("internal_public", "guest_public")),
                ),
            )
        )
        if problem_set_id is not None:
            sec_stmt = sec_stmt.where(ProblemSetSection.problem_set_id == problem_set_id)
        sec_row = (await db.execute(sec_stmt.limit(1))).scalar_one_or_none()
        if sec_row is None:
            return {
                "course_id": str(course_id),
                "total": 0,
                "limit": limit,
                "offset": offset,
                "items": [],
            }
        sec_obj, subtree_ids = await resolve_section_subtree_ids(
            db, sec_row.problem_set_id, section_id
        )
        paper_pids = extract_paper_problem_ids(sec_obj)
        stmt = stmt.where(PracticeProblem.problem_set_id == sec_row.problem_set_id)
        if paper_pids:
            stmt = stmt.where(
                or_(
                    PracticeProblem.id.in_(paper_pids),
                    PracticeProblem.section_id.in_(subtree_ids),
                )
            )
        else:
            stmt = stmt.where(PracticeProblem.section_id.in_(subtree_ids))

    if hidden_only:
        stmt = stmt.where(CourseProblemBinding.is_hidden.is_(True))

    if question_type and question_type != "all":
        expanded_types = sorted(expand_question_type_aliases(question_type))
        if expanded_types:
            stmt = stmt.where(PracticeProblem.question_type.in_(expanded_types))
    if difficulty_layer is not None:
        stmt = stmt.where(PracticeProblem.difficulty_layer == difficulty_layer)

    if content_node_id is not None and unassigned_chapter_only:
        raise ValidationError("Cannot combine content_node_id and unassigned_chapter_only filters.")

    eff_node = effective_content_node_expr(course_id)
    if unassigned_chapter_only:
        active_nodes_subq = select(CourseContentTree.id).where(
            CourseContentTree.course_id == course_id,
            CourseContentTree.retired_at.is_(None),
        )
        stmt = stmt.where(
            or_(
                eff_node.is_(None),
                eff_node.notin_(active_nodes_subq),
            )
        )
    else:
        allowed_node_ids = await resolve_allowed_node_ids(
            db, course_id, content_node_id, include_descendants=include_descendants,
        )
        if allowed_node_ids is not None:
            stmt = stmt.where(eff_node.in_(list(allowed_node_ids)))

    # 阶段 1：轻列投影完成筛选、屏蔽与排序分页，严禁提前水化 2000+ 道题的大文本正文/解析
    light_rows = (await db.execute(stmt)).mappings().all()
    problem_ids = [r["id"] for r in light_rows]

    needs_all_stats = (not is_guest) and (
        attempt_status != "all"
        or sort_by == "accuracy"
        or any(r["source"] == "ai_generated" for r in light_rows)
    )
    stats_by_pid: dict[uuid.UUID, tuple[int, int, int]] = (
        await _load_user_problem_stats(db, user_id=user_id, problem_ids=problem_ids)
        if needs_all_stats
        else {}
    )
    known_canonicals = (
        await _load_course_concept_canonicals(db, course_id)
        if (unclassified_only or light_rows)
        else set()
    )

    concept_canon = canonicalize_concept_name(concept) if concept else ""
    label_filter = normalize_source_label(source_label) if source_label else None

    from services.practice.exam_shield import compute_exam_shield_context

    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=None if is_guest else user_id,
        is_guest=is_guest,
        problem_ids=problem_ids,
        course_ids=[course_id],
        unlocked_paper_ids=unlocked_paper_ids or (),
        locked_paper_ids=locked_paper_ids or (),
        preloaded_attempted_pids=(
            {pid for pid, st in stats_by_pid.items() if st[0] > 0}
            if needs_all_stats
            else None
        ),
    )

    priority_rank = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}
    matched_meta: list[dict[str, Any]] = []
    matched_pids_before_shield: list[uuid.UUID] = []
    exam_protected_hidden_count = 0

    for row in light_rows:
        pid: uuid.UUID = row["id"]
        total, correct, graded = stats_by_pid.get(pid, (0, 0, 0))
        meta = row["problem_metadata"] if isinstance(row["problem_metadata"], dict) else {}
        src = row["source"]
        b_status = problem_bank_status(src, meta, total_attempts=total)
        if exam_eligible_only:
            stub = SimpleNamespace(
                is_archived=False,
                is_diagnostic=False,
                question_type=row["question_type"],
                options=row["options"],
                correct_answer=row["correct_answer"],
            )
            if not is_exam_paper_eligible_problem(stub) or b_status != "in_bank":
                continue
        elif not include_staging and b_status != "in_bank":
            continue

        if not is_guest and attempt_status and attempt_status != "all":
            if attempt_status == "unanswered" and total != 0:
                continue
            if attempt_status == "attempted" and total == 0:
                continue
            if attempt_status == "wrong_ever" and not (graded > 0 and correct < graded):
                continue

        prio = problem_source_priority(src, meta)
        if source_priority and source_priority != "all" and prio != source_priority:
            continue

        if label_filter is not None:
            p_label = problem_source_label(meta)
            if not p_label or p_label.lower() != label_filter.lower():
                continue

        kps: list[str] | None = None
        if concept_canon:
            kps = extract_problem_concept_names(row["knowledge_points"])
            if not any(canonicalize_concept_name(kp) == concept_canon for kp in kps):
                continue

        if unclassified_only:
            if kps is None:
                kps = extract_problem_concept_names(row["knowledge_points"])
            if kps and (not known_canonicals or any(canonicalize_concept_name(kp) in known_canonicals for kp in kps)):
                continue

        if missing_solution_only:
            if not (is_imported_problem(src) and (not row["has_answer"] or not row["has_explanation"])):
                continue

        if q_norm:
            haystack = (row["question"] or "").lower()
            if kps is None:
                kps = extract_problem_concept_names(row["knowledge_points"])
            kp_text = " ".join(kps).lower()
            if q_norm not in haystack and q_norm not in kp_text:
                continue

        matched_pids_before_shield.append(pid)
        if not (include_exam_protected or exam_eligible_only) and shield_ctx.is_shielded(pid):
            exam_protected_hidden_count += 1
            continue

        acc = round(correct / graded, 4) if graded > 0 else None
        matched_meta.append(
            {
                "id": pid,
                "id_str": str(pid),
                "question_type": normalize_question_type(row["question_type"]),
                "source_priority": prio,
                "difficulty_layer": row["difficulty_layer"] or 2,
                "accuracy": acc,
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
                "binding_hidden": bool(row["binding_hidden"]),
                "binding_node_id": row["binding_node_id"],
            }
        )

    # 排序（默认按题型排序，符合 D16）
    if sort_by == "priority":
        matched_meta.sort(key=lambda x: (priority_rank.get(x["source_priority"], 99), x["difficulty_layer"], x["id_str"]))
    elif sort_by == "difficulty":
        matched_meta.sort(key=lambda x: (x["difficulty_layer"], _type_sort_rank(x["question_type"]), x["id_str"]))
    elif sort_by == "accuracy":
        matched_meta.sort(key=lambda x: (x["accuracy"] is None, x["accuracy"] if x["accuracy"] is not None else 2.0, x["id_str"]))
    elif sort_by == "created_at":
        matched_meta.sort(key=lambda x: x["created_at"], reverse=True)
    else:
        matched_meta.sort(
            key=lambda x: (
                _type_sort_rank(x["question_type"]),
                priority_rank.get(x["source_priority"], 99),
                x["difficulty_layer"],
                x["id_str"],
            )
        )

    total_count = len(matched_meta)
    page_meta = matched_meta[offset : offset + limit]
    if not page_meta:
        return {
            "course_id": str(course_id),
            "total": total_count,
            "limit": limit,
            "offset": offset,
            "exam_protected_hidden_count": exam_protected_hidden_count,
            "shielded_papers": shield_ctx.shielded_papers_summary(matched_pids_before_shield),
            "items": [],
        }

    # 阶段 2：仅对当页命中的 <=limit 道题回表加载完整题干、统计与关联标题
    page_pids = [m["id"] for m in page_meta]
    page_problems_map: dict[uuid.UUID, PracticeProblem] = {}
    for pid_chunk in chunked_values(page_pids):
        p_rows = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.id.in_(pid_chunk)))
        ).scalars().all()
        for p in p_rows:
            page_problems_map[p.id] = p

    if not is_guest and not needs_all_stats:
        stats_by_pid = await _load_user_problem_stats(db, user_id=user_id, problem_ids=page_pids)

    suspended_pids = (
        set()
        if is_guest
        else await _load_user_suspended_problem_ids(db, user_id=user_id, problem_ids=page_pids)
    )
    page_problems = [page_problems_map[pid] for pid in page_pids if pid in page_problems_map]
    default_ps_id, ps_by_id, sec_titles = await _load_course_problem_set_context(
        db,
        course_id,
        {p.problem_set_id for p in page_problems if p.problem_set_id is not None},
        {p.section_id for p in page_problems if p.section_id is not None},
    )

    page_node_ids: set[uuid.UUID] = set()
    meta_by_pid = {m["id"]: m for m in page_meta}
    for p in page_problems:
        bm = meta_by_pid[p.id]
        eff_nid = bm["binding_node_id"] if bm["binding_node_id"] is not None else (
            p.content_node_id if p.course_id == course_id else None
        )
        if eff_nid is not None:
            page_node_ids.add(eff_nid)

    chapter_titles: dict[uuid.UUID, str] = {}
    if page_node_ids:
        chapter_rows = (
            await db.execute(
                select(CourseContentTree.id, CourseContentTree.title).where(
                    CourseContentTree.course_id == course_id,
                    CourseContentTree.id.in_(list(page_node_ids)),
                    CourseContentTree.retired_at.is_(None),
                )
            )
        ).all()
        chapter_titles = {cid: title for cid, title in chapter_rows}

    page: list[dict[str, Any]] = []
    for p in page_problems:
        bm = meta_by_pid[p.id]
        eff_nid = bm["binding_node_id"] if bm["binding_node_id"] is not None else (
            p.content_node_id if p.course_id == course_id else None
        )
        ps = ps_by_id.get(p.problem_set_id) if p.problem_set_id else None
        is_ext = bool(p.problem_set_id and default_ps_id and p.problem_set_id != default_ps_id)
        can_edit_prob = (
            can_edit_problem_set(ps, user)
            if (ps is not None and user is not None)
            else (
                (ps.owner_id == user_id and not ps.is_archived)
                if ps is not None
                else (not is_guest)
            )
        )
        page.append(
            _serialize_bank_item(
                p,
                chapter_titles=chapter_titles,
                stats_by_pid=stats_by_pid,
                known_canonicals=known_canonicals,
                suspended_pids=suspended_pids,
                effective_content_node_id=eff_nid,
                problem_set_title=ps.title if ps is not None else None,
                section_title=sec_titles.get(p.section_id) if p.section_id else None,
                is_external=is_ext,
                can_edit=can_edit_prob,
                is_hidden=bm["binding_hidden"],
                shield_payload=shield_ctx.problem_payload(p.id),
            )
        )

    return {
        "course_id": str(course_id),
        "total": total_count,
        "limit": limit,
        "offset": offset,
        "exam_protected_hidden_count": exam_protected_hidden_count,
        "shielded_papers": shield_ctx.shielded_papers_summary(matched_pids_before_shield),
        "items": page,
    }


async def get_question_bank_summary(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    is_guest: bool = False,
) -> dict[str, Any]:
    """返回课程题库概览统计与当前课程 D16 难度结构配置（单次轻列投影，零大文本加载）。"""
    from models.problem_set import CourseProblemBinding
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        left_join_course_binding,
    )

    has_answer_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.correct_answer, ""))) > 0, 1),
        else_=0,
    )
    has_exp_expr = case(
        (func.length(func.trim(func.coalesce(PracticeProblem.explanation, ""))) > 0, 1),
        else_=0,
    )
    all_rows = (
        await db.execute(
            left_join_course_binding(
                select(
                    PracticeProblem.id,
                    PracticeProblem.problem_set_id,
                    PracticeProblem.question_type,
                    PracticeProblem.difficulty_layer,
                    PracticeProblem.source,
                    PracticeProblem.problem_metadata,
                    PracticeProblem.knowledge_points,
                    has_answer_expr.label("has_answer"),
                    has_exp_expr.label("has_explanation"),
                    CourseProblemBinding.is_hidden.label("binding_hidden"),
                ),
                course.id,
            ).where(
                course_visible_problem_filter(course.id, include_hidden=True),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).mappings().all()

    hidden_count = 0
    visible_rows: list[Any] = []
    ai_generated_pids: list[uuid.UUID] = []
    ps_ids: set[uuid.UUID] = set()
    for row in all_rows:
        if row["binding_hidden"]:
            hidden_count += 1
            continue
        visible_rows.append(row)
        if row["problem_set_id"] is not None:
            ps_ids.add(row["problem_set_id"])
        if row["source"] == "ai_generated":
            ai_generated_pids.append(row["id"])

    default_ps_id, ps_by_id, _sec_titles = await _load_course_problem_set_context(
        db,
        course.id,
        ps_ids,
        set(),
    )
    stats_by_pid = (
        {}
        if (is_guest or not ai_generated_pids)
        else await _load_user_problem_stats(
            db, user_id=user_id, problem_ids=ai_generated_pids
        )
    )
    known_canonicals = await _load_course_concept_canonicals(db, course.id)

    in_bank_count = 0
    staging_count = 0
    unclassified_count = 0
    missing_solution_count = 0
    by_type: dict[str, int] = {}
    by_difficulty: dict[str, int] = {"1": 0, "2": 0, "3": 0}
    by_priority: dict[str, int] = {p: 0 for p in SOURCE_PRIORITY_ORDER}
    by_set_counts: dict[uuid.UUID, int] = {}

    for row in visible_rows:
        pid = row["id"]
        src = row["source"]
        total, _, _ = stats_by_pid.get(pid, (0, 0, 0))
        meta = row["problem_metadata"] if isinstance(row["problem_metadata"], dict) else {}
        b_status = problem_bank_status(src, meta, total_attempts=total)
        if b_status == "staging":
            staging_count += 1
            continue

        in_bank_count += 1
        psid = row["problem_set_id"]
        if psid is not None:
            by_set_counts[psid] = by_set_counts.get(psid, 0) + 1
        canon_qtype = normalize_question_type(row["question_type"])
        by_type[canon_qtype] = by_type.get(canon_qtype, 0) + 1
        lvl = row["difficulty_layer"]
        lvl_key = str(lvl if lvl in (1, 2, 3) else 2)
        by_difficulty[lvl_key] = by_difficulty.get(lvl_key, 0) + 1
        prio = problem_source_priority(src, meta)
        by_priority[prio] = by_priority.get(prio, 0) + 1

        kps = extract_problem_concept_names(row["knowledge_points"])
        if not kps or (known_canonicals and not any(canonicalize_concept_name(kp) in known_canonicals for kp in kps)):
            unclassified_count += 1
        if is_imported_problem(src) and (not row["has_answer"] or not row["has_explanation"]):
            missing_solution_count += 1

    by_problem_set = [
        {
            "problem_set_id": str(ps_id),
            "title": ps_by_id[ps_id].title if ps_id in ps_by_id else "",
            "count": cnt,
            "is_default": bool(default_ps_id and ps_id == default_ps_id),
            "is_external": bool(default_ps_id and ps_id != default_ps_id),
        }
        for ps_id, cnt in by_set_counts.items()
    ]
    by_problem_set.sort(key=lambda x: (not x["is_default"], -x["count"], x["title"]))

    return {
        "course_id": str(course.id),
        "total_in_bank": in_bank_count,
        "staging_ai_count": staging_count,
        "hidden_count": hidden_count,
        "unclassified_count": unclassified_count,
        "missing_solution_count": missing_solution_count,
        "by_type": by_type,
        "by_difficulty": by_difficulty,
        "by_priority": by_priority,
        "by_problem_set": by_problem_set,
        "difficulty_structure": extract_difficulty_structure(course.metadata_),
    }


async def pull_problems_for_concept(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    concept_id: uuid.UUID,
    auto_generate_missing: bool = False,
    start_round: bool = False,
    replace_active_round: bool = False,
    type_order: list[str] | None = None,
    llm_client=None,
) -> dict[str, Any]:
    """D16 按知识点难度结构抽取未答日常原题，可选精准补齐与直接开启 quiz 轮次。"""
    node = (
        await db.execute(
            select(KnowledgeNode).where(
                KnowledgeNode.id == concept_id,
                KnowledgeNode.course_id == course.id,
            )
        )
    ).scalars().first()
    if node is None:
        raise NotFoundError("Concept", concept_id)

    # 前置只读检查：若 start_round=True 且不允许替换，先校验有无进行中轮次，避免白花 LLM 成本
    active_round_id: uuid.UUID | None = None
    if start_round:
        active_round_id = (
            await db.execute(
                select(QuizRound.id)
                .where(
                    QuizRound.user_id == user_id,
                    QuizRound.course_id == course.id,
                    QuizRound.kind == "quiz",
                    QuizRound.status == "in_progress",
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if active_round_id is not None and not replace_active_round:
            raise ConflictError(
                "An active quiz round already exists for this course; resume or abandon it first, or pass replace_active_round=true."
            )

    structure = extract_difficulty_structure(course.metadata_)
    target_canon = node.canonical_name or canonicalize_concept_name(node.name)

    from services.practice.problem_repo import course_visible_problem_filter

    all_probs = list(
        (
            await db.execute(
                select(PracticeProblem).where(
                    course_visible_problem_filter(course.id),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).scalars().all()
    )
    stats_by_pid = await _load_user_problem_stats(
        db, user_id=user_id, problem_ids=[p.id for p in all_probs]
    )
    suspended_pids = await _load_user_suspended_problem_ids(
        db, user_id=user_id, problem_ids=[p.id for p in all_probs]
    )

    from services.practice.exam_shield import compute_exam_shield_context

    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=user_id,
        is_guest=False,
        problem_ids=[p.id for p in all_probs],
        course_ids=[course.id],
        preloaded_attempted_pids={pid for pid, st in stats_by_pid.items() if st[0] > 0},
    )

    # 筛选该概念下：作答 0 次 + 未受模考保护（R5）+ 非 free_response
    unanswered_by_lvl: dict[str, list[PracticeProblem]] = {"1": [], "2": [], "3": []}
    for p in all_probs:
        if not get_question_type_spec(p.question_type).supports_auto_grading:
            continue
        if shield_ctx.is_shielded(p.id):
            continue
        if p.id in suspended_pids:
            continue
        total, _, _ = stats_by_pid.get(p.id, (0, 0, 0))
        if total > 0:
            continue
        kps = extract_problem_concept_names(p.knowledge_points)
        if not any(canonicalize_concept_name(kp) == target_canon for kp in kps):
            continue
        lvl_key = str(p.difficulty_layer if p.difficulty_layer in (1, 2, 3) else 2)
        unanswered_by_lvl[lvl_key].append(p)

    selected: list[PracticeProblem] = []
    missing_by_difficulty: dict[str, int] = {"1": 0, "2": 0, "3": 0}
    available_unanswered: dict[str, int] = {k: len(v) for k, v in unanswered_by_lvl.items()}

    for lvl_key in ("1", "2", "3"):
        quota = structure.get(lvl_key, 0)
        pool = list(unanswered_by_lvl[lvl_key])
        if quota <= 0:
            continue
        if len(pool) <= quota:
            selected.extend(pool)
            missing_by_difficulty[lvl_key] = quota - len(pool)
        else:
            selected.extend(random.sample(pool, quota))
            missing_by_difficulty[lvl_key] = 0

    generated_problems: list[PracticeProblem] = []
    warnings: list[str] = []

    if auto_generate_missing and any(v > 0 for v in missing_by_difficulty.values()):
        # 只读收集概念关联原文片段，在无 DB 写锁状态下调 LLM 补齐
        anchor_rows = (
            await db.execute(
                select(ConceptAnchor.source_anchor, CourseContentTree.content)
                .outerjoin(CourseContentTree, ConceptAnchor.content_node_id == CourseContentTree.id)
                .where(ConceptAnchor.knowledge_node_id == node.id)
            )
        ).all()
        excerpts: list[str] = []
        for anc, content in anchor_rows:
            if content and content.strip():
                excerpts.append(content.strip()[:1200])
            elif anc and anc.strip():
                excerpts.append(anc.strip())
        if not excerpts and node.content_node_id is not None:
            cn_content = (
                await db.execute(
                    select(CourseContentTree.content).where(CourseContentTree.id == node.content_node_id)
                )
            ).scalar_one_or_none()
            if cn_content:
                excerpts.append(cn_content.strip()[:2000])
        context_excerpt = "\n\n".join(excerpts)[:3000] or (node.description or node.name)

        from services.problem_sets.access import ensure_course_default_problem_set

        default_ps = await ensure_course_default_problem_set(db, course)
        generated_problems, gen_warnings = await generate_concept_questions(
            concept_name=node.name,
            concept_description=node.description,
            context_excerpt=context_excerpt,
            course_id=course.id,
            content_node_id=node.content_node_id,
            missing_by_difficulty=missing_by_difficulty,
            llm_client=llm_client,
            problem_set_id=default_ps.id,
        )
        warnings.extend(gen_warnings)
        if generated_problems:
            for gp in generated_problems:
                db.add(gp)
                lvl_key = str(gp.difficulty_layer if gp.difficulty_layer in (1, 2, 3) else 2)
                missing_by_difficulty[lvl_key] = max(0, missing_by_difficulty.get(lvl_key, 0) - 1)
            await db.flush()
            selected.extend(generated_problems)

    # 按题型排序（支持前端自定义题型顺序）
    selected.sort(
        key=lambda p: (
            _type_sort_rank(p.question_type, type_order),
            p.difficulty_layer or 2,
            str(p.id),
        )
    )

    round_detail: dict[str, Any] | None = None
    if start_round:
        if not selected:
            raise ValidationError("No unanswered problems available for this concept to start a round.")
        # 在 LLM 补齐成功返回之后、最终短事务内再放弃旧进行中轮次
        if active_round_id is not None and replace_active_round:
            await abandon_quiz_round(db, user_id=user_id, round_id=active_round_id)
        round_detail = await start_quiz_round(
            db,
            user_id=user_id,
            course_id=course.id,
            kind="quiz",
            content_node_id=node.content_node_id,
            problem_ids=[p.id for p in selected],
            limit=max(1, len(selected)),
        )

    return {
        "course_id": str(course.id),
        "concept_id": str(node.id),
        "concept_name": node.name,
        "difficulty_structure": structure,
        "available_unanswered": available_unanswered,
        "selected_count": len(selected),
        "generated_count": len(generated_problems),
        "missing_by_difficulty": missing_by_difficulty,
        "problem_ids": [str(p.id) for p in selected],
        "round": round_detail,
        "warnings": warnings,
    }


async def list_course_source_labels(
    db: AsyncSession,
    *,
    course: Course,
) -> list[dict[str, Any]]:
    """聚合本课程出处标签目录（Course.metadata_['source_labels'] ∪ 活跃题目的去重 source_label）。"""
    counts: dict[str, int] = {}
    canonical_display: dict[str, str] = {}

    # 1. 先加载课程已登记的预设/新建标签（保留用户规范拼写）
    meta = course.metadata_ if isinstance(course.metadata_, dict) else {}
    raw_registered = meta.get("source_labels")
    if isinstance(raw_registered, list):
        for item in raw_registered:
            norm = normalize_source_label(item)
            if norm:
                key = norm.lower()
                canonical_display.setdefault(key, norm)
                counts.setdefault(key, 0)

    # 2. 聚合当前课程未归档、非诊断题目的实际 source_label 题数
    from services.practice.problem_repo import course_visible_problem_filter

    rows = (
        await db.execute(
            select(PracticeProblem.problem_metadata).where(
                course_visible_problem_filter(course.id),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalars().all()
    for p_meta in rows:
        lbl = problem_source_label(p_meta if isinstance(p_meta, dict) else None)
        if not lbl:
            continue
        key = lbl.lower()
        canonical_display.setdefault(key, lbl)
        counts[key] = counts.get(key, 0) + 1

    items = [
        {"label": canonical_display[k], "count": counts[k]}
        for k in canonical_display
    ]
    items.sort(key=lambda x: (-x["count"], x["label"].lower()))
    return items


async def create_course_source_label(
    db: AsyncSession,
    *,
    course: Course,
    label: str,
) -> dict[str, Any]:
    """新建并登记课程出处标签（幂等，若已存在则直接返回，仅 flush）。"""
    cleaned = normalize_source_label(label)
    if not cleaned:
        raise ValidationError("Source label cannot be empty.")
    created = register_course_source_label(course, cleaned)
    if created:
        await db.flush()
    labels = await list_course_source_labels(db, course=course)
    return {
        "label": cleaned,
        "created": created,
        "labels": labels,
    }


async def build_question_bank_practice_set(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID | None = None,
    content_node_ids: list[uuid.UUID] | None = None,
    include_descendants: bool = True,
    concepts: list[str] | None = None,
    question_types: list[str] | None = None,
    difficulty_layers: list[int] | None = None,
    source_priorities: list[str] | None = None,
    source_labels: list[str] | None = None,
    problem_ids: list[uuid.UUID] | None = None,
    attempt_status: str = "all",
    accuracy_threshold: float = 0.6,
    include_staging: bool = False,
    exclude_ungradable: bool = True,
    q: str | None = None,
    order: str = "default",
    limit: int = 20,
    preview_only: bool = False,
    is_guest: bool = False,
    include_exam_protected: bool = False,
    unlocked_paper_ids: Any = (),
    locked_paper_ids: Any = (),
    dedupe_across_sets: bool = True,
) -> dict[str, Any]:
    """按多维多选组合条件抽取题库原地练习题集（严格 D23 零泄露答案与解析）。

    空列表语义约定：
    - 筛选维度（content_node_ids / concepts / question_types / difficulty_layers / source_priorities / source_labels）
      传空列表 ``[]`` 等价于 ``None``（不限）；
    - ``problem_ids`` 显式传空列表 ``[]`` 时直接返回 0 题；非空时去重并强制限定在当前课程活跃非诊断题内。
    """
    if problem_ids is not None and len(problem_ids) == 0:
        return {
            "course_id": str(course_id),
            "total_matched": 0,
            "excluded_ungradable_count": 0,
            "excluded_exam_protected_count": 0,
            "selected_count": 0,
            "items": [],
        }

    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        effective_problem_content_node_id,
        left_join_course_binding,
        load_course_problem_bindings,
    )

    stmt = left_join_course_binding(select(PracticeProblem), course_id).where(
        course_visible_problem_filter(course_id),
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )

    if problem_set_id is not None:
        stmt = stmt.where(PracticeProblem.problem_set_id == problem_set_id)

    if problem_ids is not None:
        deduped_pids = list(dict.fromkeys(problem_ids))
        stmt = stmt.where(PracticeProblem.id.in_(deduped_pids))

    qtype_set = {qt.strip() for qt in (question_types or []) if qt and qt.strip() and qt.strip() != "all"}
    if qtype_set:
        stmt = stmt.where(PracticeProblem.question_type.in_(expand_question_types_aliases(qtype_set)))

    allowed_node_ids = await resolve_allowed_node_ids_multi(
        db,
        course_id,
        content_node_ids,
        include_descendants=include_descendants,
    )
    if allowed_node_ids is not None:
        stmt = stmt.where(effective_content_node_expr(course_id).in_(list(allowed_node_ids)))

    problems = list((await db.execute(stmt)).scalars().all())
    all_pids = [p.id for p in problems]
    bindings_by_pid = await load_course_problem_bindings(db, course_id, all_pids)
    default_ps_id, ps_by_id, sec_titles = await _load_course_problem_set_context(
        db,
        course_id,
        {p.problem_set_id for p in problems if p.problem_set_id is not None},
        {p.section_id for p in problems if p.section_id is not None},
    )

    stats_by_pid = (
        {}
        if is_guest
        else await _load_user_problem_stats(db, user_id=user_id, problem_ids=all_pids)
    )
    suspended_pids = (
        set()
        if is_guest
        else await _load_user_suspended_problem_ids(db, user_id=user_id, problem_ids=all_pids)
    )
    known_canonicals = await _load_course_concept_canonicals(db, course_id)

    chapter_rows = (
        await db.execute(
            select(CourseContentTree.id, CourseContentTree.title).where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
            )
        )
    ).all()
    chapter_titles = {cid: title for cid, title in chapter_rows}

    diff_set = {int(d) for d in (difficulty_layers or []) if d in (1, 2, 3)}
    prio_set = {p.strip() for p in (source_priorities or []) if p and p.strip() and p.strip() != "all"}
    label_set = {
        normalize_source_label(lbl).lower()
        for lbl in (source_labels or [])
        if normalize_source_label(lbl)
    }
    concept_set = {
        canonicalize_concept_name(c)
        for c in (concepts or [])
        if canonicalize_concept_name(c)
    }
    q_norm = (q or "").strip().lower()

    from services.practice.exam_shield import compute_exam_shield_context

    shield_ctx = await compute_exam_shield_context(
        db,
        user_id=None if is_guest else user_id,
        is_guest=is_guest,
        problem_ids=all_pids,
        course_ids=[course_id],
        unlocked_paper_ids=unlocked_paper_ids or (),
        locked_paper_ids=locked_paper_ids or (),
        preloaded_attempted_pids=None if is_guest else {pid for pid, st in stats_by_pid.items() if st[0] > 0},
    )

    matched_items: list[dict[str, Any]] = []
    excluded_ungradable_count = 0
    excluded_exam_protected_count = 0

    for p in problems:
        total, correct, graded = stats_by_pid.get(p.id, (0, 0, 0))
        meta = p.problem_metadata if isinstance(p.problem_metadata, dict) else {}
        b_status = problem_bank_status(p.source, meta, total_attempts=total)
        if not include_staging and b_status != "in_bank":
            continue

        effective_diff = p.difficulty_layer if p.difficulty_layer in (1, 2, 3) else 2
        if diff_set and effective_diff not in diff_set:
            continue

        prio = problem_source_priority(p.source, meta)
        if prio_set and prio not in prio_set:
            continue

        if label_set:
            p_label = problem_source_label(meta)
            if not p_label or p_label.lower() not in label_set:
                continue

        if concept_set:
            kps = extract_problem_concept_names(p.knowledge_points)
            if not any(canonicalize_concept_name(kp) in concept_set for kp in kps):
                continue

        if q_norm:
            haystack = (p.question or "").lower()
            kp_text = " ".join(extract_problem_concept_names(p.knowledge_points)).lower()
            if q_norm not in haystack and q_norm not in kp_text:
                continue

        # 作答状态筛选
        if attempt_status == "unanswered":
            if total != 0:
                continue
        elif attempt_status == "wrong_ever":
            # 曾答错：至少有一次自动判分，且判对次数少于判分次数（manual 自评不计入）
            if not (graded > 0 and correct < graded):
                continue
        elif attempt_status == "low_accuracy":
            if not (graded > 0 and (correct / graded) < accuracy_threshold):
                continue
        elif attempt_status == "attempted":
            if total <= 0:
                continue

        # R5 模考保护：显式传入 problem_ids（刷已选）或 include_exam_protected 时放行
        if problem_ids is None and not include_exam_protected and shield_ctx.is_shielded(p.id):
            excluded_exam_protected_count += 1
            continue

        # 访客模式强制排除需 LLM 判分或不可自动判分题
        effective_exclude_ungradable = True if is_guest else exclude_ungradable
        if effective_exclude_ungradable and not is_auto_gradable_problem(p, allow_llm=not is_guest):
            excluded_ungradable_count += 1
            continue

        binding = bindings_by_pid.get(p.id)
        eff_nid = effective_problem_content_node_id(course_id, p, binding)
        ps = ps_by_id.get(p.problem_set_id) if p.problem_set_id else None
        matched_items.append(
            _serialize_bank_item(
                p,
                chapter_titles=chapter_titles,
                stats_by_pid=stats_by_pid,
                known_canonicals=known_canonicals,
                suspended_pids=suspended_pids,
                effective_content_node_id=eff_nid,
                problem_set_title=ps.title if ps is not None else None,
                section_title=sec_titles.get(p.section_id) if p.section_id else None,
                is_external=bool(p.problem_set_id and default_ps_id and p.problem_set_id != default_ps_id),
                can_edit=bool(ps is not None and ps.owner_id == user_id and not ps.is_archived) if ps is not None else (not is_guest),
                is_hidden=bool(binding.is_hidden) if binding is not None else False,
                shield_payload=shield_ctx.problem_payload(p.id),
            )
        )

    priority_rank = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}

    # R10 跨册刷题组合指纹去重：挂载多本重叠题集时避免同一轮刷到重复题（显式 problem_ids 不去重）
    if dedupe_across_sets and problem_ids is None and len(matched_items) > 1:
        from services.practice.annotation import build_problem_content_fingerprint

        best_by_fp: dict[str, dict[str, Any]] = {}
        for item in matched_items:
            fp = build_problem_content_fingerprint(item.get("question"), item.get("options"))
            prev = best_by_fp.get(fp)
            if prev is None:
                best_by_fp[fp] = item
                continue
            item_rank = (
                1 if item.get("is_external") else 0,
                0 if (item.get("total_attempts") or 0) > 0 else 1,
                priority_rank.get(item.get("source_priority") or "", 99),
                str(item.get("id") or ""),
            )
            prev_rank = (
                1 if prev.get("is_external") else 0,
                0 if (prev.get("total_attempts") or 0) > 0 else 1,
                priority_rank.get(prev.get("source_priority") or "", 99),
                str(prev.get("id") or ""),
            )
            if item_rank < prev_rank:
                best_by_fp[fp] = item
        matched_items = list(best_by_fp.values())

    total_matched = len(matched_items)
    clamped_limit = max(1, min(1000, int(limit)))

    if preview_only:
        return {
            "course_id": str(course_id),
            "total_matched": total_matched,
            "excluded_ungradable_count": excluded_ungradable_count,
            "excluded_exam_protected_count": excluded_exam_protected_count,
            "selected_count": min(total_matched, clamped_limit),
            "items": [],
        }

    if order == "random":
        random.shuffle(matched_items)
    elif order == "lowest_accuracy":
        matched_items.sort(
            key=lambda x: (
                x["accuracy"] is None,
                x["accuracy"] if x["accuracy"] is not None else 2.0,
                x["id"],
            )
        )
    elif order == "difficulty_asc":
        matched_items.sort(
            key=lambda x: (x["difficulty_layer"], _type_sort_rank(x["question_type"]), x["id"])
        )
    elif order == "difficulty_desc":
        matched_items.sort(
            key=lambda x: (-x["difficulty_layer"], _type_sort_rank(x["question_type"]), x["id"])
        )
    else:
        matched_items.sort(
            key=lambda x: (
                _type_sort_rank(x["question_type"]),
                priority_rank.get(x["source_priority"], 99),
                x["difficulty_layer"],
                x["id"],
            )
        )

    selected = matched_items[:clamped_limit]
    return {
        "course_id": str(course_id),
        "total_matched": total_matched,
        "excluded_ungradable_count": excluded_ungradable_count,
        "excluded_exam_protected_count": excluded_exam_protected_count,
        "selected_count": len(selected),
        "items": selected,
    }
