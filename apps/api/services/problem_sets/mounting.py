"""课程挂载题目集、卸载、排序、一键 Fork、练习册一键初始化章节与批量映射服务（v0.45.0）。"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.problem_set import (
    CourseProblemBinding,
    CourseProblemSet,
    ProblemSet,
    ProblemSetSection,
)
from models.user import User
from services.course_access import get_course_or_404
from services.practice.problem_repo import (
    effective_problem_content_node_id,
    load_course_problem_bindings,
    set_course_problem_chapter,
    upsert_course_problem_binding,
)
from services.problem_sets.access import (
    can_edit_problem_set,
    can_read_problem_set,
    get_problem_set_for_read_or_404,
)


def _topo_sort_sections(sections: list[ProblemSetSection]) -> list[ProblemSetSection]:
    """按父先于子 + order_index + created_at 拓扑排序题目集分组。"""
    by_parent: dict[uuid.UUID | None, list[ProblemSetSection]] = {}
    id_set = {s.id for s in sections}
    for sec in sections:
        parent_key = sec.parent_id if sec.parent_id in id_set else None
        by_parent.setdefault(parent_key, []).append(sec)
    for children in by_parent.values():
        children.sort(key=lambda s: (int(s.order_index or 0), s.created_at))

    ordered: list[ProblemSetSection] = []
    visited: set[uuid.UUID] = set()

    def walk(parent_id: uuid.UUID | None) -> None:
        for child in by_parent.get(parent_id, []):
            if child.id in visited:
                continue
            visited.add(child.id)
            ordered.append(child)
            walk(child.id)

    walk(None)
    # 兜底：若存在环状 parent_id，补齐剩余分组防止漏拷
    for sec in sorted(sections, key=lambda s: (int(s.order_index or 0), s.created_at)):
        if sec.id not in visited:
            visited.add(sec.id)
            ordered.append(sec)
    return ordered


async def _serialize_mounted_set_item(
    db: AsyncSession,
    *,
    course: Course,
    link: CourseProblemSet,
    ps: ProblemSet,
    owner_name: str | None,
    user: User,
) -> dict[str, Any]:
    """序列化单个课程已挂载题目集条目（含可用性、题数、映射数、隐藏数与分组摘要）。"""
    is_readable = can_read_problem_set(ps, user)
    is_unavailable = not is_readable

    sections_out: list[dict[str, Any]] = []
    active_problem_count = 0
    hidden_problem_count = 0
    mapped_problem_count = 0

    if not is_unavailable:
        problems = list(
            (
                await db.execute(
                    select(PracticeProblem).where(
                        PracticeProblem.problem_set_id == ps.id,
                        PracticeProblem.is_archived.is_(False),
                        PracticeProblem.is_diagnostic.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        active_problem_count = len(problems)
        bindings = await load_course_problem_bindings(db, course.id, [p.id for p in problems])
        sec_problem_counts: dict[uuid.UUID, int] = {}
        sec_chapter_votes: dict[uuid.UUID, dict[uuid.UUID, int]] = {}
        for p in problems:
            b = bindings.get(p.id)
            if b is not None and b.is_hidden:
                hidden_problem_count += 1
            eff_node = effective_problem_content_node_id(course.id, p, b)
            if eff_node is not None:
                mapped_problem_count += 1
            if p.section_id is not None:
                sec_problem_counts[p.section_id] = sec_problem_counts.get(p.section_id, 0) + 1
                if eff_node is not None:
                    votes = sec_chapter_votes.setdefault(p.section_id, {})
                    votes[eff_node] = votes.get(eff_node, 0) + 1

        sec_rows = list(
            (
                await db.execute(
                    select(ProblemSetSection)
                    .where(ProblemSetSection.problem_set_id == ps.id)
                    .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        from services.auth.guest import is_guest_user
        from services.practice.exam_shield import compute_paper_shield_states
        from services.problem_sets.service import compute_section_rollup_counts

        rollup_counts = compute_section_rollup_counts(sec_rows, sec_problem_counts)
        shield_states: dict[uuid.UUID, dict[str, Any]] = {}
        if any(sec.section_type == "paper" for sec in sec_rows):
            shield_states = await compute_paper_shield_states(
                db,
                user_id=user.id,
                is_guest=is_guest_user(user),
                problem_set_ids=[ps.id],
            )

        for sec in sec_rows:
            votes = sec_chapter_votes.get(sec.id, {})
            primary_node_id = (
                max(votes.items(), key=lambda kv: kv[1])[0] if votes else None
            )
            sections_out.append(
                {
                    "id": str(sec.id),
                    "parent_id": str(sec.parent_id) if sec.parent_id else None,
                    "section_type": sec.section_type,
                    "title": sec.title,
                    "description": sec.description,
                    "order_index": int(sec.order_index or 0),
                    "problem_count": rollup_counts.get(sec.id, 0),
                    "paper_config": sec.paper_config,
                    "paper_shield": shield_states.get(sec.id),
                    "mapped_content_node_id": str(primary_node_id) if primary_node_id else None,
                }
            )

    return {
        "mount_id": str(link.id),
        "problem_set_id": str(ps.id),
        "title": ps.title,
        "description": ps.description,
        "organization_mode": ps.organization_mode,
        "visibility": ps.visibility,
        "is_default": bool(link.is_default),
        "sort_order": int(link.sort_order or 0),
        "is_owner": ps.owner_id == user.id,
        "can_edit": can_edit_problem_set(ps, user),
        "owner_name": owner_name,
        "is_unavailable": is_unavailable,
        "active_problem_count": active_problem_count,
        "hidden_problem_count": hidden_problem_count,
        "mapped_problem_count": mapped_problem_count,
        "section_count": len(sections_out),
        "chapter_section_count": sum(1 for s in sections_out if s["section_type"] == "chapter"),
        "paper_section_count": sum(1 for s in sections_out if s["section_type"] == "paper"),
        "sections": sections_out,
        "mounted_at": link.created_at.isoformat() if link.created_at else None,
    }


async def list_course_mounted_problem_sets(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    user: User,
) -> list[dict[str, Any]]:
    """列出课程下全部已挂载的题目集（默认题集排首位，其余按 sort_order 升序）。

    收敛为 3~4 条批量轻列 SQL（零题目正文加载，彻底消除按题集数量的 N+1 放大）。
    """
    from services.auth.guest import is_guest_user
    from services.practice.exam_shield import compute_paper_shield_states
    from services.practice.problem_repo import left_join_course_binding
    from services.problem_sets.service import compute_section_rollup_counts

    course = await get_course_or_404(db, course_id, user_id=user.id)
    rows = (
        await db.execute(
            select(CourseProblemSet, ProblemSet, User.name)
            .join(ProblemSet, ProblemSet.id == CourseProblemSet.problem_set_id)
            .outerjoin(User, User.id == ProblemSet.owner_id)
            .where(CourseProblemSet.course_id == course.id)
            .order_by(
                CourseProblemSet.is_default.desc(),
                CourseProblemSet.sort_order.asc(),
                CourseProblemSet.created_at.asc(),
            )
        )
    ).all()
    if not rows:
        return []

    readable_by_psid: dict[uuid.UUID, bool] = {
        ps.id: can_read_problem_set(ps, user) for _, ps, _ in rows
    }
    readable_set_ids = [ps_id for ps_id, ok in readable_by_psid.items() if ok]

    active_counts: dict[uuid.UUID, int] = {}
    hidden_counts: dict[uuid.UUID, int] = {}
    mapped_counts: dict[uuid.UUID, int] = {}
    sec_problem_counts: dict[uuid.UUID, dict[uuid.UUID, int]] = {}
    sec_chapter_votes: dict[uuid.UUID, dict[uuid.UUID, dict[uuid.UUID, int]]] = {}
    sections_by_psid: dict[uuid.UUID, list[ProblemSetSection]] = {}
    shield_states: dict[uuid.UUID, dict[str, Any]] = {}

    if readable_set_ids:
        # 批量轻列投影：一次性统计全部可读题集的题数、隐藏数、映射数与分节归章票数（零题干/解析加载）
        prob_rows = (
            await db.execute(
                left_join_course_binding(
                    select(
                        PracticeProblem.problem_set_id,
                        PracticeProblem.course_id,
                        PracticeProblem.section_id,
                        PracticeProblem.content_node_id,
                        CourseProblemBinding.is_hidden,
                        CourseProblemBinding.content_node_id.label("binding_node_id"),
                    ),
                    course.id,
                ).where(
                    PracticeProblem.problem_set_id.in_(readable_set_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).all()

        for psid, prob_cid, sec_id, prob_nid, b_hidden, b_nid in prob_rows:
            if psid is None:
                continue
            active_counts[psid] = active_counts.get(psid, 0) + 1
            if b_hidden:
                hidden_counts[psid] = hidden_counts.get(psid, 0) + 1
            eff_node = b_nid if b_nid is not None else (prob_nid if prob_cid == course.id else None)
            if eff_node is not None:
                mapped_counts[psid] = mapped_counts.get(psid, 0) + 1
            if sec_id is not None:
                ps_sec_cnts = sec_problem_counts.setdefault(psid, {})
                ps_sec_cnts[sec_id] = ps_sec_cnts.get(sec_id, 0) + 1
                if eff_node is not None:
                    ps_votes = sec_chapter_votes.setdefault(psid, {}).setdefault(sec_id, {})
                    ps_votes[eff_node] = ps_votes.get(eff_node, 0) + 1

        # 一次性批量加载全部可读题集的分组
        all_sec_rows = (
            await db.execute(
                select(ProblemSetSection)
                .where(ProblemSetSection.problem_set_id.in_(readable_set_ids))
                .order_by(ProblemSetSection.order_index.asc(), ProblemSetSection.created_at.asc())
            )
        ).scalars().all()
        paper_set_ids: set[uuid.UUID] = set()
        for sec in all_sec_rows:
            sections_by_psid.setdefault(sec.problem_set_id, []).append(sec)
            if sec.section_type == "paper":
                paper_set_ids.add(sec.problem_set_id)

        if paper_set_ids:
            shield_states = await compute_paper_shield_states(
                db,
                user_id=user.id,
                is_guest=is_guest_user(user),
                problem_set_ids=list(paper_set_ids),
            )

    items: list[dict[str, Any]] = []
    for link, ps, owner_name in rows:
        is_unavailable = not readable_by_psid.get(ps.id, False)
        sections_out: list[dict[str, Any]] = []
        if not is_unavailable:
            sec_rows = sections_by_psid.get(ps.id, [])
            rollup_counts = compute_section_rollup_counts(
                sec_rows, sec_problem_counts.get(ps.id, {})
            )
            ps_votes_map = sec_chapter_votes.get(ps.id, {})
            for sec in sec_rows:
                votes = ps_votes_map.get(sec.id, {})
                primary_node_id = (
                    max(votes.items(), key=lambda kv: kv[1])[0] if votes else None
                )
                sections_out.append(
                    {
                        "id": str(sec.id),
                        "parent_id": str(sec.parent_id) if sec.parent_id else None,
                        "section_type": sec.section_type,
                        "title": sec.title,
                        "description": sec.description,
                        "order_index": int(sec.order_index or 0),
                        "problem_count": rollup_counts.get(sec.id, 0),
                        "paper_config": sec.paper_config,
                        "paper_shield": shield_states.get(sec.id),
                        "mapped_content_node_id": str(primary_node_id) if primary_node_id else None,
                    }
                )

        items.append(
            {
                "mount_id": str(link.id),
                "problem_set_id": str(ps.id),
                "title": ps.title,
                "description": ps.description,
                "organization_mode": ps.organization_mode,
                "visibility": ps.visibility,
                "is_default": bool(link.is_default),
                "sort_order": int(link.sort_order or 0),
                "is_owner": ps.owner_id == user.id,
                "can_edit": can_edit_problem_set(ps, user),
                "owner_name": owner_name,
                "is_unavailable": is_unavailable,
                "active_problem_count": 0 if is_unavailable else active_counts.get(ps.id, 0),
                "hidden_problem_count": 0 if is_unavailable else hidden_counts.get(ps.id, 0),
                "mapped_problem_count": 0 if is_unavailable else mapped_counts.get(ps.id, 0),
                "section_count": len(sections_out),
                "chapter_section_count": sum(1 for s in sections_out if s["section_type"] == "chapter"),
                "paper_section_count": sum(1 for s in sections_out if s["section_type"] == "paper"),
                "sections": sections_out,
                "mounted_at": link.created_at.isoformat() if link.created_at else None,
            }
        )
    return items


async def mount_problem_set_to_course(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    user: User,
) -> dict[str, Any]:
    """将可读且未归档的题目集挂载到自有课程（幂等）。"""
    course = await get_course_or_404(db, course_id, user_id=user.id)
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)

    existing = (
        await db.execute(
            select(CourseProblemSet).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == ps.id,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        max_order = (
            await db.execute(
                select(func.max(CourseProblemSet.sort_order)).where(
                    CourseProblemSet.course_id == course.id
                )
            )
        ).scalar_one()
        existing = CourseProblemSet(
            course_id=course.id,
            problem_set_id=ps.id,
            sort_order=int(max_order or 0) + 1,
            is_default=False,
        )
        db.add(existing)
        await db.flush()

    owner_name = (
        await db.execute(select(User.name).where(User.id == ps.owner_id))
    ).scalar_one_or_none()
    return await _serialize_mounted_set_item(
        db,
        course=course,
        link=existing,
        ps=ps,
        owner_name=owner_name,
        user=user,
    )


async def unmount_problem_set_from_course(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    user: User,
) -> None:
    """从自有课程卸载非默认题目集（保留学习历史与绑定以便重挂恢复）。"""
    course = await get_course_or_404(db, course_id, user_id=user.id)
    link = (
        await db.execute(
            select(CourseProblemSet).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == problem_set_id,
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("CourseProblemSet", problem_set_id)
    if link.is_default:
        raise ValidationError("Cannot unmount a course's default problem set.")
    await db.delete(link)
    await db.flush()


async def reorder_course_problem_sets(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_ids: list[uuid.UUID],
    user: User,
) -> list[dict[str, Any]]:
    """调整课程已挂载题目集排序。"""
    course = await get_course_or_404(db, course_id, user_id=user.id)
    links = list(
        (
            await db.execute(
                select(CourseProblemSet).where(CourseProblemSet.course_id == course.id)
            )
        )
        .scalars()
        .all()
    )
    by_set_id = {link.problem_set_id: link for link in links}
    seen: set[uuid.UUID] = set()
    order_idx = 0
    for ps_id in problem_set_ids:
        link = by_set_id.get(ps_id)
        if link is None or ps_id in seen:
            continue
        seen.add(ps_id)
        link.sort_order = order_idx
        order_idx += 1
    for link in sorted(links, key=lambda l: (int(l.sort_order or 0), l.created_at)):
        if link.problem_set_id not in seen:
            link.sort_order = order_idx
            order_idx += 1
    await db.flush()
    return await list_course_mounted_problem_sets(db, course_id=course.id, user=user)


def _remap_paper_config(
    raw_config: dict[str, Any] | None,
    problem_id_map: dict[uuid.UUID, uuid.UUID],
) -> dict[str, Any] | None:
    """深拷贝并重映射真题套卷 paper_config 中的题 ID 引用，同时置空 legacy_asset_id。"""
    if not isinstance(raw_config, dict):
        return None
    cloned = copy.deepcopy(raw_config)
    cloned["legacy_asset_id"] = None
    sections = cloned.get("sections")
    if isinstance(sections, list):
        for sec in sections:
            if not isinstance(sec, dict):
                continue
            raw_pids = sec.get("problem_ids")
            if isinstance(raw_pids, list):
                remapped: list[str] = []
                for raw_pid in raw_pids:
                    try:
                        old_uid = uuid.UUID(str(raw_pid))
                    except (ValueError, TypeError):
                        continue
                    new_uid = problem_id_map.get(old_uid)
                    if new_uid is not None:
                        remapped.append(str(new_uid))
                sec["problem_ids"] = remapped
    return cloned


def compute_fork_content_hash(
    question: str | None,
    options: Any,
    correct_answer: str | None,
    explanation: str | None,
) -> str:
    """R9 Fork 血缘内容哈希（规范化题干+选项+答案+解析 SHA-256 前 32 位，供二期 Pull Upstream 安全勘误比对）。"""
    import hashlib
    import json

    norm_opts = (
        {str(k).strip().upper(): str(v or "").strip() for k, v in sorted(options.items())}
        if isinstance(options, dict)
        else None
    )
    payload = {
        "q": (question or "").strip(),
        "o": norm_opts,
        "a": (correct_answer or "").strip(),
        "e": (explanation or "").strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def fork_problem_set(
    db: AsyncSession,
    *,
    source_problem_set_id: uuid.UUID,
    user: User,
    title: str | None = None,
    mount_course_id: uuid.UUID | None = None,
    replace_mount: bool = False,
    focus_problem_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """一键深拷贝题目集为当前用户的私有独立副本（支持 workbook 树、past_papers 题 ID 重映射与替换课程挂载）。"""
    from services.auth.guest import is_guest_user

    if is_guest_user(user):
        raise PermissionDeniedError("Guest accounts cannot fork problem sets.")

    src = await get_problem_set_for_read_or_404(db, source_problem_set_id, user)
    target_course: Course | None = None
    if mount_course_id is not None:
        target_course = await get_course_or_404(db, mount_course_id, user_id=user.id)

    cleaned_title = (title or "").strip() or f"{src.title} (副本)"
    new_ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title=cleaned_title[:200],
        description=src.description,
        organization_mode=src.organization_mode,
        visibility="private",
        is_featured=False,
        is_course_default=False,
        is_archived=False,
        tags=list(src.tags) if isinstance(src.tags, list) else None,
        metadata_={
            "forked_from_id": str(src.id),
            "forked_from_title": src.title,
        },
    )
    db.add(new_ps)
    await db.flush()

    # 1. 按拓扑序深拷贝 ProblemSetSection
    src_sections = list(
        (
            await db.execute(
                select(ProblemSetSection).where(ProblemSetSection.problem_set_id == src.id)
            )
        )
        .scalars()
        .all()
    )
    ordered_sections = _topo_sort_sections(src_sections)
    section_id_map: dict[uuid.UUID, uuid.UUID] = {}
    new_sections_by_old_id: dict[uuid.UUID, ProblemSetSection] = {}
    for sec in ordered_sections:
        new_sec_id = uuid.uuid4()
        section_id_map[sec.id] = new_sec_id
        new_sec = ProblemSetSection(
            id=new_sec_id,
            problem_set_id=new_ps.id,
            parent_id=section_id_map.get(sec.parent_id) if sec.parent_id else None,
            section_type=sec.section_type,
            title=sec.title,
            description=sec.description,
            order_index=int(sec.order_index or 0),
            paper_config=None,  # 题目克隆完成后统一重映射
        )
        db.add(new_sec)
        new_sections_by_old_id[sec.id] = new_sec
    await db.flush()

    # 2. 深拷贝活跃非诊断题目，净化原课专属元数据
    src_problems = list(
        (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.problem_set_id == src.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    problem_id_map: dict[uuid.UUID, uuid.UUID] = {}
    new_problems_by_old_id: dict[uuid.UUID, PracticeProblem] = {}
    for p in src_problems:
        new_pid = uuid.uuid4()
        problem_id_map[p.id] = new_pid
        sanitized_meta = copy.deepcopy(p.problem_metadata) if isinstance(p.problem_metadata, dict) else {}
        sanitized_meta.pop("problem_code", None)
        sanitized_meta.pop("note_coverage", None)
        sanitized_meta.pop("chapter_assignment_source", None)
        # R9：记录每题上游血缘与克隆时刻内容哈希，供后续轻量勘误拉取与防复活壓碑
        sanitized_meta["cloned_from_problem_id"] = str(p.id)
        sanitized_meta["cloned_from_set_id"] = str(src.id)
        sanitized_meta["cloned_content_hash"] = compute_fork_content_hash(
            p.question, p.options, p.correct_answer, p.explanation
        )
        new_prob = PracticeProblem(
            id=new_pid,
            course_id=None,
            problem_set_id=new_ps.id,
            section_id=section_id_map.get(p.section_id) if p.section_id else None,
            content_node_id=None,
            question_type=p.question_type,
            question=p.question,
            options=copy.deepcopy(p.options) if p.options is not None else None,
            correct_answer=p.correct_answer,
            explanation=p.explanation,
            order_index=int(p.order_index or 0),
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
        db.add(new_prob)
        new_problems_by_old_id[p.id] = new_prob
    await db.flush()

    # 3. 二次修补 parent_problem_id 自引用外键
    for p in src_problems:
        if p.parent_problem_id and p.parent_problem_id in problem_id_map:
            new_problems_by_old_id[p.id].parent_problem_id = problem_id_map[p.parent_problem_id]

    # 4. 重映射 past_papers 的 paper_config 题 ID 引用并置空 legacy_asset_id，同时写入 R9 upstream_sync 血缘
    for sec in ordered_sections:
        if sec.paper_config is not None:
            new_sections_by_old_id[sec.id].paper_config = _remap_paper_config(
                sec.paper_config, problem_id_map
            )
    now_iso = datetime.now(timezone.utc).isoformat()
    new_ps.metadata_ = {
        "forked_from_id": str(src.id),
        "forked_from_title": src.title,
        "upstream_sync": {
            "forked_from_id": str(src.id),
            "forked_from_title": src.title,
            "section_map": {str(old_sid): str(new_sid) for old_sid, new_sid in section_id_map.items()},
            "deleted_section_ids": [],
            "ignored_problem_ids": [],
            "last_synced_at": now_iso,
        },
    }
    await db.flush()

    # 5. 若指定课程挂载（且可选 replace_mount），迁移 CourseProblemBinding 并卸载旧挂载
    mounted_item: dict[str, Any] | None = None
    migrated_bindings = 0
    replaced_old_mount = False
    if target_course is not None:
        old_link = (
            await db.execute(
                select(CourseProblemSet).where(
                    CourseProblemSet.course_id == target_course.id,
                    CourseProblemSet.problem_set_id == src.id,
                )
            )
        ).scalar_one_or_none()

        target_sort = int(old_link.sort_order) if old_link is not None else None
        if target_sort is None:
            max_order = (
                await db.execute(
                    select(func.max(CourseProblemSet.sort_order)).where(
                        CourseProblemSet.course_id == target_course.id
                    )
                )
            ).scalar_one()
            target_sort = int(max_order or 0) + 1

        new_link = CourseProblemSet(
            course_id=target_course.id,
            problem_set_id=new_ps.id,
            sort_order=target_sort,
            is_default=False,
        )
        db.add(new_link)
        await db.flush()

        # 迁移原题集在本课的章节映射与隐藏状态到新副本题目
        if src_problems:
            old_bindings = await load_course_problem_bindings(
                db, target_course.id, [p.id for p in src_problems]
            )
            for p in src_problems:
                old_b = old_bindings.get(p.id)
                eff_node = effective_problem_content_node_id(target_course.id, p, old_b)
                was_hidden = bool(old_b.is_hidden) if old_b is not None else False
                if eff_node is not None or was_hidden:
                    await upsert_course_problem_binding(
                        db,
                        course_id=target_course.id,
                        problem_id=problem_id_map[p.id],
                        set_chapter=(eff_node is not None),
                        content_node_id=eff_node,
                        set_hidden=was_hidden,
                        is_hidden=was_hidden,
                    )
                    migrated_bindings += 1

        if replace_mount and old_link is not None and not old_link.is_default:
            await db.delete(old_link)
            await db.flush()
            replaced_old_mount = True

        mounted_item = await _serialize_mounted_set_item(
            db,
            course=target_course,
            link=new_link,
            ps=new_ps,
            owner_name=user.name,
            user=user,
        )

    focused_new_id = (
        str(problem_id_map[focus_problem_id])
        if (focus_problem_id is not None and focus_problem_id in problem_id_map)
        else None
    )
    return {
        "problem_set_id": str(new_ps.id),
        "title": new_ps.title,
        "organization_mode": new_ps.organization_mode,
        "visibility": new_ps.visibility,
        "source_problem_set_id": str(src.id),
        "copied_sections": len(ordered_sections),
        "copied_problems": len(src_problems),
        "migrated_bindings": migrated_bindings,
        "replaced_old_mount": replaced_old_mount,
        "focused_new_problem_id": focused_new_id,
        "mount": mounted_item,
    }


async def init_course_chapters_from_problem_set(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    user: User,
) -> dict[str, Any]:
    """按练习册目录（仅 section_type=='chapter'）一键初始化课程章节并批量绑定题目。"""
    course = await get_course_or_404(db, course_id, user_id=user.id)
    link = (
        await db.execute(
            select(CourseProblemSet).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == problem_set_id,
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("CourseProblemSet", problem_set_id)

    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    chapter_sections = list(
        (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.problem_set_id == ps.id,
                    ProblemSetSection.section_type == "chapter",
                )
            )
        )
        .scalars()
        .all()
    )
    if not chapter_sections:
        raise ValidationError(
            "This problem set has no chapter sections to initialize (past papers are not chapters)."
        )

    ordered = _topo_sort_sections(chapter_sections)

    # 加载本课现有未退役章节节点用于幂等复用
    existing_nodes = list(
        (
            await db.execute(
                select(CourseContentTree).where(
                    CourseContentTree.course_id == course.id,
                    CourseContentTree.retired_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    by_source_section: dict[str, CourseContentTree] = {}
    by_parent_title: dict[tuple[uuid.UUID | None, str], CourseContentTree] = {}
    max_order_by_parent: dict[uuid.UUID | None, int] = {}
    for node in existing_nodes:
        meta = node.metadata_ if isinstance(node.metadata_, dict) else {}
        src_sec_id = meta.get("source_section_id")
        if src_sec_id:
            by_source_section[str(src_sec_id)] = node
        by_parent_title[(node.parent_id, node.title.strip().lower())] = node
        cur_max = max_order_by_parent.get(node.parent_id, -1)
        max_order_by_parent[node.parent_id] = max(cur_max, int(node.order_index or 0))

    sec_to_node: dict[uuid.UUID, CourseContentTree] = {}
    created_nodes = 0
    reused_nodes = 0

    for sec in ordered:
        parent_node = sec_to_node.get(sec.parent_id) if sec.parent_id else None
        parent_node_id = parent_node.id if parent_node is not None else None
        sec_key = str(sec.id)
        title_key = (parent_node_id, sec.title.strip().lower())

        matched = by_source_section.get(sec_key) or by_parent_title.get(title_key)
        if matched is not None:
            sec_to_node[sec.id] = matched
            reused_nodes += 1
            continue

        next_order = max_order_by_parent.get(parent_node_id, -1) + 1
        max_order_by_parent[parent_node_id] = next_order
        node_level = (parent_node.level + 1) if parent_node is not None else 0
        new_node = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course.id,
            parent_id=parent_node_id,
            title=sec.title[:300],
            content=sec.description,
            level=node_level,
            order_index=next_order,
            source_type="manual",
            identity_key=None,
            metadata_={
                "source_section_id": sec_key,
                "source_problem_set_id": str(ps.id),
            },
        )
        db.add(new_node)
        sec_to_node[sec.id] = new_node
        by_source_section[sec_key] = new_node
        by_parent_title[title_key] = new_node
        created_nodes += 1

    await db.flush()

    # 将该题集下所有归属这些 chapter section 的活跃题目批量绑定到对应课程章节
    can_edit = can_edit_problem_set(ps, user)
    section_ids = list(sec_to_node.keys())
    problems = list(
        (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.section_id.in_(section_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    mapped_problems = 0
    for p in problems:
        target_node = sec_to_node.get(p.section_id) if p.section_id else None
        if target_node is None:
            continue
        await set_course_problem_chapter(
            db,
            course_id=course.id,
            problem=p,
            content_node_id=target_node.id,
            user_can_edit_problem=can_edit,
            assignment_source="manual",
        )
        mapped_problems += 1

    return {
        "problem_set_id": str(ps.id),
        "created_nodes": created_nodes,
        "reused_nodes": reused_nodes,
        "mapped_problems": mapped_problems,
    }


async def map_problem_set_sections_to_course_chapters(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    mappings: list[tuple[uuid.UUID, uuid.UUID | None]],
    overwrite_existing: bool,
    user: User,
) -> dict[str, Any]:
    """按练习册/题集分组批量映射到本课章节节点。"""
    course = await get_course_or_404(db, course_id, user_id=user.id)
    link = (
        await db.execute(
            select(CourseProblemSet).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == problem_set_id,
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("CourseProblemSet", problem_set_id)

    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    can_edit = can_edit_problem_set(ps, user)

    sec_ids = list({sec_id for sec_id, _ in mappings})
    valid_sec_ids = set(
        (
            await db.execute(
                select(ProblemSetSection.id).where(
                    ProblemSetSection.problem_set_id == ps.id,
                    ProblemSetSection.id.in_(sec_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(valid_sec_ids) != len(sec_ids):
        raise ValidationError("One or more section_ids do not belong to this problem set.")

    node_ids = list({nid for _, nid in mappings if nid is not None})
    if node_ids:
        valid_node_ids = set(
            (
                await db.execute(
                    select(CourseContentTree.id).where(
                        CourseContentTree.course_id == course.id,
                        CourseContentTree.retired_at.is_(None),
                        CourseContentTree.id.in_(node_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        if len(valid_node_ids) != len(node_ids):
            raise ValidationError("One or more content_node_ids do not belong to this course.")

    mapping_by_sec = {sec_id: node_id for sec_id, node_id in mappings}
    problems = list(
        (
            await db.execute(
                select(PracticeProblem).where(
                    PracticeProblem.problem_set_id == ps.id,
                    PracticeProblem.section_id.in_(sec_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    existing_bindings = (
        await load_course_problem_bindings(db, course.id, [p.id for p in problems])
        if not overwrite_existing
        else {}
    )

    updated_count = 0
    for p in problems:
        if p.section_id is None or p.section_id not in mapping_by_sec:
            continue
        if not overwrite_existing:
            eff = effective_problem_content_node_id(course.id, p, existing_bindings.get(p.id))
            if eff is not None:
                continue
        target_node_id = mapping_by_sec[p.section_id]
        await set_course_problem_chapter(
            db,
            course_id=course.id,
            problem=p,
            content_node_id=target_node_id,
            user_can_edit_problem=can_edit,
            assignment_source="manual" if target_node_id is not None else "auto",
        )
        updated_count += 1

    return {
        "problem_set_id": str(ps.id),
        "section_count": len(mapping_by_sec),
        "updated_count": updated_count,
    }
