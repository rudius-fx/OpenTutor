"""R8 跨题目集复制（Copy）与安全原子移动（Move）领域服务（v0.47.0）。

硬规则：
1. Copy：全场景可用（任何可读源题均可复制至本人可编辑目标集或新建私有集），清洗课程私有字段，按规范化
   ``(题干, 选项)`` 组合指纹防重；
2. Move：仅限本人拥有的 ``private`` 源题集（公开集仅允许 Copy，防掏空订阅者题集）；
   - 拦截宽限期内的有效进行中 ``QuizRound``（409，排除僵尸过期轮次）；
   - 若题目被源题集套卷引用且未传 ``confirm_detach_papers=True``，返回结构化 409 ``details`` 供前端二次确认；
   - 若指定 ``source_course_id`` 且 ``mount_target_to_course=True``，先挂载目标集，并在置空
     ``course_id/content_node_id`` 前把有效课程章节保留到 ``CourseProblemBinding``；
   - 级联更新**所有用户**的 ``WrongAnswer.problem_set_id`` 与 ``ProblemSRS.problem_set_id``（不限当前用户）；
   - 级联迁移诊断子题 ``is_diagnostic=True``；
   - 写入 Fork 源集壓碑并清理被移动题自身的 ``cloned_from_*`` 血缘字段。
"""

from __future__ import annotations

import copy
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem
from models.problem_set import CourseProblemSet, ProblemSet, ProblemSetSection
from models.problem_srs import ProblemSRS
from models.quiz_round import QuizRound, QuizRoundItem
from models.user import User
from services.auth.guest import is_guest_user
from services.course_access import get_course_or_404
from services.practice.exam_service import EXAM_GRACE_SECONDS
from services.practice.exam_shield import extract_config_problem_ids
from services.practice.problem_repo import (
    effective_problem_content_node_id,
    load_course_problem_bindings,
    upsert_course_problem_binding,
)
from services.problem_sets.access import (
    can_read_problem_set,
    get_problem_set_for_edit_or_404,
)
from services.problem_sets.service import (
    prune_problem_ids_from_set_papers,
    record_upstream_tombstones,
    upstream_problem_ids_of,
)


def _normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def _problem_fingerprint(question: str | None, options: Any) -> tuple[str, tuple[tuple[str, str], ...]]:
    opts: tuple[tuple[str, str], ...] = ()
    if isinstance(options, dict):
        opts = tuple(sorted((str(k).strip().upper(), _normalize_text(str(v))) for k, v in options.items()))
    return (_normalize_text(question), opts)


async def _resolve_or_create_target_set(
    db: AsyncSession,
    *,
    user: User,
    target_problem_set_id: uuid.UUID | None,
    new_set_title: str | None,
) -> ProblemSet:
    has_existing = target_problem_set_id is not None
    has_new = bool((new_set_title or "").strip())
    if has_existing == has_new:
        raise ValidationError("Must specify exactly one of target_problem_set_id or new_set_title.")
    if has_existing and target_problem_set_id is not None:
        return await get_problem_set_for_edit_or_404(db, target_problem_set_id, user)
    cleaned_title = (new_set_title or "").strip()[:200]
    if not cleaned_title:
        raise ValidationError("New problem set title cannot be empty.")
    new_ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title=cleaned_title,
        organization_mode="flat",
        visibility="private",
        is_featured=False,
        is_course_default=False,
        is_archived=False,
        tags=[],
    )
    db.add(new_ps)
    await db.flush()
    return new_ps


async def transfer_problems(
    db: AsyncSession,
    *,
    user: User,
    mode: Literal["copy", "move"],
    problem_ids: list[uuid.UUID],
    target_problem_set_id: uuid.UUID | None = None,
    new_set_title: str | None = None,
    target_section_id: uuid.UUID | None = None,
    source_course_id: uuid.UUID | None = None,
    mount_target_to_course: bool = False,
    confirm_detach_papers: bool = False,
) -> dict[str, Any]:
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot copy or move problems across problem sets.")

    dedup_ids = list(dict.fromkeys(problem_ids))
    if not dedup_ids:
        raise ValidationError("problem_ids cannot be empty.")

    target_ps = await _resolve_or_create_target_set(
        db,
        user=user,
        target_problem_set_id=target_problem_set_id,
        new_set_title=new_set_title,
    )

    if target_section_id is not None:
        sec = (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.id == target_section_id,
                    ProblemSetSection.problem_set_id == target_ps.id,
                )
            )
        ).scalar_one_or_none()
        if sec is None:
            raise NotFoundError("ProblemSetSection", target_section_id)
        if sec.section_type != "chapter":
            raise ValidationError("target_section_id must refer to a chapter section.")

    src_problems = list(
        (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.id.in_(dedup_ids),
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).scalars().all()
    )
    if not src_problems:
        raise NotFoundError("Problem")

    src_ps_ids = {p.problem_set_id for p in src_problems if p.problem_set_id is not None}
    src_sets: dict[uuid.UUID, ProblemSet] = {}
    if src_ps_ids:
        rows = (
            await db.execute(select(ProblemSet).where(ProblemSet.id.in_(list(src_ps_ids))))
        ).scalars().all()
        src_sets = {s.id: s for s in rows}

    # 校验每道源题对当前用户可读
    for p in src_problems:
        ps = src_sets.get(p.problem_set_id) if p.problem_set_id else None
        if ps is not None:
            if not can_read_problem_set(ps, user):
                raise PermissionDeniedError("You do not have access to one or more source problems.")
        elif p.course_id is not None:
            await get_course_or_404(db, p.course_id, user_id=user.id)
        else:
            raise PermissionDeniedError("Source problem has no accessible owner scope.")

    now_utc = datetime.now(timezone.utc)

    # ── 分支 A：Copy ──
    if mode == "copy":
        existing_rows = (
            await db.execute(
                select(PracticeProblem.question, PracticeProblem.options).where(
                    PracticeProblem.problem_set_id == target_ps.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
            )
        ).all()
        existing_fps = {_problem_fingerprint(q, o) for q, o in existing_rows}

        max_order = (
            await db.execute(
                select(func.max(PracticeProblem.order_index)).where(
                    PracticeProblem.problem_set_id == target_ps.id
                )
            )
        ).scalar_one_or_none()
        next_order = (int(max_order) + 1) if max_order is not None else 0

        created_ids: list[str] = []
        skipped_dup = 0
        for p in src_problems:
            fp = _problem_fingerprint(p.question, p.options)
            if fp in existing_fps:
                skipped_dup += 1
                continue
            existing_fps.add(fp)
            meta = copy.deepcopy(p.problem_metadata) if isinstance(p.problem_metadata, dict) else {}
            for k in (
                "problem_code",
                "note_coverage",
                "chapter_assignment_source",
                "cloned_from_problem_id",
                "cloned_from_set_id",
                "cloned_content_hash",
            ):
                meta.pop(k, None)
            new_pid = uuid.uuid4()
            db.add(
                PracticeProblem(
                    id=new_pid,
                    course_id=None,
                    problem_set_id=target_ps.id,
                    section_id=target_section_id,
                    content_node_id=None,
                    question_type=p.question_type,
                    question=p.question,
                    options=copy.deepcopy(p.options) if p.options is not None else None,
                    correct_answer=p.correct_answer,
                    explanation=p.explanation,
                    order_index=next_order,
                    knowledge_points=list(p.knowledge_points) if isinstance(p.knowledge_points, list) else None,
                    source=p.source,
                    source_batch_id=None,
                    source_version=1,
                    is_archived=False,
                    difficulty_layer=p.difficulty_layer,
                    problem_metadata=meta or None,
                    parent_problem_id=None,
                    is_diagnostic=False,
                    source_owner="user",
                    locked=False,
                )
            )
            next_order += 1
            created_ids.append(str(new_pid))

        mounted_flag = False
        if source_course_id is not None and mount_target_to_course:
            mounted_flag = await _ensure_mounted_to_course(
                db, course_id=source_course_id, problem_set=target_ps, user=user
            )

        target_ps.updated_at = now_utc
        await db.flush()
        return {
            "mode": "copy",
            "target_problem_set_id": target_ps.id,
            "target_problem_set_title": target_ps.title,
            "transferred_count": len(created_ids),
            "skipped_duplicate_count": skipped_dup,
            "new_problem_ids": created_ids,
            "detached_paper_count": 0,
            "mounted_to_course": mounted_flag,
        }

    # ── 分支 B：Safe Atomic Move ──
    for p in src_problems:
        if p.problem_set_id == target_ps.id:
            raise ValidationError("Target problem set must be different from the source problem set.")
        src_ps = src_sets.get(p.problem_set_id) if p.problem_set_id else None
        if src_ps is None:
            raise ValidationError("Only problems inside a private problem set can be moved.")
        if src_ps.owner_id != user.id:
            raise PermissionDeniedError("You can only move problems from your own private problem sets.")
        if src_ps.visibility != "private":
            raise ValidationError(
                "Public problem sets only support Copy; Move is restricted to private sets."
            )

    moved_pids = [p.id for p in src_problems]
    moved_pid_set = set(moved_pids)

    # 1. 拦截宽限期内的有效进行中 QuizRound（排除已过期僵尸轮次）
    active_rounds = (
        await db.execute(
            select(QuizRound)
            .join(QuizRoundItem, QuizRoundItem.round_id == QuizRound.id)
            .where(
                QuizRound.status == "in_progress",
                QuizRoundItem.problem_id.in_(moved_pids),
            )
            .distinct()
        )
    ).scalars().all()
    for r in active_rounds:
        if r.expires_at is None or (
            as_utc(r.expires_at) + timedelta(seconds=EXAM_GRACE_SECONDS) > now_utc
        ):
            raise ConflictError(
                "Cannot move problems that are currently in an active quiz or exam round."
            )

    # 2. 检查是否被源题集套卷引用（需二次确认）
    affected_papers: list[dict[str, Any]] = []
    if src_ps_ids:
        paper_secs = (
            await db.execute(
                select(ProblemSetSection).where(
                    ProblemSetSection.problem_set_id.in_(list(src_ps_ids)),
                    ProblemSetSection.section_type == "paper",
                )
            )
        ).scalars().all()
        for sec in paper_secs:
            refs = extract_config_problem_ids(sec.paper_config)
            hit = refs & moved_pid_set
            direct_hit = {p.id for p in src_problems if p.section_id == sec.id}
            total_hit = hit | direct_hit
            if total_hit:
                affected_papers.append(
                    {
                        "section_id": str(sec.id),
                        "problem_set_id": str(sec.problem_set_id),
                        "title": sec.title,
                        "affected_count": len(total_hit),
                    }
                )

    if affected_papers and not confirm_detach_papers:
        raise ConflictError(
            "Selected problems are referenced by existing papers; confirm to detach them before moving.",
            details={
                "requires_paper_detach_confirmation": True,
                "affected_papers": affected_papers,
            },
        )

    detached_paper_count = 0
    if affected_papers:
        by_src_set: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for p in src_problems:
            if p.problem_set_id is not None:
                by_src_set[p.problem_set_id].append(p.id)
        for sid, pids in by_src_set.items():
            detached_paper_count += await prune_problem_ids_from_set_papers(
                db, problem_set_id=sid, removed_problem_ids=pids
            )

    # 3. 课程挂载与章节绑定保护（必须在置空 prob.course_id / content_node_id 之前！）
    mounted_flag = False
    if source_course_id is not None and mount_target_to_course:
        mounted_flag = await _ensure_mounted_to_course(
            db, course_id=source_course_id, problem_set=target_ps, user=user
        )

    mounted_course_ids = set(
        (
            await db.execute(
                select(CourseProblemSet.course_id).where(
                    CourseProblemSet.problem_set_id == target_ps.id
                )
            )
        ).scalars().all()
    )
    courses_to_preserve: set[uuid.UUID] = set()
    if source_course_id is not None and source_course_id in mounted_course_ids:
        courses_to_preserve.add(source_course_id)
    for p in src_problems:
        if p.course_id is not None and p.course_id in mounted_course_ids and p.content_node_id is not None:
            courses_to_preserve.add(p.course_id)

    for cid in courses_to_preserve:
        bindings = await load_course_problem_bindings(db, cid, moved_pids)
        for p in src_problems:
            eff_node = effective_problem_content_node_id(cid, p, bindings.get(p.id))
            if eff_node is not None:
                await upsert_course_problem_binding(
                    db,
                    course_id=cid,
                    problem_id=p.id,
                    set_chapter=True,
                    content_node_id=eff_node,
                )

    # 4. 写入 Fork 源集壓碑并清理被移动题自身血缘字段
    probs_by_src_set: dict[uuid.UUID, list[PracticeProblem]] = defaultdict(list)
    for p in src_problems:
        if p.problem_set_id is not None:
            probs_by_src_set[p.problem_set_id].append(p)
    for sid, probs in probs_by_src_set.items():
        src_ps = src_sets.get(sid)
        if src_ps is not None:
            record_upstream_tombstones(src_ps, ignored_upstream_problem_ids=upstream_problem_ids_of(probs))
            src_ps.updated_at = now_utc

    max_order = (
        await db.execute(
            select(func.max(PracticeProblem.order_index)).where(
                PracticeProblem.problem_set_id == target_ps.id
            )
        )
    ).scalar_one_or_none()
    next_order = (int(max_order) + 1) if max_order is not None else 0

    for p in src_problems:
        p.problem_set_id = target_ps.id
        p.section_id = target_section_id
        p.course_id = None
        p.content_node_id = None
        p.order_index = next_order
        next_order += 1
        if isinstance(p.problem_metadata, dict):
            cleaned_meta = dict(p.problem_metadata)
            changed_meta = False
            for k in ("cloned_from_problem_id", "cloned_from_set_id", "cloned_content_hash"):
                if k in cleaned_meta:
                    cleaned_meta.pop(k, None)
                    changed_meta = True
            if changed_meta:
                p.problem_metadata = cleaned_meta or None

    # 5. 全用户级联更新 WrongAnswer & ProblemSRS（不加 user_id 过滤）+ 迁移诊断子题
    await db.execute(
        update(WrongAnswer)
        .where(WrongAnswer.problem_id.in_(moved_pids))
        .values(problem_set_id=target_ps.id)
    )
    await db.execute(
        update(ProblemSRS)
        .where(ProblemSRS.problem_id.in_(moved_pids))
        .values(problem_set_id=target_ps.id)
    )
    await db.execute(
        update(PracticeProblem)
        .where(
            PracticeProblem.parent_problem_id.in_(moved_pids),
            PracticeProblem.is_diagnostic.is_(True),
        )
        .values(problem_set_id=target_ps.id, course_id=None)
    )

    target_ps.updated_at = now_utc
    await db.flush()
    return {
        "mode": "move",
        "target_problem_set_id": target_ps.id,
        "target_problem_set_title": target_ps.title,
        "transferred_count": len(moved_pids),
        "skipped_duplicate_count": 0,
        "new_problem_ids": [str(pid) for pid in moved_pids],
        "detached_paper_count": detached_paper_count,
        "mounted_to_course": mounted_flag,
    }


async def _ensure_mounted_to_course(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set: ProblemSet,
    user: User,
) -> bool:
    course = await get_course_or_404(db, course_id, user_id=user.id)
    existing = (
        await db.execute(
            select(CourseProblemSet.id).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == problem_set.id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return True
    max_sort = (
        await db.execute(
            select(func.max(CourseProblemSet.sort_order)).where(
                CourseProblemSet.course_id == course.id
            )
        )
    ).scalar_one_or_none()
    db.add(
        CourseProblemSet(
            course_id=course.id,
            problem_set_id=problem_set.id,
            sort_order=(int(max_sort) + 1) if max_sort is not None else 1,
            is_default=False,
        )
    )
    await db.flush()
    return True
