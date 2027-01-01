"""独立题目集真题套卷模考服务（面向 ProblemSetSection(section_type='paper')）。

核心约束：
1. 防泄题（D23）：start / active 仅返回白名单题面，严禁包含 correct_answer / explanation；
2. 明确填充 paper_id = section_id、problem_set_id、section_id、course_id = None，
   兼容前端 ExamSession 访客交卷校验与 ExamReportView 展示；
3. 访客分支全程零写库、零 LLM 调用；
4. 登录用户复用 QuizRound(course_id=None, problem_set_id=set_id, section_id=section_id, kind='exam')
   + GeneratedAsset(asset_type='exam_round_meta', course_id=None)，受部分唯一索引
   uq_quiz_round_active_user_set_kind 并发保护。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from libs.datetime_utils import as_utc
from libs.exceptions import ConflictError, NotFoundError, ValidationError
from models.generated_asset import GeneratedAsset
from models.practice import PracticeProblem
from models.problem_set import ProblemSetSection
from models.quiz_round import QuizRound, QuizRoundItem
from models.user import User
from services.auth.guest import is_guest_user
from services.loom_mastery import extract_problem_concept_names
from services.practice.exam_papers import (
    ASSET_TYPE_EXAM_ROUND_META,
    is_exam_paper_eligible_problem,
)
from services.practice.exam_service import (
    EXAM_GRACE_SECONDS,
    build_breakdown as _build_breakdown,
    compute_elapsed_seconds as _compute_elapsed_seconds,
    derive_time_limit_minutes as _derive_time_limit_minutes,
    load_round_meta_map as _load_round_meta_map,
    serialize_active_exam as _serialize_active_exam,
)
from services.practice.grading import grade_problem_answer
from services.practice.question_types import get_question_type_spec, normalize_question_type
from services.practice.quiz_rounds import (
    DEFAULT_ROUND_TTL_DAYS,
    abandon_quiz_round,
    expire_stale_rounds,
)
from services.practice.source_policy import (
    SOURCE_PRIORITY_ORDER,
    problem_source_label,
    problem_source_priority,
)
from services.problem_sets.access import get_problem_set_for_read_or_404


async def _get_paper_section_or_404(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
) -> ProblemSetSection:
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == problem_set_id,
                ProblemSetSection.section_type == "paper",
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)
    return sec


async def _build_set_paper_snapshot(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section: ProblemSetSection,
) -> tuple[
    list[PracticeProblem],
    list[dict[str, Any]],
    dict[str, float],
    float,
    int | None,
]:
    """解析套卷的大题结构、有序存活可考题目与单题分值。"""
    cfg = section.paper_config if isinstance(section.paper_config, dict) else {}
    raw_sections = cfg.get("sections") if isinstance(cfg.get("sections"), list) else []
    default_duration = cfg.get("duration_minutes")
    duration_minutes = int(default_duration) if isinstance(default_duration, (int, float)) and default_duration >= 5 else None

    ordered_problems: list[PracticeProblem] = []
    snapshot_sections: list[dict[str, Any]] = []
    item_points: dict[str, float] = {}
    total_points = 0.0

    if raw_sections:
        all_pids: list[uuid.UUID] = []
        for s in raw_sections:
            if not isinstance(s, dict):
                continue
            for raw_pid in s.get("problem_ids") or []:
                try:
                    all_pids.append(uuid.UUID(str(raw_pid)))
                except ValueError:
                    continue
        if all_pids:
            prob_rows = (
                await db.execute(
                    select(PracticeProblem).where(
                        PracticeProblem.problem_set_id == problem_set_id,
                        PracticeProblem.id.in_(list(dict.fromkeys(all_pids))),
                    )
                )
            ).scalars().all()
            prob_map = {p.id: p for p in prob_rows if is_exam_paper_eligible_problem(p)}
        else:
            prob_map = {}

        seen: set[uuid.UUID] = set()
        for s_idx, sec in enumerate(raw_sections, start=1):
            if not isinstance(sec, dict):
                continue
            sid = str(sec.get("id") or f"sec-{s_idx}")
            stitle = str(sec.get("title") or f"Section {s_idx}")
            sqtype = normalize_question_type(str(sec.get("question_type") or "mc"))
            spts = round(float(sec.get("points_per_question", 1.0) or 1.0), 2)
            kept_pids: list[str] = []
            for raw_pid in sec.get("problem_ids") or []:
                try:
                    pid = uuid.UUID(str(raw_pid))
                except ValueError:
                    continue
                if pid in seen or pid not in prob_map:
                    continue
                seen.add(pid)
                ordered_problems.append(prob_map[pid])
                kept_pids.append(str(pid))
                item_points[str(pid)] = spts
                total_points += spts
            if kept_pids:
                snapshot_sections.append(
                    {
                        "id": sid,
                        "title": stitle,
                        "question_type": sqtype,
                        "points_per_question": spts,
                        "problem_ids": kept_pids,
                    }
                )

    # 回退：未配置 paper_config.sections 时，按直属 section_id 组卷
    if not ordered_problems:
        direct_rows = (
            await db.execute(
                select(PracticeProblem)
                .where(
                    PracticeProblem.problem_set_id == problem_set_id,
                    PracticeProblem.section_id == section.id,
                    PracticeProblem.is_archived.is_(False),
                    PracticeProblem.is_diagnostic.is_(False),
                )
                .order_by(PracticeProblem.order_index.asc(), PracticeProblem.created_at.asc())
            )
        ).scalars().all()
        eligible = [p for p in direct_rows if is_exam_paper_eligible_problem(p)]
        if eligible:
            grouped: dict[str, list[PracticeProblem]] = defaultdict(list)
            for p in eligible:
                grouped[normalize_question_type(p.question_type)].append(p)
            for s_idx, (qtype, probs) in enumerate(grouped.items(), start=1):
                spec = get_question_type_spec(qtype)
                pts = round(float(spec.default_points), 2)
                kept_pids = []
                for p in probs:
                    ordered_problems.append(p)
                    kept_pids.append(str(p.id))
                    item_points[str(p.id)] = pts
                    total_points += pts
                snapshot_sections.append(
                    {
                        "id": f"sec-{s_idx}",
                        "title": spec.default_section_title,
                        "question_type": qtype,
                        "points_per_question": pts,
                        "problem_ids": kept_pids,
                    }
                )

    if not ordered_problems:
        raise ValidationError("No eligible exam problems remain in this paper section.")

    return ordered_problems, snapshot_sections, item_points, round(total_points, 2), duration_minutes


async def start_set_paper_exam(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
    force_restart: bool = False,
    time_limit_minutes: int | None = None,
) -> dict[str, Any]:
    """启动独立题目集套卷模考（访客零写库，登录用户创建 QuizRound + exam_round_meta）。"""
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    section = await _get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)
    (
        ordered_problems,
        snapshot_sections,
        item_points,
        total_points,
        default_duration,
    ) = await _build_set_paper_snapshot(db, problem_set_id=ps.id, section=section)

    effective_duration = time_limit_minutes if time_limit_minutes is not None else default_duration
    now_utc = datetime.now(timezone.utc)
    expires_at = (
        now_utc + timedelta(minutes=int(effective_duration))
        if effective_duration is not None
        else now_utc + timedelta(days=DEFAULT_ROUND_TTL_DAYS)
    )

    # 访客分支：严禁写库，直接返回防泄题快照（含 paper_id = section.id）
    if is_guest_user(user):
        sec_by_pid: dict[str, tuple[str, str, float]] = {}
        active_sections: list[dict[str, Any]] = []
        for sec in snapshot_sections:
            sid = str(sec["id"])
            stitle = str(sec["title"])
            spts = round(float(sec["points_per_question"]), 2)
            pid_uuids = [uuid.UUID(pid) for pid in sec["problem_ids"]]
            for pid_str in sec["problem_ids"]:
                sec_by_pid[pid_str] = (sid, stitle, float(item_points.get(pid_str, spts)))
            active_sections.append(
                {
                    "id": sid,
                    "title": stitle,
                    "question_type": sec["question_type"],
                    "points_per_question": spts,
                    "problem_ids": pid_uuids,
                }
            )

        items = [
            {
                "problem_id": prob.id,
                "order_index": idx,
                "question_type": normalize_question_type(prob.question_type),
                "question": prob.question,
                "options": prob.options if isinstance(prob.options, dict) else None,
                "difficulty_layer": prob.difficulty_layer,
                "source_priority": problem_source_priority(prob.source, prob.problem_metadata),
                "source_label": problem_source_label(prob.problem_metadata),
                "knowledge_points": extract_problem_concept_names(prob.knowledge_points),
                "content_node_id": prob.content_node_id,
                "chapter_title": None,
                "section_id": sec_by_pid[str(prob.id)][0] if str(prob.id) in sec_by_pid else None,
                "section_title": sec_by_pid[str(prob.id)][1] if str(prob.id) in sec_by_pid else None,
                "max_points": sec_by_pid[str(prob.id)][2] if str(prob.id) in sec_by_pid else None,
            }
            for idx, prob in enumerate(ordered_problems)
        ]
        remaining_seconds = int(effective_duration) * 60 if effective_duration is not None else None
        return {
            "id": uuid.uuid4(),
            "course_id": None,
            "problem_set_id": ps.id,
            "section_id": section.id,
            "kind": "exam",
            "status": "in_progress",
            "paper_id": section.id,
            "paper_title": section.title,
            "total_points": total_points,
            "sections": active_sections,
            "created_at": now_utc,
            "expires_at": expires_at if effective_duration is not None else None,
            "time_limit_minutes": effective_duration,
            "remaining_seconds": remaining_seconds,
            "is_overtime": False,
            "total_count": len(items),
            "items": items,
        }

    # 登录用户分支：先按 problem_set_id 收敛过期轮次，避免唯一索引占锁
    await expire_stale_rounds(
        db,
        user_id=user.id,
        course_id=None,
        problem_set_id=ps.id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )
    existing = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user.id,
                QuizRound.course_id.is_(None),
                QuizRound.problem_set_id == ps.id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if not force_restart:
            raise ConflictError(
                "An active exam round already exists for this problem set; resume or abandon it first."
            )
        await abandon_quiz_round(db, user_id=user.id, round_id=existing.id)
        await db.flush()

    round_obj = QuizRound(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=None,
        problem_set_id=ps.id,
        section_id=section.id,
        content_node_id=None,
        kind="exam",
        status="in_progress",
        created_at=now_utc,
        expires_at=expires_at,
    )
    db.add(round_obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "An active exam round already exists for this problem set; resume or abandon it first."
        ) from exc

    for idx, prob in enumerate(ordered_problems):
        db.add(
            QuizRoundItem(
                id=uuid.uuid4(),
                round_id=round_obj.id,
                problem_id=prob.id,
                order_index=idx,
            )
        )

    meta_asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=None,
        asset_type=ASSET_TYPE_EXAM_ROUND_META,
        title=section.title,
        content={
            "paper_id": str(section.id),
            "paper_title": section.title,
            "total_points": total_points,
            "sections": snapshot_sections,
            "item_points": item_points,
            "score_overrides": {},
        },
        metadata_={"paper_section_id": str(section.id), "problem_set_id": str(ps.id)},
        batch_id=round_obj.id,
        version=1,
        is_archived=False,
    )
    db.add(meta_asset)
    await db.flush()
    return await _serialize_active_exam(db, round_obj, now_utc=now_utc)


async def start_course_mounted_paper_exam(
    db: AsyncSession,
    *,
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
    replace_active_exam: bool = False,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    """R10：在课程内原地开考已挂载题目集的固定套卷（课程作用域 QuizRound，复用课程模考全生命周期）。"""
    from libs.exceptions import PermissionDeniedError
    from models.problem_set import CourseProblemSet
    from services.course_access import get_course_or_404

    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot start course-scoped exams.")
    course = await get_course_or_404(db, course_id, user_id=user.id)
    link = (
        await db.execute(
            select(CourseProblemSet.id).where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.problem_set_id == problem_set_id,
            )
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("Mounted problem set", problem_set_id)
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    section = await _get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)
    (
        ordered_problems,
        snapshot_sections,
        item_points,
        total_points,
        default_duration,
    ) = await _build_set_paper_snapshot(db, problem_set_id=ps.id, section=section)

    effective_duration = duration_minutes if duration_minutes is not None else default_duration
    now_utc = datetime.now(timezone.utc)
    await expire_stale_rounds(
        db,
        user_id=user.id,
        course_id=course.id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )
    existing = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user.id,
                QuizRound.course_id == course.id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if not replace_active_exam:
            raise ConflictError(
                "An active exam round already exists for this course; resume or abandon it first."
            )
        existing.status = "abandoned"
        existing.completed_at = now_utc
        await db.flush()

    expires_at = (
        now_utc + timedelta(minutes=int(effective_duration))
        if effective_duration is not None
        else now_utc + timedelta(days=DEFAULT_ROUND_TTL_DAYS)
    )
    round_obj = QuizRound(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        problem_set_id=ps.id,
        section_id=section.id,
        content_node_id=None,
        kind="exam",
        status="in_progress",
        created_at=now_utc,
        expires_at=expires_at,
    )
    db.add(round_obj)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError(
            "An active exam round already exists for this course; resume or abandon it first."
        ) from exc

    for idx, prob in enumerate(ordered_problems):
        db.add(
            QuizRoundItem(
                id=uuid.uuid4(),
                round_id=round_obj.id,
                problem_id=prob.id,
                order_index=idx,
            )
        )
    db.add(
        GeneratedAsset(
            id=uuid.uuid4(),
            user_id=user.id,
            course_id=course.id,
            asset_type=ASSET_TYPE_EXAM_ROUND_META,
            title=section.title,
            content={
                "paper_id": str(section.id),
                "paper_title": section.title,
                "paper_source": "mounted_set",
                "problem_set_id": str(ps.id),
                "total_points": total_points,
                "sections": snapshot_sections,
                "item_points": item_points,
                "score_overrides": {},
            },
            metadata_={"paper_section_id": str(section.id), "problem_set_id": str(ps.id)},
            batch_id=round_obj.id,
            version=1,
            is_archived=False,
        )
    )
    await db.flush()
    return await _serialize_active_exam(db, round_obj, now_utc=now_utc)


async def get_active_set_exam(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
) -> dict[str, Any] | None:
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    if is_guest_user(user):
        return None
    await expire_stale_rounds(
        db,
        user_id=user.id,
        course_id=None,
        problem_set_id=ps.id,
        kind="exam",
        grace_seconds=EXAM_GRACE_SECONDS,
    )
    round_obj = (
        await db.execute(
            select(QuizRound)
            .where(
                QuizRound.user_id == user.id,
                QuizRound.course_id.is_(None),
                QuizRound.problem_set_id == ps.id,
                QuizRound.kind == "exam",
                QuizRound.status == "in_progress",
            )
            .order_by(QuizRound.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if round_obj is None:
        return None

    # 防御性清理已被软归档的未答项，若卷内已无剩余题则自动置为 abandoned
    archived_item_ids = (
        await db.execute(
            select(QuizRoundItem.id)
            .join(PracticeProblem, QuizRoundItem.problem_id == PracticeProblem.id)
            .where(
                QuizRoundItem.round_id == round_obj.id,
                QuizRoundItem.answered_at.is_(None),
                PracticeProblem.is_archived.is_(True),
            )
        )
    ).scalars().all()
    if archived_item_ids:
        await db.execute(
            sa_delete(QuizRoundItem).where(QuizRoundItem.id.in_(archived_item_ids))
        )
        await db.flush()

    remaining = (
        await db.execute(
            select(QuizRoundItem.id).where(QuizRoundItem.round_id == round_obj.id).limit(1)
        )
    ).scalar_one_or_none()
    if remaining is None:
        round_obj.status = "abandoned"
        round_obj.completed_at = datetime.now(timezone.utc)
        await db.flush()
        return None

    return await _serialize_active_exam(db, round_obj)


async def list_set_exam_history(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    user: User,
    limit: int = 20,
) -> list[dict[str, Any]]:
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    if is_guest_user(user):
        return []
    rounds = list(
        (
            await db.execute(
                select(QuizRound)
                .where(
                    QuizRound.user_id == user.id,
                    QuizRound.problem_set_id == ps.id,
                    QuizRound.kind == "exam",
                    QuizRound.status.in_(("completed", "abandoned")),
                )
                .order_by(QuizRound.completed_at.desc(), QuizRound.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
    if not rounds:
        return []

    round_ids = [r.id for r in rounds]
    item_rows = (
        await db.execute(
            select(
                QuizRoundItem.round_id,
                QuizRoundItem.problem_id,
                QuizRoundItem.user_answer,
                QuizRoundItem.is_correct,
            ).where(QuizRoundItem.round_id.in_(round_ids))
        )
    ).all()
    items_by_round: dict[uuid.UUID, list[tuple[uuid.UUID, str | None, bool | None]]] = defaultdict(list)
    for rid, pid, uans, ok in item_rows:
        items_by_round[rid].append((pid, uans, ok))

    meta_map = await _load_round_meta_map(db, user_id=user.id, round_ids=round_ids)

    out: list[dict[str, Any]] = []
    for r in rounds:
        ritems = items_by_round.get(r.id, [])
        total_cnt = len(ritems)
        answered_cnt = sum(1 for _, ans, _ in ritems if ans is not None and str(ans).strip())
        correct_cnt = sum(1 for _, _, ok in ritems if ok is True)
        acc = round((correct_cnt / total_cnt) * 100.0, 1) if total_cnt > 0 else 0.0

        meta_asset = meta_map.get(r.id)
        meta_content = meta_asset.content if (meta_asset and isinstance(meta_asset.content, dict)) else {}
        item_pts = meta_content.get("item_points") if isinstance(meta_content.get("item_points"), dict) else {}
        overrides = meta_content.get("score_overrides") if isinstance(meta_content.get("score_overrides"), dict) else {}
        total_pts: float | None = None
        earned_pts: float | None = None
        if item_pts:
            t_acc = 0.0
            e_acc = 0.0
            for pid, _ans, ok in ritems:
                pid_s = str(pid)
                mx = round(float(item_pts.get(pid_s, 1.0)), 2)
                t_acc += mx
                if pid_s in overrides:
                    e_acc += float(overrides[pid_s])
                elif ok is True:
                    e_acc += mx
            total_pts = round(t_acc, 2)
            earned_pts = round(e_acc, 2)

        out.append(
            {
                "id": r.id,
                "course_id": r.course_id,
                "problem_set_id": r.problem_set_id,
                "section_id": r.section_id,
                "status": r.status,
                "paper_title": meta_content.get("paper_title"),
                "total_points": total_pts,
                "earned_points": earned_pts,
                "created_at": as_utc(r.created_at),
                "completed_at": as_utc(r.completed_at) if r.completed_at else None,
                "time_limit_minutes": _derive_time_limit_minutes(r),
                "elapsed_seconds": _compute_elapsed_seconds(r),
                "total_count": total_cnt,
                "answered_count": answered_cnt,
                "correct_count": correct_cnt,
                "accuracy": acc,
            }
        )
    return out


async def grade_guest_set_paper_exam(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
    user: User,
    answers: list[dict[str, Any]],
    round_id: uuid.UUID | None = None,
    started_at: datetime | None = None,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    """访客套卷无状态整卷判分（零 LLM、零数据库写入）。"""
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    section = await _get_paper_section_or_404(db, problem_set_id=ps.id, section_id=section_id)
    (
        ordered_problems,
        snapshot_sections,
        item_points,
        total_points,
        _default_duration,
    ) = await _build_set_paper_snapshot(db, problem_set_id=ps.id, section=section)

    answer_map: dict[uuid.UUID, str] = {}
    for entry in answers:
        pid = entry.get("problem_id")
        if pid is not None:
            answer_map[pid] = str(entry.get("user_answer") or "")

    sec_info_by_pid: dict[str, tuple[str, str, str, float]] = {}
    for sec in snapshot_sections:
        sid = str(sec["id"])
        stitle = str(sec["title"])
        sqtype = normalize_question_type(str(sec["question_type"]))
        spts = round(float(sec["points_per_question"]), 2)
        for pid_str in sec["problem_ids"]:
            sec_info_by_pid[pid_str] = (sid, stitle, sqtype, spts)

    now_utc = datetime.now(timezone.utc)
    start_utc = as_utc(started_at) if started_at is not None else now_utc
    elapsed_seconds = (
        max(0, int((now_utc - start_utc).total_seconds()))
        if started_at is not None
        else None
    )
    if duration_minutes is not None and started_at is not None:
        expires_at: datetime | None = start_utc + timedelta(minutes=int(duration_minutes))
        timed_out = now_utc > expires_at
    else:
        expires_at = None
        timed_out = False

    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_diff: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_prio: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_concept: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    sec_scores: dict[str, dict[str, Any]] = {}

    answered_count = 0
    correct_count = 0
    earned_points_acc = 0.0
    all_warnings: list[str] = []
    items: list[dict[str, Any]] = []

    for idx, prob in enumerate(ordered_problems):
        pid_str = str(prob.id)
        raw_ans = answer_map.get(prob.id, "")
        spec = get_question_type_spec(prob.question_type)
        needs_manual = (not spec.supports_auto_grading) or spec.requires_llm_grading

        if needs_manual or not raw_ans.strip():
            is_ok = False
        else:
            outcome = await grade_problem_answer(prob, raw_ans, allow_llm=False)
            is_ok = outcome.is_correct
            if outcome.judge_mode == "manual":
                needs_manual = True
            for w in outcome.warnings:
                if w not in all_warnings:
                    all_warnings.append(w)

        if raw_ans.strip():
            answered_count += 1
        if is_ok:
            correct_count += 1

        sec_tuple = sec_info_by_pid.get(pid_str)
        max_pts = round(float(item_points.get(pid_str, sec_tuple[3] if sec_tuple else 1.0)), 2)
        earned_pts = max_pts if is_ok else 0.0
        earned_points_acc += earned_pts

        if sec_tuple is not None:
            sid, stitle, sqtype, _ = sec_tuple
            entry = sec_scores.setdefault(
                sid,
                {
                    "section_id": sid,
                    "title": stitle,
                    "question_type": sqtype,
                    "total_questions": 0,
                    "max_points": 0.0,
                    "earned_points": 0.0,
                },
            )
            entry["total_questions"] += 1
            entry["max_points"] = round(entry["max_points"] + max_pts, 2)
            entry["earned_points"] = round(entry["earned_points"] + earned_pts, 2)

        prio = problem_source_priority(prob.source, prob.problem_metadata)
        kps = extract_problem_concept_names(prob.knowledge_points)
        diff_key = str(prob.difficulty_layer or 1)
        canon_qtype = normalize_question_type(prob.question_type)
        by_type[canon_qtype][0] += 1
        by_diff[diff_key][0] += 1
        by_prio[prio][0] += 1
        if is_ok:
            by_type[canon_qtype][1] += 1
            by_diff[diff_key][1] += 1
            by_prio[prio][1] += 1
        for kp in (kps[:3] if kps else ["Uncategorized"]):
            by_concept[kp][0] += 1
            if is_ok:
                by_concept[kp][1] += 1

        items.append(
            {
                "problem_id": prob.id,
                "order_index": idx,
                "question_type": canon_qtype,
                "question": prob.question,
                "options": prob.options if isinstance(prob.options, dict) else None,
                "difficulty_layer": prob.difficulty_layer,
                "source_priority": prio,
                "source_label": problem_source_label(prob.problem_metadata),
                "knowledge_points": kps,
                "section_id": sec_tuple[0] if sec_tuple else None,
                "section_title": sec_tuple[1] if sec_tuple else None,
                "max_points": max_pts,
                "earned_points": earned_pts,
                "is_score_overridden": False,
                "needs_manual_grading": needs_manual,
                "user_answer": raw_ans,
                "is_correct": is_ok,
                "answered_at": now_utc,
                "correct_answer": prob.correct_answer,
                "explanation": prob.explanation,
            }
        )

    total_count = len(items)
    accuracy = round((correct_count / total_count) * 100.0, 1) if total_count > 0 else 0.0
    ordered_prio = {k: by_prio[k] for k in SOURCE_PRIORITY_ORDER if k in by_prio}
    ordered_diff = {k: by_diff[k] for k in ("1", "2", "3") if k in by_diff}

    return {
        "id": round_id or uuid.uuid4(),
        "course_id": None,
        "problem_set_id": ps.id,
        "section_id": section.id,
        "kind": "exam",
        "status": "completed",
        "paper_title": section.title,
        "total_points": total_points,
        "earned_points": round(earned_points_acc, 2),
        "by_section": list(sec_scores.values()),
        "created_at": start_utc,
        "completed_at": now_utc,
        "expires_at": expires_at,
        "time_limit_minutes": duration_minutes,
        "elapsed_seconds": elapsed_seconds,
        "timed_out": timed_out,
        "total_count": total_count,
        "answered_count": answered_count,
        "correct_count": correct_count,
        "accuracy": accuracy,
        "by_question_type": _build_breakdown(by_type),
        "by_difficulty": _build_breakdown(ordered_diff),
        "by_source_priority": _build_breakdown(ordered_prio),
        "by_concept": _build_breakdown(by_concept),
        "items": items,
        "warnings": all_warnings,
    }


# ── 公共导出名（供路由与跨包安全复用，满足架构守卫） ──
get_paper_section_or_404 = _get_paper_section_or_404
build_set_paper_snapshot = _build_set_paper_snapshot
