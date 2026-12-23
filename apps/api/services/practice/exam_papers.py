"""v0.17.0 课程级试卷库服务：模板批量组卷（三档缺口策略）、整卷导入、手动拼卷、微调与 Markdown 导出。

持久化于 ``GeneratedAsset(asset_type="exam_paper")``，零 DB Schema 变更。
"""

from __future__ import annotations

import copy
import math
import random
import re
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.content import CourseContentTree
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.quiz_round import QuizRound
from models.user import User
from schemas.exam_paper import ExamPaperSectionInput, ShortageStrategy
from services.course_access import get_course_for_read_or_404
from services.knowledge.concept_extractor import canonicalize_concept_name
from services.loom_mastery import extract_problem_concept_names
from services.parser.quiz import generate_concept_questions
from services.practice.exam_templates import get_exam_template_asset_or_404
from services.practice.importer import import_practice_problems
from services.practice.question_types import (
    get_question_type_spec,
    list_question_type_specs,
    normalize_question_type,
)
from services.practice.quiz_rounds import is_gradable_problem
from services.practice.source_policy import (
    SOURCE_PRIORITY_ORDER,
    SourcePriority,
    normalize_source_label,
    problem_bank_status,
    problem_source_label,
    problem_source_priority,
    register_course_source_label,
)

ASSET_TYPE_EXAM_PAPER = "exam_paper"
ASSET_TYPE_EXAM_ROUND_META = "exam_round_meta"

_PRIORITY_RANK = {p: idx for idx, p in enumerate(SOURCE_PRIORITY_ORDER)}

_DEFAULT_POINTS_BY_TYPE: dict[str, float] = {
    spec.canonical: spec.default_points for spec in list_question_type_specs()
}

_SECTION_TITLE_BY_TYPE: dict[str, str] = {
    spec.canonical: spec.default_section_title for spec in list_question_type_specs()
}

_CN_NUMS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


def _cn_section_prefix(index: int) -> str:
    if 1 <= index <= len(_CN_NUMS):
        return f"{_CN_NUMS[index - 1]}、"
    return f"{index}. "


def is_exam_paper_eligible_problem(problem: PracticeProblem) -> bool:
    """判断题目是否允许进入试卷库与仿真考场（显式放开主观解答题）。"""
    if problem.is_archived or problem.is_diagnostic:
        return False
    spec = get_question_type_spec(problem.question_type)
    if not spec.supports_auto_grading:
        return spec.exam_paper_eligible
    return is_gradable_problem(problem)


def compute_paper_totals(sections: list[dict[str, Any]]) -> tuple[int, float, int]:
    total_q = 0
    total_pts = 0.0
    gap_total = 0
    for sec in sections:
        pids = sec.get("problem_ids") or []
        pts = float(sec.get("points_per_question", 1.0) or 1.0)
        q_cnt = len(pids)
        total_q += q_cnt
        total_pts += q_cnt * pts
        gap_total += int(sec.get("gap_count", 0) or 0)
    return total_q, round(total_pts, 2), gap_total


_compute_paper_totals = compute_paper_totals


def serialize_exam_paper_summary(asset: GeneratedAsset) -> dict[str, Any]:
    from services.practice.exam_shield import resolve_course_paper_defaults

    content = asset.content if isinstance(asset.content, dict) else {}
    meta = asset.metadata_ if isinstance(asset.metadata_, dict) else {}
    sections = content.get("sections") if isinstance(content.get("sections"), list) else []
    total_q, total_pts, gap_total = _compute_paper_totals(sections)
    raw_tid = meta.get("template_id")
    tid = uuid.UUID(str(raw_tid)) if raw_tid else None
    paper_kind, exam_shield = resolve_course_paper_defaults(meta)
    return {
        "id": asset.id,
        "course_id": asset.course_id,
        "title": asset.title,
        "origin": meta.get("origin") or "manual",
        "template_id": tid,
        "source_label": meta.get("source_label"),
        "source_priority": meta.get("source_priority"),
        "duration_minutes": content.get("duration_minutes"),
        "total_questions": total_q,
        "total_points": total_pts,
        "gap_total": gap_total,
        "section_count": len(sections),
        "paper_kind": paper_kind,
        "exam_shield": exam_shield,
        "created_at": as_utc(asset.created_at),
        "updated_at": as_utc(asset.updated_at),
    }


async def serialize_exam_paper_detail(
    db: AsyncSession,
    asset: GeneratedAsset,
    *,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    summary = serialize_exam_paper_summary(asset)
    content = asset.content if isinstance(asset.content, dict) else {}
    raw_sections = content.get("sections") if isinstance(content.get("sections"), list) else []

    all_pids: list[uuid.UUID] = []
    for sec in raw_sections:
        for raw_pid in sec.get("problem_ids") or []:
            try:
                all_pids.append(uuid.UUID(str(raw_pid)))
            except ValueError:
                continue

    prob_map: dict[uuid.UUID, PracticeProblem] = {}
    if all_pids:
        rows = (
            await db.execute(
                select(PracticeProblem).where(PracticeProblem.id.in_(list(dict.fromkeys(all_pids))))
            )
        ).scalars().all()
        prob_map = {p.id: p for p in rows}

    section_views: list[dict[str, Any]] = []
    for idx, sec in enumerate(raw_sections, start=1):
        pts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
        pids: list[uuid.UUID] = []
        previews: list[dict[str, Any]] = []
        for raw_pid in sec.get("problem_ids") or []:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError:
                continue
            pids.append(pid)
            p = prob_map.get(pid)
            if p is not None:
                previews.append(
                    {
                        "problem_id": p.id,
                        "question_type": normalize_question_type(p.question_type),
                        "question": p.question,
                        "difficulty_layer": p.difficulty_layer,
                        "source_priority": problem_source_priority(p.source, p.problem_metadata),
                        "source_label": problem_source_label(p.problem_metadata),
                        "knowledge_points": extract_problem_concept_names(p.knowledge_points),
                        "points": pts,
                        "is_archived": bool(p.is_archived),
                    }
                )
        c_ids: list[uuid.UUID] = []
        for raw_cid in sec.get("concept_ids") or []:
            try:
                c_ids.append(uuid.UUID(str(raw_cid)))
            except ValueError:
                continue
        section_views.append(
            {
                "id": str(sec.get("id") or f"sec-{idx}"),
                "title": str(sec.get("title") or f"Section {idx}"),
                "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
                "points_per_question": pts,
                "target_count": int(sec.get("target_count") or len(pids) or 1),
                "gap_count": int(sec.get("gap_count") or 0),
                "concept_ids": c_ids,
                "problem_ids": pids,
                "problems": previews,
            }
        )

    return {
        **summary,
        "sections": section_views,
        "warnings": list(warnings or []),
    }


async def get_exam_paper_asset_or_404(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> GeneratedAsset:
    asset = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == paper_id,
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_PAPER,
                GeneratedAsset.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if asset is None:
        raise NotFoundError("Exam paper not found")
    return asset


async def get_exam_paper_for_read_or_404(
    db: AsyncSession,
    *,
    paper_id: uuid.UUID,
    user: User,
) -> tuple[GeneratedAsset, Course]:
    """只读读取试卷：管理员校验自有，访客校验所属课程已开放且试卷归属课程所有者。"""
    asset = (
        await db.execute(
            select(GeneratedAsset).where(
                GeneratedAsset.id == paper_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_PAPER,
                GeneratedAsset.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if asset is None or asset.course_id is None:
        raise NotFoundError("Exam paper not found")
    course = await get_course_for_read_or_404(db, asset.course_id, user=user)
    if asset.user_id != course.user_id:
        raise NotFoundError("Exam paper not found")
    return asset, course


async def list_exam_papers(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    viewer_user: User | None = None,
) -> list[dict[str, Any]]:
    """列出课程试卷（``user_id`` 为课程所有者；``viewer_user`` 为当前查看者，用于计算个人模考保护状态）。"""
    from services.auth.guest import is_guest_user
    from services.practice.exam_shield import compute_paper_shield_states

    rows = (
        await db.execute(
            select(GeneratedAsset)
            .where(
                GeneratedAsset.user_id == user_id,
                GeneratedAsset.course_id == course_id,
                GeneratedAsset.asset_type == ASSET_TYPE_EXAM_PAPER,
                GeneratedAsset.is_archived.is_(False),
            )
            .order_by(GeneratedAsset.updated_at.desc(), GeneratedAsset.created_at.desc())
        )
    ).scalars().all()
    items = [serialize_exam_paper_summary(r) for r in rows]
    if viewer_user is not None and items:
        states = await compute_paper_shield_states(
            db,
            user_id=viewer_user.id,
            is_guest=is_guest_user(viewer_user),
            course_ids=[course_id],
        )
        for it in items:
            it["paper_shield"] = states.get(it["id"])
    return items


async def _validate_paper_sections_and_dedupe(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    sections: list[ExamPaperSectionInput],
) -> list[dict[str, Any]]:
    """校验单卷内跨大题 problem_id 全局去重且均归属本课程。"""
    seen_pids: set[uuid.UUID] = set()
    all_pids: list[uuid.UUID] = []
    for sec in sections:
        for pid in sec.problem_ids:
            if pid in seen_pids:
                raise ValidationError(f"Duplicate problem_id '{pid}' across sections in the same paper.")
            seen_pids.add(pid)
            all_pids.append(pid)

    if all_pids:
        from services.practice.problem_repo import course_visible_problem_filter

        found_ids = set(
            (
                await db.execute(
                    select(PracticeProblem.id).where(
                        course_visible_problem_filter(course_id),
                        PracticeProblem.id.in_(all_pids),
                        PracticeProblem.is_archived.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        missing = [str(pid) for pid in all_pids if pid not in found_ids]
        if missing:
            raise ValidationError(f"Some problems do not belong to this course or are archived: {missing[:3]}")

    norm: list[dict[str, Any]] = []
    for idx, sec in enumerate(sections, start=1):
        target = sec.target_count if sec.target_count is not None else max(1, len(sec.problem_ids))
        gap = max(0, target - len(sec.problem_ids))
        norm.append(
            {
                "id": (sec.id or "").strip() or f"sec-{idx}-{uuid.uuid4().hex[:6]}",
                "title": sec.title.strip(),
                "question_type": sec.question_type,
                "points_per_question": round(float(sec.points_per_question), 2),
                "target_count": int(target),
                "gap_count": int(gap),
                "concept_ids": [str(cid) for cid in sec.concept_ids],
                "problem_ids": [str(pid) for pid in sec.problem_ids],
            }
        )
    return norm


async def create_manual_exam_paper(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    title: str,
    duration_minutes: int | None,
    source_label: str | None,
    source_priority: SourcePriority | None,
    sections: list[ExamPaperSectionInput],
    paper_kind: str | None = None,
    exam_shield: bool | None = None,
) -> dict[str, Any]:
    from services.practice.exam_shield import clean_paper_kind_and_shield

    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValidationError("Paper title cannot be empty.")
    norm_sections = await _validate_paper_sections_and_dedupe(
        db, course_id=course.id, sections=sections
    )
    cleaned_label = normalize_source_label(source_label)
    if cleaned_label:
        register_course_source_label(course, cleaned_label)

    total_q, total_pts, gap_total = _compute_paper_totals(norm_sections)
    asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course.id,
        asset_type=ASSET_TYPE_EXAM_PAPER,
        title=cleaned_title,
        content={
            "duration_minutes": duration_minutes,
            "sections": norm_sections,
        },
        metadata_={
            "origin": "manual",
            "template_id": None,
            "source_label": cleaned_label,
            "source_priority": source_priority,
            "total_points": total_pts,
            "total_questions": total_q,
            "gap_total": gap_total,
            **clean_paper_kind_and_shield({"paper_kind": paper_kind, "exam_shield": exam_shield}),
        },
        batch_id=uuid.uuid4(),
        version=1,
        is_archived=False,
    )
    db.add(asset)
    await db.flush()
    await db.refresh(asset)
    return await serialize_exam_paper_detail(db, asset)


async def update_exam_paper(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    paper_id: uuid.UUID,
    course: Course,
    fields_set: set[str],
    title: str | None = None,
    duration_minutes: int | None = None,
    source_label: str | None = None,
    sections: list[ExamPaperSectionInput] | None = None,
    paper_kind: str | None = None,
    exam_shield: bool | None = None,
) -> dict[str, Any]:
    from services.practice.exam_shield import clean_paper_kind_and_shield

    asset = await get_exam_paper_asset_or_404(db, user_id=user_id, paper_id=paper_id)
    new_content = dict(asset.content) if isinstance(asset.content, dict) else {}
    new_meta = dict(asset.metadata_) if isinstance(asset.metadata_, dict) else {}
    if "paper_kind" in fields_set or "exam_shield" in fields_set:
        new_meta.update(
            clean_paper_kind_and_shield(
                {
                    "paper_kind": paper_kind if "paper_kind" in fields_set else None,
                    "exam_shield": exam_shield if "exam_shield" in fields_set else None,
                }
            )
        )

    if "title" in fields_set:
        cleaned = (title or "").strip()
        if not cleaned:
            raise ValidationError("Paper title cannot be empty.")
        asset.title = cleaned

    if "duration_minutes" in fields_set:
        new_content["duration_minutes"] = duration_minutes

    if "source_label" in fields_set:
        cleaned_lbl = normalize_source_label(source_label)
        new_meta["source_label"] = cleaned_lbl
        if cleaned_lbl:
            register_course_source_label(course, cleaned_lbl)

    if "sections" in fields_set and sections is not None:
        norm_sections = await _validate_paper_sections_and_dedupe(
            db, course_id=course.id, sections=sections
        )
        new_content["sections"] = norm_sections
        total_q, total_pts, gap_total = _compute_paper_totals(norm_sections)
        new_meta["total_questions"] = total_q
        new_meta["total_points"] = total_pts
        new_meta["gap_total"] = gap_total

    asset.content = new_content
    asset.metadata_ = new_meta
    flag_modified(asset, "content")
    flag_modified(asset, "metadata_")
    asset.version = (asset.version or 1) + 1
    await db.flush()
    await db.refresh(asset)
    return await serialize_exam_paper_detail(db, asset)


async def delete_exam_paper(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> dict[str, Any]:
    asset = await get_exam_paper_asset_or_404(db, user_id=user_id, paper_id=paper_id)
    asset.is_archived = True
    from services.practice.exam_shield import SHIELD_TARGET_COURSE_PAPER, delete_paper_preferences

    await delete_paper_preferences(db, target_type=SHIELD_TARGET_COURSE_PAPER, target_ids=[asset.id])
    await db.flush()
    return {"id": asset.id, "archived": True}


def _match_section_candidates(
    all_problems: list[PracticeProblem],
    *,
    section: dict[str, Any],
    concept_canon_by_id: dict[str, str],
) -> list[PracticeProblem]:
    qtype = section.get("question_type")
    prio_filter = set(section.get("source_priorities") or []) or None
    label_filter = (
        {normalize_source_label(x).lower() for x in (section.get("source_labels") or []) if normalize_source_label(x)}
        or None
    )
    diff_filter = set(section.get("difficulty_layers") or []) or None

    c_mode = section.get("concept_mode") or "any"
    pool_ids = [str(cid) for cid in (section.get("concept_ids") or [])]
    quota_ids = [str(q.get("concept_id")) for q in (section.get("concept_quotas") or []) if q.get("concept_id")]
    pool_canons = {concept_canon_by_id[cid] for cid in pool_ids if cid in concept_canon_by_id}
    if c_mode == "quotas" and not pool_canons:
        pool_canons = {concept_canon_by_id[cid] for cid in quota_ids if cid in concept_canon_by_id}

    target_canon = normalize_question_type(qtype) if qtype else None
    matched: list[PracticeProblem] = []
    for p in all_problems:
        if target_canon and normalize_question_type(p.question_type) != target_canon:
            continue
        prio = problem_source_priority(p.source, p.problem_metadata)
        if prio_filter is not None and prio not in prio_filter:
            continue
        if label_filter is not None:
            p_lbl = problem_source_label(p.problem_metadata)
            if not p_lbl or p_lbl.lower() not in label_filter:
                continue
        if diff_filter is not None and (p.difficulty_layer or 2) not in diff_filter:
            continue
        if c_mode == "pool" and pool_canons:
            kps = {canonicalize_concept_name(kp) for kp in extract_problem_concept_names(p.knowledge_points)}
            if not (kps & pool_canons):
                continue
        matched.append(p)

    # 按五级来源优先级降序分层随机
    buckets: dict[int, list[PracticeProblem]] = defaultdict(list)
    for p in matched:
        prio = problem_source_priority(p.source, p.problem_metadata)
        buckets[_PRIORITY_RANK.get(prio, 99)].append(p)
    ordered: list[PracticeProblem] = []
    for rank in sorted(buckets.keys()):
        grp = buckets[rank]
        random.shuffle(grp)
        ordered.extend(grp)
    return ordered


async def _load_course_context_excerpt(db: AsyncSession, course_id: uuid.UUID) -> str:
    rows = (
        await db.execute(
            select(CourseContentTree.title, CourseContentTree.content)
            .where(
                CourseContentTree.course_id == course_id,
                CourseContentTree.retired_at.is_(None),
                CourseContentTree.content.is_not(None),
            )
            .order_by(CourseContentTree.order_index.asc())
            .limit(6)
        )
    ).all()
    chunks = [f"## {t}\n{(c or '')[:600]}" for t, c in rows if (c or "").strip()]
    return "\n\n".join(chunks)[:3000]


async def _generate_ai_gap_problems(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    gap_tasks: list[dict[str, Any]],
    llm_client=None,
) -> tuple[dict[tuple[int, int], list[PracticeProblem]], list[str]]:
    """无 DB 写锁阶段：批量为模板缺口调用扩展后的 generate_concept_questions 补齐正式入库题。"""
    if not gap_tasks:
        return {}, []

    # 预先只读加载概念与课程上下文
    concept_ids = list(
        {
            uuid.UUID(str(t["concept_id"]))
            for t in gap_tasks
            if t.get("concept_id")
        }
    )
    node_map: dict[str, KnowledgeNode] = {}
    if concept_ids:
        k_rows = (
            await db.execute(
                select(KnowledgeNode).where(
                    KnowledgeNode.course_id == course_id,
                    KnowledgeNode.id.in_(concept_ids),
                )
            )
        ).scalars().all()
        node_map = {str(n.id): n for n in k_rows}

    course_excerpt = await _load_course_context_excerpt(db, course_id)

    generated_map: dict[tuple[int, int], list[PracticeProblem]] = defaultdict(list)
    warnings: list[str] = []

    for task in gap_tasks:
        qtype = str(task["question_type"])
        if not get_question_type_spec(qtype).supports_auto_grading:
            warnings.append("ai_fill_skipped_free_response_section")
            continue
        need = int(task["need"])
        if need <= 0:
            continue
        diff_layers = task.get("difficulty_layers") or [2]
        lvl = str(diff_layers[0] if diff_layers else 2)
        cid = task.get("concept_id")
        k_node = node_map.get(str(cid)) if cid else None
        if k_node is not None:
            c_name = k_node.name
            c_desc = k_node.description
            c_node_id = k_node.content_node_id
            attach_tag = True
        else:
            c_name = str(task.get("fallback_title") or "Course Exam Topic")
            c_desc = None
            c_node_id = None
            attach_tag = False

        from services.problem_sets.access import ensure_course_default_problem_set_id

        default_set_id = await ensure_course_default_problem_set_id(db, course_id)
        probs, gen_warns = await generate_concept_questions(
            concept_name=c_name,
            concept_description=c_desc,
            context_excerpt=course_excerpt or c_name,
            course_id=course_id,
            content_node_id=c_node_id,
            missing_by_difficulty={lvl: need},
            llm_client=llm_client,
            target_question_type=qtype,
            bank_status="in_bank",
            attach_concept_tag=attach_tag,
            problem_set_id=default_set_id,
        )
        for w in gen_warns:
            if w not in warnings:
                warnings.append(w)
        if probs:
            key = (int(task["paper_idx"]), int(task["sec_idx"]))
            generated_map[key].extend(probs)

    return generated_map, warnings


async def generate_papers_from_template(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    template_id: uuid.UUID,
    count: int = 1,
    title_prefix: str | None = None,
    shortage_strategy: ShortageStrategy = "mark_gap",
    unanswered_only: bool = False,
    llm_client=None,
) -> dict[str, Any]:
    """按模板一次生成 1-10 套平行卷（支持三档缺口策略，无 DB 写锁调 AI）。"""
    tpl_asset = await get_exam_template_asset_or_404(db, user_id=user_id, template_id=template_id)
    if tpl_asset.course_id != course.id:
        raise NotFoundError("Exam template not found in this course")

    tpl_content = tpl_asset.content if isinstance(tpl_asset.content, dict) else {}
    tpl_sections = tpl_content.get("sections") if isinstance(tpl_content.get("sections"), list) else []
    if not tpl_sections:
        raise ValidationError("Exam template has no sections.")

    # 加载本课程全部可入卷的正式题（含已挂载题目集，in_bank，排除归档/诊断）
    from services.practice.problem_repo import course_visible_problem_filter

    rows = (
        await db.execute(
            select(PracticeProblem).where(
                course_visible_problem_filter(course.id),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalars().all()
    eligible = [
        p
        for p in rows
        if is_exam_paper_eligible_problem(p)
        and problem_bank_status(p.source, p.problem_metadata) == "in_bank"
    ]

    if unanswered_only and eligible:
        pids = [p.id for p in eligible]
        answered_ids = set(
            (
                await db.execute(
                    select(PracticeResult.problem_id)
                    .where(
                        PracticeResult.user_id == user_id,
                        PracticeResult.problem_id.in_(pids),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        eligible = [p for p in eligible if p.id not in answered_ids]

    # 加载课程概念 canonical 映射
    k_rows = (
        await db.execute(
            select(KnowledgeNode.id, KnowledgeNode.name, KnowledgeNode.canonical_name).where(
                KnowledgeNode.course_id == course.id
            )
        )
    ).all()
    concept_canon_by_id = {
        str(nid): canonicalize_concept_name(canon or name)
        for nid, name, canon in k_rows
        if canonicalize_concept_name(canon or name)
    }

    used_across_papers: set[uuid.UUID] = set()
    draft_papers: list[dict[str, Any]] = []
    gap_tasks: list[dict[str, Any]] = []
    prefix = (title_prefix or tpl_asset.title).strip()

    for paper_idx in range(count):
        used_in_paper: set[uuid.UUID] = set()
        built_sections: list[dict[str, Any]] = []

        for sec_idx, sec in enumerate(tpl_sections):
            target_cnt = int(sec.get("count", 1) or 1)
            pts = round(float(sec.get("points_per_question", 2.0) or 2.0), 2)
            c_mode = sec.get("concept_mode") or "any"
            candidates = _match_section_candidates(
                eligible, section=sec, concept_canon_by_id=concept_canon_by_id
            )

            picked: list[uuid.UUID] = []

            def _pick_from(pool: list[PracticeProblem], need_n: int, allow_cross_reuse: bool) -> list[uuid.UUID]:
                got: list[uuid.UUID] = []
                for p in pool:
                    if len(got) >= need_n:
                        break
                    if p.id in used_in_paper:
                        continue
                    if not allow_cross_reuse and p.id in used_across_papers:
                        continue
                    got.append(p.id)
                    used_in_paper.add(p.id)
                    used_across_papers.add(p.id)
                return got

            # 1) 若为 quotas 模式，先逐必考概念抽足子配额
            quota_missing: list[tuple[str | None, int]] = []
            if c_mode == "quotas":
                for q in sec.get("concept_quotas") or []:
                    cid = str(q.get("concept_id") or "")
                    q_cnt = int(q.get("count", 0) or 0)
                    canon = concept_canon_by_id.get(cid)
                    if not canon or q_cnt <= 0:
                        continue
                    c_pool = [
                        p
                        for p in candidates
                        if canon in {canonicalize_concept_name(kp) for kp in extract_problem_concept_names(p.knowledge_points)}
                    ]
                    got = _pick_from(c_pool, q_cnt, allow_cross_reuse=False)
                    if len(got) < q_cnt and shortage_strategy == "allow_reuse":
                        got.extend(_pick_from(c_pool, q_cnt - len(got), allow_cross_reuse=True))
                    picked.extend(got)
                    if len(got) < q_cnt:
                        quota_missing.append((cid, q_cnt - len(got)))

            # 2) 补齐本大题剩余名额
            remain = max(0, target_cnt - len(picked))
            if remain > 0:
                got_rest = _pick_from(candidates, remain, allow_cross_reuse=False)
                picked.extend(got_rest)
                remain = max(0, target_cnt - len(picked))
                if remain > 0 and shortage_strategy == "allow_reuse":
                    got_reuse = _pick_from(candidates, remain, allow_cross_reuse=True)
                    picked.extend(got_reuse)
                    remain = max(0, target_cnt - len(picked))

            if remain > 0 and shortage_strategy == "ai_fill":
                # 优先为未满的必考概念分配 AI 补题任务，剩余归通用
                assigned = 0
                for q_cid, q_miss in quota_missing:
                    take = min(q_miss, remain - assigned)
                    if take > 0:
                        gap_tasks.append(
                            {
                                "paper_idx": paper_idx,
                                "sec_idx": sec_idx,
                                "question_type": sec.get("question_type") or "mc",
                                "difficulty_layers": sec.get("difficulty_layers") or [2],
                                "concept_id": q_cid,
                                "need": take,
                                "fallback_title": course.name,
                            }
                        )
                        assigned += take
                if remain - assigned > 0:
                    pool_cids = sec.get("concept_ids") or []
                    gap_tasks.append(
                        {
                            "paper_idx": paper_idx,
                            "sec_idx": sec_idx,
                            "question_type": sec.get("question_type") or "mc",
                            "difficulty_layers": sec.get("difficulty_layers") or [2],
                            "concept_id": pool_cids[0] if pool_cids else None,
                            "need": remain - assigned,
                            "fallback_title": course.name,
                        }
                    )

            built_sections.append(
                {
                    "id": str(sec.get("id") or f"sec-{sec_idx + 1}"),
                    "title": str(sec.get("title") or f"Section {sec_idx + 1}"),
                    "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
                    "points_per_question": pts,
                    "target_count": target_cnt,
                    "gap_count": max(0, target_cnt - len(picked)),
                    "concept_ids": list(sec.get("concept_ids") or []),
                    "problem_ids": [str(pid) for pid in picked],
                }
            )

        paper_title = prefix if count == 1 else f"{prefix} #{paper_idx + 1}"
        draft_papers.append({"title": paper_title, "sections": built_sections})

    # 无写锁阶段：若为 ai_fill，批量补题
    generated_ai_count = 0
    warnings: list[str] = []
    if shortage_strategy == "ai_fill" and gap_tasks:
        gen_map, gen_warns = await _generate_ai_gap_problems(
            db, course_id=course.id, gap_tasks=gap_tasks, llm_client=llm_client
        )
        warnings.extend(gen_warns)
        for new_probs in gen_map.values():
            for p in new_probs:
                if p.id is None:
                    p.id = uuid.uuid4()
                db.add(p)
                generated_ai_count += 1
        if generated_ai_count > 0:
            await db.flush()
        for (p_idx, s_idx), new_probs in gen_map.items():
            sec = draft_papers[p_idx]["sections"][s_idx]
            existing_pids = list(sec["problem_ids"])
            for p in new_probs:
                existing_pids.append(str(p.id))
            sec["problem_ids"] = existing_pids
            sec["gap_count"] = max(0, int(sec["target_count"]) - len(existing_pids))

    # 短事务落库所有试卷
    created_assets: list[GeneratedAsset] = []
    batch_id = uuid.uuid4()
    for draft in draft_papers:
        total_q, total_pts, gap_total = _compute_paper_totals(draft["sections"])
        asset = GeneratedAsset(
            id=uuid.uuid4(),
            user_id=user_id,
            course_id=course.id,
            asset_type=ASSET_TYPE_EXAM_PAPER,
            title=draft["title"],
            content={
                "duration_minutes": tpl_content.get("duration_minutes"),
                "sections": draft["sections"],
            },
            metadata_={
                "origin": "template_generated",
                "template_id": str(tpl_asset.id),
                "source_label": None,
                "source_priority": None,
                "total_points": total_pts,
                "total_questions": total_q,
                "gap_total": gap_total,
            },
            batch_id=batch_id,
            version=1,
            is_archived=False,
        )
        db.add(asset)
        created_assets.append(asset)

    await db.flush()
    for a in created_assets:
        await db.refresh(a)

    return {
        "papers": [serialize_exam_paper_summary(a) for a in created_assets],
        "generated_ai_problems": generated_ai_count,
        "warnings": warnings,
    }


async def fill_exam_paper_gaps(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    paper_id: uuid.UUID,
    llm_client=None,
) -> dict[str, Any]:
    """对已有待补全卷按各大题缺口调用 AI 一键补齐。"""
    asset = await get_exam_paper_asset_or_404(db, user_id=user_id, paper_id=paper_id)
    content = dict(asset.content) if isinstance(asset.content, dict) else {}
    sections = [dict(s) for s in (content.get("sections") or []) if isinstance(s, dict)]

    gap_tasks: list[dict[str, Any]] = []
    for s_idx, sec in enumerate(sections):
        gap = int(sec.get("gap_count") or 0)
        if gap > 0:
            c_ids = sec.get("concept_ids") or []
            gap_tasks.append(
                {
                    "paper_idx": 0,
                    "sec_idx": s_idx,
                    "question_type": sec.get("question_type") or "mc",
                    "difficulty_layers": [2],
                    "concept_id": c_ids[0] if c_ids else None,
                    "need": gap,
                    "fallback_title": course.name,
                }
            )

    if not gap_tasks:
        return await serialize_exam_paper_detail(db, asset)

    gen_map, warnings = await _generate_ai_gap_problems(
        db, course_id=course.id, gap_tasks=gap_tasks, llm_client=llm_client
    )
    added_any = False
    for new_probs in gen_map.values():
        for p in new_probs:
            if p.id is None:
                p.id = uuid.uuid4()
            db.add(p)
            added_any = True
    if added_any:
        await db.flush()
    for (_, s_idx), new_probs in gen_map.items():
        pids = list(sections[s_idx].get("problem_ids") or [])
        pids.extend(str(p.id) for p in new_probs)
        sections[s_idx]["problem_ids"] = pids
        sections[s_idx]["gap_count"] = max(
            0, int(sections[s_idx].get("target_count") or len(pids)) - len(pids)
        )

    if added_any:
        content["sections"] = sections
        total_q, total_pts, gap_total = _compute_paper_totals(sections)
        meta = dict(asset.metadata_) if isinstance(asset.metadata_, dict) else {}
        meta["total_questions"] = total_q
        meta["total_points"] = total_pts
        meta["gap_total"] = gap_total
        asset.content = content
        asset.metadata_ = meta
        flag_modified(asset, "content")
        flag_modified(asset, "metadata_")
        asset.version = (asset.version or 1) + 1
        await db.flush()
        await db.refresh(asset)

    return await serialize_exam_paper_detail(db, asset, warnings=warnings)


def group_imported_problems_into_sections(
    ordered_problem_ids: list[uuid.UUID],
    prob_by_id: dict[uuid.UUID, PracticeProblem],
    section_points_by_type: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """按题型出现顺序自动归组导入题目为大题列表（保留原卷题序与默认/自定义分值）。"""
    grouped: dict[str, list[uuid.UUID]] = {}
    type_order: list[str] = []
    seen_pids: set[uuid.UUID] = set()
    for pid in ordered_problem_ids:
        if pid in seen_pids:
            continue
        p = prob_by_id.get(pid)
        if p is None or not is_exam_paper_eligible_problem(p):
            continue
        seen_pids.add(pid)
        canon_qtype = normalize_question_type(p.question_type)
        if canon_qtype not in grouped:
            grouped[canon_qtype] = []
            type_order.append(canon_qtype)
        grouped[canon_qtype].append(p.id)

    custom_pts: dict[str, float] = {}
    for raw_k, raw_v in (section_points_by_type or {}).items():
        if not isinstance(raw_v, (int, float)) or not math.isfinite(float(raw_v)) or float(raw_v) <= 0 or float(raw_v) > 200:
            raise ValidationError(f"Invalid points value for '{raw_k}': must be in (0, 200].")
        v = round(float(raw_v), 2)
        custom_pts[str(raw_k)] = v
        custom_pts.setdefault(normalize_question_type(str(raw_k)), v)

    sections: list[dict[str, Any]] = []
    for idx, qtype in enumerate(type_order, start=1):
        pids = grouped[qtype]
        spec = get_question_type_spec(qtype)
        pts = round(float(custom_pts.get(qtype, custom_pts.get(spec.canonical, spec.default_points))), 2)
        sec_title = f"{_cn_section_prefix(idx)}{spec.default_section_title if spec.canonical != 'unknown' else qtype}"
        sections.append(
            {
                "id": f"sec-{idx}-{uuid.uuid4().hex[:6]}",
                "title": sec_title,
                "question_type": qtype,
                "points_per_question": pts,
                "target_count": len(pids),
                "gap_count": 0,
                "concept_ids": [],
                "problem_ids": [str(pid) for pid in pids],
            }
        )
    return sections


def render_exam_paper_markdown(
    *,
    title: str,
    sections: list[dict[str, Any]],
    prob_map: dict[uuid.UUID, PracticeProblem],
    duration_minutes: int | None = None,
    include_answers: bool = False,
) -> tuple[str, str]:
    """将试卷大题与题面渲染为标准 Markdown，返回 ``(filename, markdown)``。"""
    total_q, total_pts, _ = _compute_paper_totals(sections)
    lines: list[str] = [f"# {title}", ""]
    meta_parts = [f"总分：{total_pts:g} 分", f"题数：{total_q} 题"]
    if duration_minutes:
        meta_parts.append(f"建议用时：{duration_minutes} 分钟")
    lines.append(" | ".join(meta_parts))
    lines.append("")

    answer_lines: list[str] = []
    q_num = 0
    for sec in sections:
        sec_title = str(sec.get("title") or "大题")
        pts = float(sec.get("points_per_question", 1.0) or 1.0)
        pids = sec.get("problem_ids") or []
        sec_total = round(len(pids) * pts, 2)
        lines.append(f"## {sec_title}（共 {len(pids)} 题，每题 {pts:g} 分，共 {sec_total:g} 分）")
        lines.append("")
        for raw_pid in pids:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError:
                continue
            p = prob_map.get(pid)
            if p is None:
                continue
            q_num += 1
            lines.append(f"{q_num}. {p.question}")
            if isinstance(p.options, dict) and p.options:
                for opt_k, opt_v in p.options.items():
                    lines.append(f"   - **{opt_k}.** {opt_v}")
            lines.append("")
            if include_answers:
                ans_text = (p.correct_answer or "").strip() or "（无参考答案 / 主观阅卷）"
                exp_text = (p.explanation or "").strip()
                answer_lines.append(f"- **第 {q_num} 题**：{ans_text}")
                if exp_text:
                    answer_lines.append(f"  - 解析：{exp_text}")

    if include_answers and answer_lines:
        lines.append("---")
        lines.append("")
        lines.append("## 参考答案与解析")
        lines.append("")
        lines.extend(answer_lines)

    safe_name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", title).strip("_") or "exam_paper"
    suffix = "_with_answers" if include_answers else ""
    return f"{safe_name}{suffix}.md", "\n".join(lines).strip() + "\n"


async def import_exam_paper(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    title: str,
    raw_text: str,
    input_format: str = "auto",
    duration_minutes: int | None = 120,
    source_priority: SourcePriority = "past_exam",
    source_label: str | None = None,
    section_points_by_type: dict[str, float] | None = None,
    use_llm_parser: bool = True,
    auto_complete_solutions: bool = True,
    filename: str | None = None,
    paper_kind: str | None = None,
    exam_shield: bool | None = None,
) -> dict[str, Any]:
    """整卷导入：复用 import_practice_problems 统一入题库（带 source_priority + source_label），按题序归组创建试卷。"""
    from services.practice.exam_shield import clean_paper_kind_and_shield

    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValidationError("Paper title cannot be empty.")
    effective_label = normalize_source_label(source_label) or normalize_source_label(cleaned_title)

    res = await import_practice_problems(
        db,
        course_id=course.id,
        raw_text=raw_text,
        input_format=input_format,
        skip_duplicates=True,
        dry_run=False,
        check_coverage=False,
        use_llm_parser=use_llm_parser,
        auto_complete_solutions=auto_complete_solutions,
        source_priority=source_priority,
        source_label=effective_label,
        filename=filename,
    )

    if effective_label:
        register_course_source_label(course, effective_label)

    if not res.ordered_problem_ids:
        raise ValidationError("No valid questions were parsed from the uploaded exam paper.")

    prob_rows = (
        await db.execute(
            select(PracticeProblem).where(PracticeProblem.id.in_(res.ordered_problem_ids))
        )
    ).scalars().all()
    prob_by_id = {p.id: p for p in prob_rows}

    sections = group_imported_problems_into_sections(
        res.ordered_problem_ids,
        prob_by_id,
        section_points_by_type=section_points_by_type,
    )
    if not sections:
        raise ValidationError("No exam-eligible questions were found in the imported paper.")

    total_q, total_pts, gap_total = _compute_paper_totals(sections)
    asset = await create_exam_paper_asset(
        db,
        user_id=user_id,
        course_id=course.id,
        title=cleaned_title,
        duration_minutes=duration_minutes,
        sections=sections,
        origin="imported",
        source_label=effective_label,
        source_priority=source_priority,
        paper_kind=paper_kind,
        exam_shield=exam_shield,
    )
    return await serialize_exam_paper_detail(db, asset, warnings=res.warnings)


def compute_paper_totals(sections: list[dict[str, Any]]) -> tuple[int, float, int]:
    """公开包装：计算试卷总题数、总分与缺口数（供跨模块安全复用）。"""
    return _compute_paper_totals(sections)


async def create_exam_paper_asset(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID,
    title: str,
    duration_minutes: int,
    sections: list[dict[str, Any]],
    origin: str = "imported",
    template_id: str | None = None,
    source_label: str | None = None,
    source_priority: str = "past_exam",
    paper_kind: str | None = None,
    exam_shield: bool | None = None,
    year: int | None = None,
) -> GeneratedAsset:
    """统一创建课程级 exam_paper GeneratedAsset（严格遵循 content + metadata_ 契约）。"""
    from services.practice.exam_shield import clean_paper_kind_and_shield

    total_q, total_pts, gap_total = _compute_paper_totals(sections)
    meta: dict[str, Any] = {
        "origin": origin,
        "template_id": template_id,
        "source_label": source_label,
        "source_priority": source_priority,
        "total_points": total_pts,
        "total_questions": total_q,
        "gap_total": gap_total,
        **clean_paper_kind_and_shield({"paper_kind": paper_kind, "exam_shield": exam_shield}),
    }
    if year is not None:
        meta["year"] = year
    asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        asset_type=ASSET_TYPE_EXAM_PAPER,
        title=(title or "Imported Exam Paper").strip()[:200],
        content={
            "duration_minutes": max(5, min(600, int(duration_minutes))),
            "sections": sections,
        },
        metadata_=meta,
        batch_id=uuid.uuid4(),
        version=1,
        is_archived=False,
    )
    db.add(asset)
    await db.flush()
    await db.refresh(asset)
    return asset


async def export_exam_paper_markdown(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    paper_id: uuid.UUID,
    include_answers: bool = False,
    paper: GeneratedAsset | None = None,
    is_guest: bool = False,
) -> dict[str, Any]:
    """将试卷导出为 Markdown（纯试题版 / 含参考答案与解析版），考中禁止导出答案。

    ``user_id`` 始终代表当前操作者（用于防泄题查询当前操作者是否有进行中考试）；
    若外部已通过 ``get_exam_paper_for_read_or_404`` 校验并传入 ``paper``，则直接使用之。
    访客模式（``is_guest=True``）跳过服务端 ``QuizRound`` 查询，由前端本地活跃考试状态控制防泄题。
    """
    asset = (
        paper
        if paper is not None
        else await get_exam_paper_asset_or_404(db, user_id=user_id, paper_id=paper_id)
    )

    if include_answers and not is_guest:
        # D23 防泄题：检查当前用户是否存在基于该 paper_id 且进行中的模拟考
        active_round_ids = (
            await db.execute(
                select(QuizRound.id).where(
                    QuizRound.user_id == user_id,
                    QuizRound.course_id == asset.course_id,
                    QuizRound.kind == "exam",
                    QuizRound.status == "in_progress",
                )
            )
        ).scalars().all()
        if active_round_ids:
            metas = (
                await db.execute(
                    select(GeneratedAsset).where(
                        GeneratedAsset.user_id == user_id,
                        GeneratedAsset.asset_type == ASSET_TYPE_EXAM_ROUND_META,
                        GeneratedAsset.batch_id.in_(active_round_ids),
                    )
                )
            ).scalars().all()
            for m in metas:
                c = m.content if isinstance(m.content, dict) else {}
                if str(c.get("paper_id") or "") == str(paper_id):
                    raise ConflictError(
                        "Cannot export answer key while an exam based on this paper is in progress."
                    )

    content = asset.content if isinstance(asset.content, dict) else {}
    sections = content.get("sections") if isinstance(content.get("sections"), list) else []
    duration = content.get("duration_minutes")

    all_pids: list[uuid.UUID] = []
    for sec in sections:
        for raw_pid in sec.get("problem_ids") or []:
            try:
                all_pids.append(uuid.UUID(str(raw_pid)))
            except ValueError:
                continue
    prob_map: dict[uuid.UUID, PracticeProblem] = {}
    if all_pids:
        rows = (
            await db.execute(
                select(PracticeProblem).where(PracticeProblem.id.in_(list(dict.fromkeys(all_pids))))
            )
        ).scalars().all()
        prob_map = {p.id: p for p in rows}

    filename, markdown = render_exam_paper_markdown(
        title=asset.title,
        sections=sections,
        prob_map=prob_map,
        duration_minutes=duration,
        include_answers=include_answers,
    )
    return {
        "paper_id": asset.id,
        "filename": filename,
        "include_answers": include_answers,
        "markdown": markdown,
    }


async def autofill_exam_paper_workbench(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course: Course,
    sections: list[dict[str, Any]],
    template_id: uuid.UUID | None = None,
    problem_set_id: uuid.UUID | None = None,
    content_node_ids: list[uuid.UUID] | None = None,
    unanswered_only: bool = False,
) -> dict[str, Any]:
    """组卷工作台只读智能补齐（零写库，复用 _match_section_candidates，无循环导入）。"""
    from services.content.subtree import resolve_allowed_node_ids_multi
    from services.practice.problem_repo import (
        course_visible_problem_filter,
        effective_content_node_expr,
        left_join_course_binding,
    )

    tpl_sections_by_id: dict[str, dict[str, Any]] = {}
    tpl_sections_list: list[dict[str, Any]] = []
    if template_id is not None:
        tpl_asset = await get_exam_template_asset_or_404(db, user_id=user_id, template_id=template_id)
        if tpl_asset.course_id != course.id:
            raise NotFoundError("Exam template not found in this course")
        tpl_content = tpl_asset.content if isinstance(tpl_asset.content, dict) else {}
        raw_tpl_secs = tpl_content.get("sections") if isinstance(tpl_content.get("sections"), list) else []
        for s in raw_tpl_secs:
            if isinstance(s, dict):
                tpl_sections_list.append(s)
                if s.get("id"):
                    tpl_sections_by_id[str(s["id"])] = s

    # 强制以 left_join_course_binding 起手，确保 effective_content_node_expr 不产生隐式 CROSS JOIN
    stmt = left_join_course_binding(select(PracticeProblem), course.id).where(
        course_visible_problem_filter(course.id),
        PracticeProblem.is_archived.is_(False),
        PracticeProblem.is_diagnostic.is_(False),
    )
    if problem_set_id is not None:
        stmt = stmt.where(PracticeProblem.problem_set_id == problem_set_id)
    if content_node_ids:
        allowed_node_ids = await resolve_allowed_node_ids_multi(
            db, course.id, content_node_ids, include_descendants=True
        )
        if allowed_node_ids is not None:
            stmt = stmt.where(effective_content_node_expr(course.id).in_(list(allowed_node_ids)))

    rows = list((await db.execute(stmt)).scalars().all())
    eligible = [
        p
        for p in rows
        if is_exam_paper_eligible_problem(p)
        and problem_bank_status(p.source, p.problem_metadata) == "in_bank"
    ]

    if unanswered_only and eligible:
        pids = [p.id for p in eligible]
        answered_ids = set(
            (
                await db.execute(
                    select(PracticeResult.problem_id)
                    .where(
                        PracticeResult.user_id == user_id,
                        PracticeResult.problem_id.in_(pids),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        eligible = [p for p in eligible if p.id not in answered_ids]

    k_rows = (
        await db.execute(
            select(KnowledgeNode.id, KnowledgeNode.name, KnowledgeNode.canonical_name).where(
                KnowledgeNode.course_id == course.id
            )
        )
    ).all()
    concept_canon_by_id = {
        str(nid): canonicalize_concept_name(canon or name)
        for nid, name, canon in k_rows
        if canonicalize_concept_name(canon or name)
    }

    # 收集全卷已有题并查出其知识点（用于 quotas 扣减与全局去重）
    global_used: set[uuid.UUID] = set()
    for sec in sections:
        for pid in sec.get("existing_problem_ids") or []:
            try:
                global_used.add(uuid.UUID(str(pid)))
            except ValueError:
                continue

    existing_prob_map: dict[uuid.UUID, PracticeProblem] = {}
    if global_used:
        ex_rows = (
            await db.execute(
                select(PracticeProblem).where(
                    course_visible_problem_filter(course.id),
                    PracticeProblem.id.in_(list(global_used)),
                )
            )
        ).scalars().all()
        existing_prob_map = {p.id: p for p in ex_rows}

    out_sections: list[dict[str, Any]] = []
    filled_count = 0
    remaining_gap_total = 0
    warnings: list[str] = []

    for idx, sec in enumerate(sections):
        sec_id = str(sec.get("id") or f"sec-{idx + 1}")
        pts = round(float(sec.get("points_per_question", 2.0) or 2.0), 2)
        target_cnt = int(sec.get("target_count", 1) or 1)
        existing_pids: list[uuid.UUID] = []
        for raw_pid in sec.get("existing_problem_ids") or []:
            try:
                existing_pids.append(uuid.UUID(str(raw_pid)))
            except ValueError:
                continue

        need = max(0, target_cnt - len(existing_pids))
        if need == 0:
            out_sections.append(
                {"section_id": sec_id, "added_problems": [], "remaining_gap": 0}
            )
            continue

        # 按 section.id 继承模板大题级规则（未命中按同序回退）
        tpl_sec = tpl_sections_by_id.get(sec_id)
        if tpl_sec is None and idx < len(tpl_sections_list):
            tpl_sec = tpl_sections_list[idx]

        merged_sec: dict[str, Any] = {
            "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
            "source_priorities": (
                sec["source_priorities"]
                if sec.get("source_priorities") is not None
                else (tpl_sec.get("source_priorities") if tpl_sec else None)
            ),
            "source_labels": (
                sec["source_labels"]
                if sec.get("source_labels") is not None
                else (tpl_sec.get("source_labels") if tpl_sec else None)
            ),
            "difficulty_layers": (
                sec["difficulty_layers"]
                if sec.get("difficulty_layers") is not None
                else (tpl_sec.get("difficulty_layers") if tpl_sec else None)
            ),
            "concept_mode": (
                sec["concept_mode"]
                if sec.get("concept_mode") is not None
                else (tpl_sec.get("concept_mode") if tpl_sec else "any")
            ),
            "concept_ids": (
                [str(x) for x in sec["concept_ids"]]
                if sec.get("concept_ids") is not None
                else (list(tpl_sec.get("concept_ids") or []) if tpl_sec else [])
            ),
            "concept_quotas": (
                sec["concept_quotas"]
                if sec.get("concept_quotas") is not None
                else (list(tpl_sec.get("concept_quotas") or []) if tpl_sec else [])
            ),
        }

        candidates = _match_section_candidates(
            eligible, section=merged_sec, concept_canon_by_id=concept_canon_by_id
        )

        picked: list[PracticeProblem] = []

        def _pick_from(pool: list[PracticeProblem], limit_n: int) -> list[PracticeProblem]:
            got: list[PracticeProblem] = []
            for p in pool:
                if len(got) >= limit_n:
                    break
                if p.id in global_used:
                    continue
                global_used.add(p.id)
                got.append(p)
            return got

        # quotas 模式下先扣减本大题已有题已覆盖的概念数，再以 need - len(picked) 封顶补齐
        if (merged_sec.get("concept_mode") or "any") == "quotas":
            existing_canon_counts: dict[str, int] = defaultdict(int)
            for ep_id in existing_pids:
                ep = existing_prob_map.get(ep_id)
                if ep is None:
                    continue
                for kp in extract_problem_concept_names(ep.knowledge_points):
                    c = canonicalize_concept_name(kp)
                    if c:
                        existing_canon_counts[c] += 1

            for q in merged_sec.get("concept_quotas") or []:
                if len(picked) >= need:
                    break
                cid = str(q.get("concept_id") or "")
                q_cnt = int(q.get("count", 0) or 0)
                canon = concept_canon_by_id.get(cid)
                if not canon or q_cnt <= 0:
                    continue
                rem_quota = max(0, q_cnt - existing_canon_counts.get(canon, 0))
                take_cap = min(rem_quota, need - len(picked))
                if take_cap <= 0:
                    continue
                c_pool = [
                    p
                    for p in candidates
                    if canon in {canonicalize_concept_name(kp) for kp in extract_problem_concept_names(p.knowledge_points)}
                ]
                picked.extend(_pick_from(c_pool, take_cap))

        remain = max(0, need - len(picked))
        if remain > 0:
            picked.extend(_pick_from(candidates, remain))

        added_previews = [
            {
                "problem_id": p.id,
                "question_type": normalize_question_type(p.question_type),
                "question": p.question,
                "difficulty_layer": p.difficulty_layer,
                "source_priority": problem_source_priority(p.source, p.problem_metadata),
                "source_label": problem_source_label(p.problem_metadata),
                "knowledge_points": extract_problem_concept_names(p.knowledge_points),
                "points": pts,
                "is_archived": bool(p.is_archived),
            }
            for p in picked
        ]
        rem_gap = max(0, need - len(picked))
        filled_count += len(picked)
        remaining_gap_total += rem_gap
        out_sections.append(
            {
                "section_id": sec_id,
                "added_problems": added_previews,
                "remaining_gap": rem_gap,
            }
        )

    if remaining_gap_total > 0:
        warnings.append(f"workbench_autofill_shortage:{remaining_gap_total}")

    return {
        "sections": out_sections,
        "filled_count": filled_count,
        "remaining_gap_total": remaining_gap_total,
        "warnings": warnings,
    }


async def publish_exam_paper_to_problem_set(
    db: AsyncSession,
    *,
    user: User,
    course: Course,
    title: str,
    sections: list[dict[str, Any]],
    duration_minutes: int | None = None,
    source_label: str | None = None,
    target_problem_set_id: uuid.UUID | None = None,
    new_set_title: str | None = None,
    new_set_description: str | None = None,
    new_set_visibility: str = "private",
    mount_to_course: bool = True,
    year: int | None = None,
) -> dict[str, Any]:
    """将课程试卷（已保存或工作台草稿）一键发布为真题集（past_papers）套卷（service 层仅 flush，由 router 统一 commit）。"""
    from models.problem_set import ProblemSet, ProblemSetSection
    from services.practice.problem_repo import course_visible_problem_filter
    from services.problem_sets.access import (
        get_problem_set_for_edit_or_404,
        validate_visibility_change,
    )
    from services.problem_sets.mounting import mount_problem_set_to_course
    from services.problem_sets.service import validate_and_normalize_paper_config

    cleaned_paper_title = (title or "").strip()[:200]
    if not cleaned_paper_title:
        raise ValidationError("Paper title cannot be empty.")

    # 1. 解析并校验目标真题集（二选一互斥）
    has_existing = target_problem_set_id is not None
    has_new = bool((new_set_title or "").strip())
    if has_existing == has_new:
        raise ValidationError("Must specify exactly one of target_problem_set_id or new_set_title.")

    if has_existing and target_problem_set_id is not None:
        target_ps = await get_problem_set_for_edit_or_404(db, target_problem_set_id, user)
    else:
        cleaned_set_title = (new_set_title or "").strip()[:200]
        if not cleaned_set_title:
            raise ValidationError("New problem set title cannot be empty.")
        temp = ProblemSet(owner_id=user.id, visibility="private", is_featured=False)
        validate_visibility_change(
            temp,
            user,
            new_visibility=new_set_visibility,
            new_featured=False,
        )
        target_ps = ProblemSet(
            owner_id=user.id,
            title=cleaned_set_title,
            description=(new_set_description or "").strip() or None,
            organization_mode="past_papers",
            visibility=new_set_visibility,
            is_featured=False,
            is_course_default=False,
            tags=[],
        )
        db.add(target_ps)
        await db.flush()

    # 2. 严格校验源大题与跨大题 problem_id 去重、非空卷、可见性与可考性
    seen_pids: set[uuid.UUID] = set()
    ordered_src_pids: list[uuid.UUID] = []
    parsed_sections: list[dict[str, Any]] = []
    for idx, sec in enumerate(sections, start=1):
        raw_pids = sec.get("problem_ids") or []
        sec_pids: list[uuid.UUID] = []
        for raw_pid in raw_pids:
            try:
                pid = uuid.UUID(str(raw_pid))
            except ValueError as exc:
                raise ValidationError(f"Invalid problem_id '{raw_pid}'.") from exc
            if pid in seen_pids:
                raise ValidationError(f"Duplicate problem_id '{pid}' across sections in the same paper.")
            seen_pids.add(pid)
            ordered_src_pids.append(pid)
            sec_pids.append(pid)
        pts = round(float(sec.get("points_per_question", 2.0) or 2.0), 2)
        if not math.isfinite(pts) or pts <= 0 or pts > 200:
            raise ValidationError("points_per_question must be in (0, 200].")
        parsed_sections.append(
            {
                "id": str(sec.get("id") or f"sec-{idx}-{uuid.uuid4().hex[:6]}"),
                "title": str(sec.get("title") or f"Section {idx}").strip()[:200] or f"Section {idx}",
                "question_type": normalize_question_type(str(sec.get("question_type") or "mc")),
                "points_per_question": pts,
                "target_count": sec.get("target_count"),
                "problem_ids": sec_pids,
            }
        )

    if not ordered_src_pids:
        raise ValidationError("Cannot publish an empty exam paper with 0 problems.")

    src_rows = (
        await db.execute(
            select(PracticeProblem).where(
                course_visible_problem_filter(course.id),
                PracticeProblem.id.in_(ordered_src_pids),
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalars().all()
    src_by_id = {p.id: p for p in src_rows}
    missing_ids = [str(pid) for pid in ordered_src_pids if pid not in src_by_id]
    if missing_ids:
        raise ValidationError(
            f"Some problems are hidden, archived, or do not belong to this course ({len(missing_ids)} invalid)."
        )
    ineligible_ids = [
        str(pid) for pid in ordered_src_pids if not is_exam_paper_eligible_problem(src_by_id[pid])
    ]
    if ineligible_ids:
        raise ValidationError(
            f"Some selected problems are not exam-eligible (e.g. missing objective answer): {len(ineligible_ids)} invalid."
        )

    # 3. 创建目标套卷 Section 并获取 ID
    max_sec_ord = (
        await db.execute(
            select(func.max(ProblemSetSection.order_index)).where(
                ProblemSetSection.problem_set_id == target_ps.id
            )
        )
    ).scalar_one_or_none()
    next_sec_ord = (int(max_sec_ord) + 1) if max_sec_ord is not None else 0

    paper_sec = ProblemSetSection(
        problem_set_id=target_ps.id,
        parent_id=None,
        section_type="paper",
        title=cleaned_paper_title,
        order_index=next_sec_ord,
        paper_config=None,
    )
    db.add(paper_sec)
    await db.flush()

    # 4. 复用同集题（必要时从 staging 升格 in_bank）；非同集题深拷贝并清洗课程私有元数据
    max_prob_ord = (
        await db.execute(
            select(func.max(PracticeProblem.order_index)).where(
                PracticeProblem.problem_set_id == target_ps.id,
                PracticeProblem.is_archived.is_(False),
                PracticeProblem.is_diagnostic.is_(False),
            )
        )
    ).scalar_one_or_none() or 0

    remapped_id_by_src: dict[uuid.UUID, uuid.UUID] = {}
    cloned_count = 0
    reused_count = 0
    ord_cursor = int(max_prob_ord)

    for src_pid in ordered_src_pids:
        p = src_by_id[src_pid]
        if p.problem_set_id == target_ps.id:
            remapped_id_by_src[src_pid] = p.id
            reused_count += 1
            meta = dict(p.problem_metadata) if isinstance(p.problem_metadata, dict) else {}
            if problem_bank_status(p.source, meta) != "in_bank" or meta.get("bank_status") == "staging":
                meta["bank_status"] = "in_bank"
                p.problem_metadata = meta
                flag_modified(p, "problem_metadata")
            continue

        ord_cursor += 1
        new_pid = uuid.uuid4()
        sanitized_meta = (
            copy.deepcopy(p.problem_metadata) if isinstance(p.problem_metadata, dict) else {}
        )
        sanitized_meta.pop("problem_code", None)
        sanitized_meta.pop("note_coverage", None)
        sanitized_meta.pop("chapter_assignment_source", None)
        sanitized_meta.pop("source_course_id", None)
        sanitized_meta["bank_status"] = "in_bank"
        sanitized_meta["cloned_from_problem_id"] = str(p.id)

        cloned = PracticeProblem(
            id=new_pid,
            course_id=None,
            problem_set_id=target_ps.id,
            section_id=paper_sec.id,
            content_node_id=None,
            question_type=p.question_type,
            question=p.question,
            options=copy.deepcopy(p.options) if p.options is not None else None,
            correct_answer=p.correct_answer,
            explanation=p.explanation,
            order_index=ord_cursor,
            knowledge_points=list(p.knowledge_points) if isinstance(p.knowledge_points, list) else None,
            source=p.source,
            source_batch_id=None,
            source_version=1,
            is_archived=False,
            difficulty_layer=p.difficulty_layer,
            problem_metadata=sanitized_meta,
            parent_problem_id=None,
            is_diagnostic=False,
            source_owner="user",
            locked=False,
        )
        db.add(cloned)
        remapped_id_by_src[src_pid] = new_pid
        cloned_count += 1

    # 显式 flush 使新建克隆题在后续 paper_config 归属校验中可见
    await db.flush()

    remapped_sections = [
        {
            "id": sec["id"],
            "title": sec["title"],
            "question_type": sec["question_type"],
            "points_per_question": sec["points_per_question"],
            "target_count": sec["target_count"],
            "problem_ids": [str(remapped_id_by_src[pid]) for pid in sec["problem_ids"]],
        }
        for sec in parsed_sections
    ]
    cleaned_label = normalize_source_label(source_label)
    raw_cfg = {
        "duration_minutes": duration_minutes,
        "year": year,
        "source_label": cleaned_label,
        "origin": "published_from_course",
        "sections": remapped_sections,
    }
    norm_cfg = await validate_and_normalize_paper_config(
        db, problem_set_id=target_ps.id, raw_config=raw_cfg
    )
    paper_sec.paper_config = norm_cfg
    flag_modified(paper_sec, "paper_config")

    now_utc = datetime.now(timezone.utc)
    paper_sec.updated_at = now_utc
    target_ps.updated_at = now_utc
    await db.flush()

    mounted = False
    if mount_to_course:
        await mount_problem_set_to_course(
            db, course_id=course.id, problem_set_id=target_ps.id, user=user
        )
        mounted = True

    await db.flush()
    return {
        "problem_set_id": target_ps.id,
        "problem_set_title": target_ps.title,
        "section_id": paper_sec.id,
        "paper_title": paper_sec.title,
        "cloned_count": cloned_count,
        "reused_count": reused_count,
        "total_questions": len(ordered_src_pids),
        "total_points": float((norm_cfg or {}).get("total_points") or 0.0),
        "mounted_to_course": mounted,
    }
