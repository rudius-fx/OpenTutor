"""Progress analytics endpoints — trends, weekly reports, templates, forecasting."""

import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.ingestion import StudySession
from models.progress import LearningProgress
from models.user import User
from services.progress.analytics import has_progress_evidence
from services.auth.dependency import get_current_user
from services.auth.roles import require_admin
from services.course_access import get_course_for_read_or_404, get_course_or_404

router = APIRouter()


class ApplyTemplateRequest(BaseModel):
    template_id: uuid.UUID
    course_id: uuid.UUID | None = None


# ── Time-Series Analytics ──


@router.get("/courses/{course_id}/trends", summary="Get course learning trends", description="Return daily mastery, study time, and quiz accuracy trends for charts.")
async def get_learning_trends(
    course_id: uuid.UUID,
    days: int = Query(default=30, ge=1, le=365),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get daily learning trends for charts: mastery, study time, quiz accuracy."""
    await get_course_for_read_or_404(db, course_id, user=user)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    session_day_expr = func.date(StudySession.started_at)
    session_rows = (
        await db.execute(
            select(
                session_day_expr.label("day"),
                func.coalesce(
                    func.sum(func.coalesce(StudySession.duration_minutes, 0)),
                    0,
                ).label("study_minutes"),
            )
            .where(
                StudySession.user_id == user.id,
                StudySession.course_id == course_id,
                StudySession.started_at >= cutoff,
                StudySession.started_at.is_not(None),
            )
            .group_by(session_day_expr)
        )
    ).all()

    progress_result = await db.execute(
        select(LearningProgress)
        .where(
            LearningProgress.user_id == user.id,
            LearningProgress.course_id == course_id,
        )
    )
    progress_rows = progress_result.scalars().all()

    from models.practice import PracticeProblem, PracticeResult
    from services.practice.problem_repo import course_visible_problem_filter

    quiz_day_expr = func.date(PracticeResult.answered_at)
    quiz_rows = (
        await db.execute(
            select(
                quiz_day_expr.label("day"),
                func.count(PracticeResult.id).label("quiz_total"),
                func.coalesce(
                    func.sum(case((PracticeResult.is_correct.is_(True), 1), else_=0)),
                    0,
                ).label("quiz_correct"),
            )
            .join(PracticeProblem, PracticeResult.problem_id == PracticeProblem.id)
            .where(
                PracticeResult.user_id == user.id,
                PracticeResult.answered_at >= cutoff,
                PracticeResult.answered_at.is_not(None),
                course_visible_problem_filter(course_id),
            )
            .group_by(quiz_day_expr)
        )
    ).all()

    daily: dict[str, dict] = {}
    for i in range(days):
        d = (now - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        daily[d] = {"date": d, "study_minutes": 0, "quiz_total": 0, "quiz_correct": 0}

    for day_val, minutes in session_rows:
        if day_val is not None:
            d = day_val.isoformat() if hasattr(day_val, "isoformat") else str(day_val)
            if d in daily:
                daily[d]["study_minutes"] += int(minutes or 0)

    for day_val, q_total, q_correct in quiz_rows:
        if day_val is not None:
            d = day_val.isoformat() if hasattr(day_val, "isoformat") else str(day_val)
            if d in daily:
                daily[d]["quiz_total"] += int(q_total or 0)
                daily[d]["quiz_correct"] += int(q_correct or 0)

    evidenced_progress = [p for p in progress_rows if has_progress_evidence(p)]
    current_mastery: float | None = (
        round((sum(p.mastery_score for p in evidenced_progress) / len(evidenced_progress)) * 100, 1)
        if evidenced_progress else None
    )

    trend_data = sorted(daily.values(), key=lambda x: x["date"])
    for entry in trend_data:
        entry["accuracy"] = (
            round(entry["quiz_correct"] / entry["quiz_total"] * 100, 1)
            if entry["quiz_total"] > 0 else None
        )

    return {
        "course_id": str(course_id),
        "days": days,
        "current_mastery": current_mastery,
        "trend": trend_data,
    }


@router.get("/trends", summary="Get global learning trends", description="Return daily learning trends aggregated across all courses.")
async def get_global_trends(
    days: int = Query(default=30, ge=1, le=365),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get global daily learning trends across all courses."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    session_day_expr = func.date(StudySession.started_at)
    session_rows = (
        await db.execute(
            select(
                session_day_expr.label("day"),
                func.coalesce(
                    func.sum(func.coalesce(StudySession.duration_minutes, 0)),
                    0,
                ).label("study_minutes"),
            )
            .where(
                StudySession.user_id == user.id,
                StudySession.started_at >= cutoff,
                StudySession.started_at.is_not(None),
            )
            .group_by(session_day_expr)
        )
    ).all()

    from models.practice import PracticeResult

    quiz_day_expr = func.date(PracticeResult.answered_at)
    quiz_rows = (
        await db.execute(
            select(
                quiz_day_expr.label("day"),
                func.count(PracticeResult.id).label("quiz_total"),
                func.coalesce(
                    func.sum(case((PracticeResult.is_correct.is_(True), 1), else_=0)),
                    0,
                ).label("quiz_correct"),
            )
            .where(
                PracticeResult.user_id == user.id,
                PracticeResult.answered_at >= cutoff,
                PracticeResult.answered_at.is_not(None),
            )
            .group_by(quiz_day_expr)
        )
    ).all()

    daily: dict[str, dict] = {}
    for i in range(days):
        d = (now - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d")
        daily[d] = {"date": d, "study_minutes": 0, "quiz_total": 0, "quiz_correct": 0}

    for day_val, minutes in session_rows:
        if day_val is not None:
            d = day_val.isoformat() if hasattr(day_val, "isoformat") else str(day_val)
            if d in daily:
                daily[d]["study_minutes"] += int(minutes or 0)

    for day_val, q_total, q_correct in quiz_rows:
        if day_val is not None:
            d = day_val.isoformat() if hasattr(day_val, "isoformat") else str(day_val)
            if d in daily:
                daily[d]["quiz_total"] += int(q_total or 0)
                daily[d]["quiz_correct"] += int(q_correct or 0)

    trend_data = sorted(daily.values(), key=lambda x: x["date"])
    for entry in trend_data:
        entry["accuracy"] = (
            round(entry["quiz_correct"] / entry["quiz_total"] * 100, 1)
            if entry["quiz_total"] > 0 else None
        )

    return {"days": days, "trend": trend_data}


# ── Daily Memory Timeline (v0.14.0) ──


@router.get(
    "/memory-timeline",
    summary="Get daily new-vs-reviewed concept memory timeline",
    description="Return per-day newly learned and reviewed concepts computed against all-time first study day.",
)
async def get_memory_timeline(
    days: int = Query(default=30, ge=1, le=365),
    course_id: uuid.UUID | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """按用户本地日切时钟聚合每日新学概念与复习概念明细（全量首学日防 30 天截断误判）。"""
    from libs.datetime_utils import as_utc
    from libs.schedule_clock import study_day_for
    from models.course import Course
    from models.knowledge_graph import ConceptMastery, KnowledgeNode
    from models.practice import PracticeProblem, PracticeResult
    from services.knowledge.concept_extractor import canonicalize_concept_name
    from services.loom_mastery import extract_problem_concept_names
    from services.spaced_repetition.retention import resolve_user_scheduling_prefs

    from services.course_access import list_readable_courses

    if course_id is not None:
        await get_course_for_read_or_404(db, course_id, user=user)
        readable_course_ids = [course_id]
    else:
        readable_courses = await list_readable_courses(db, user=user)
        readable_course_ids = [c.id for c in readable_courses]

    now = datetime.now(timezone.utc)
    prefs = await resolve_user_scheduling_prefs(db, user.id)
    tz_name = prefs.schedule_timezone
    cutoff_hour = prefs.day_cutoff_hour

    today = study_day_for(now, tz_name=tz_name, cutoff_hour=cutoff_hour)
    start_day = today - timedelta(days=days - 1)

    first_study_day: dict[tuple[uuid.UUID, str], date] = {}
    parsed_window_rows: list[tuple[date, bool, uuid.UUID, str, list[tuple[str, str]]]] = []

    if readable_course_ids:
        from models.problem_set import CourseProblemSet, ProblemSet
        from sqlalchemy import and_, or_

        course_name_by_id: dict[uuid.UUID, str] = {}
        c_rows = (
            await db.execute(select(Course.id, Course.name).where(Course.id.in_(readable_course_ids)))
        ).all()
        course_name_by_id = {cid: (cname or "") for cid, cname in c_rows}

        mount_rows = (
            await db.execute(
                select(CourseProblemSet.course_id, CourseProblemSet.problem_set_id)
                .join(ProblemSet, ProblemSet.id == CourseProblemSet.problem_set_id)
                .where(
                    CourseProblemSet.course_id.in_(readable_course_ids),
                    ProblemSet.is_archived.is_(False),
                    or_(
                        ProblemSet.owner_id == user.id,
                        ProblemSet.visibility.in_(("internal_public", "guest_public")),
                    ),
                )
            )
        ).all()
        courses_by_set: dict[uuid.UUID, list[uuid.UUID]] = {}
        mounted_set_ids: set[uuid.UUID] = set()
        for m_cid, m_psid in mount_rows:
            mounted_set_ids.add(m_psid)
            courses_by_set.setdefault(m_psid, []).append(m_cid)

        scope_filters = [
            and_(
                PracticeProblem.course_id.in_(readable_course_ids),
                PracticeProblem.problem_set_id.is_(None),
            )
        ]
        if mounted_set_ids:
            scope_filters.append(PracticeProblem.problem_set_id.in_(list(mounted_set_ids)))
        scope_expr = or_(*scope_filters)

        # 第一段：SQL GROUP BY problem_id 仅取每题历史首次作答时间，彻底替代全量历史流水拉取
        first_stmt = (
            select(
                PracticeResult.problem_id,
                func.min(PracticeResult.answered_at).label("first_answered_at"),
                PracticeProblem.course_id,
                PracticeProblem.problem_set_id,
                PracticeProblem.knowledge_points,
            )
            .join(PracticeProblem, PracticeResult.problem_id == PracticeProblem.id)
            .where(
                PracticeResult.user_id == user.id,
                PracticeResult.answered_at.is_not(None),
                scope_expr,
            )
            .group_by(
                PracticeResult.problem_id,
                PracticeProblem.course_id,
                PracticeProblem.problem_set_id,
                PracticeProblem.knowledge_points,
            )
        )
        for _pid, first_at, prob_cid, prob_psid, raw_kps in (await db.execute(first_stmt)).all():
            if first_at is None:
                continue
            target_cids: list[uuid.UUID] = []
            if prob_psid is not None and prob_psid in courses_by_set:
                target_cids = courses_by_set[prob_psid]
            elif prob_cid is not None and prob_cid in course_name_by_id:
                target_cids = [prob_cid]
            if not target_cids:
                continue
            first_day = study_day_for(as_utc(first_at), tz_name=tz_name, cutoff_hour=cutoff_hour)
            kp_names = extract_problem_concept_names(raw_kps)
            canons = [c for kp in kp_names if (c := canonicalize_concept_name(kp))]
            for cid in target_cids:
                for canon in canons:
                    key = (cid, canon)
                    prev_first = first_study_day.get(key)
                    if prev_first is None or first_day < prev_first:
                        first_study_day[key] = first_day

        # 第二段：仅拉取窗口期内（加 2 天时区/日切缓冲）的作答明细用于逐日统计
        window_cutoff_utc = now - timedelta(days=days + 2)
        win_stmt = (
            select(
                PracticeResult.id,
                PracticeResult.answered_at,
                PracticeResult.is_correct,
                PracticeProblem.course_id,
                PracticeProblem.problem_set_id,
                PracticeProblem.knowledge_points,
            )
            .join(PracticeProblem, PracticeResult.problem_id == PracticeProblem.id)
            .where(
                PracticeResult.user_id == user.id,
                PracticeResult.answered_at.is_not(None),
                PracticeResult.answered_at >= window_cutoff_utc,
                scope_expr,
            )
        )
        seen_result_course: set[tuple[uuid.UUID, uuid.UUID]] = set()
        for rid, answered_at, is_correct, prob_cid, prob_psid, raw_kps in (
            await db.execute(win_stmt)
        ).all():
            if answered_at is None:
                continue
            day = study_day_for(as_utc(answered_at), tz_name=tz_name, cutoff_hour=cutoff_hour)
            if not (start_day <= day <= today):
                continue
            target_cids = []
            if prob_psid is not None and prob_psid in courses_by_set:
                target_cids = courses_by_set[prob_psid]
            elif prob_cid is not None and prob_cid in course_name_by_id:
                target_cids = [prob_cid]
            kp_names = extract_problem_concept_names(raw_kps)
            canon_pairs = [
                (canon, kp)
                for kp in kp_names
                if (canon := canonicalize_concept_name(kp))
            ]
            for cid in target_cids:
                pair = (rid, cid)
                if pair in seen_result_course:
                    continue
                seen_result_course.add(pair)
                parsed_window_rows.append(
                    (day, bool(is_correct), cid, course_name_by_id.get(cid, ""), canon_pairs)
                )

    # 读取概念节点与掌握度用于丰富当前 stability / due_date / mastery_score
    if not readable_course_ids:
        kn_rows = []
    else:
        kn_stmt = (
            select(KnowledgeNode, ConceptMastery)
            .outerjoin(
                ConceptMastery,
                (ConceptMastery.knowledge_node_id == KnowledgeNode.id)
                & (ConceptMastery.user_id == user.id),
            )
            .where(KnowledgeNode.course_id.in_(readable_course_ids))
        )
        kn_rows = (await db.execute(kn_stmt)).all()

    meta_by_key: dict[tuple[uuid.UUID, str], dict] = {}
    for kn, cm in kn_rows:
        canon = kn.canonical_name or canonicalize_concept_name(kn.name)
        if not canon:
            continue
        meta_by_key[(kn.course_id, canon)] = {
            "concept_id": str(kn.id),
            "concept_name": kn.name,
            "stability_days": round(cm.stability_days, 1) if (cm and cm.stability_days is not None) else None,
            "due_date": cm.due_date.isoformat() if (cm and cm.due_date is not None) else None,
            "mastery_score": round(cm.mastery_score, 3) if (cm and cm.mastery_score is not None) else None,
        }

    # 第二段：按窗口内本地学习日聚合
    daily_practice: dict[date, dict[str, int]] = {}
    daily_concepts: dict[date, dict[tuple[uuid.UUID, str], dict]] = {}

    for day, is_correct, cid, cname, canon_pairs in parsed_window_rows:
        pstat = daily_practice.setdefault(day, {"total": 0, "correct": 0})
        pstat["total"] += 1
        if is_correct:
            pstat["correct"] += 1

        c_bucket = daily_concepts.setdefault(day, {})
        for canon, raw_label in canon_pairs:
            key = (cid, canon)
            entry = c_bucket.get(key)
            if entry is None:
                km = meta_by_key.get(key)
                entry = {
                    "concept_id": km["concept_id"] if km else None,
                    "concept_name": km["concept_name"] if km else raw_label,
                    "course_id": str(cid),
                    "course_name": cname,
                    "attempts": 0,
                    "correct": 0,
                    "stability_days": km["stability_days"] if km else None,
                    "due_date": km["due_date"] if km else None,
                    "mastery_score": km["mastery_score"] if km else None,
                }
                c_bucket[key] = entry
            entry["attempts"] += 1
            if is_correct:
                entry["correct"] += 1

    timeline: list[dict] = []
    total_new_concepts = 0
    total_reviewed_concepts = 0
    active_days = 0

    for i in range(days):
        day = today - timedelta(days=i)
        pstat = daily_practice.get(day, {"total": 0, "correct": 0})
        c_bucket = daily_concepts.get(day, {})
        new_concepts: list[dict] = []
        reviewed_concepts: list[dict] = []

        for key, entry in c_bucket.items():
            if first_study_day.get(key) == day:
                new_concepts.append(entry)
            else:
                reviewed_concepts.append(entry)

        new_concepts.sort(key=lambda x: (x["course_name"], x["concept_name"]))
        reviewed_concepts.sort(key=lambda x: (x["course_name"], x["concept_name"]))

        if pstat["total"] > 0:
            active_days += 1
        total_new_concepts += len(new_concepts)
        total_reviewed_concepts += len(reviewed_concepts)

        timeline.append({
            "date": day.isoformat(),
            "practice_total": pstat["total"],
            "practice_correct": pstat["correct"],
            "new_concepts_count": len(new_concepts),
            "reviewed_concepts_count": len(reviewed_concepts),
            "new_concepts": new_concepts,
            "reviewed_concepts": reviewed_concepts,
        })

    return {
        "days": days,
        "course_id": str(course_id) if course_id else None,
        "timezone": tz_name,
        "day_cutoff_hour": cutoff_hour,
        "summary": {
            "active_days": active_days,
            "total_new_concepts": total_new_concepts,
            "total_reviewed_concepts": total_reviewed_concepts,
        },
        "timeline": timeline,
    }


# ── Weekly Report ──


@router.get("/weekly-report", summary="Get weekly report", description="Generate a weekly learning report comparing this week to last week.")
async def get_weekly_report(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generate a weekly learning report with this-week vs last-week comparison."""
    now = datetime.now(timezone.utc)
    this_monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    last_monday = this_monday - timedelta(days=7)

    async def _week_stats(start: datetime, end: datetime) -> dict:
        sess_result = await db.execute(
            select(StudySession).where(
                StudySession.user_id == user.id,
                StudySession.started_at >= start,
                StudySession.started_at < end,
            )
        )
        sessions = sess_result.scalars().all()
        study_minutes = sum(s.duration_minutes or 0 for s in sessions)
        active_days = len({s.started_at.strftime("%Y-%m-%d") for s in sessions if s.started_at})

        from models.practice import PracticeResult
        quiz_result = await db.execute(
            select(PracticeResult).where(
                PracticeResult.user_id == user.id,
                PracticeResult.answered_at >= start,
                PracticeResult.answered_at < end,
            )
        )
        quizzes = quiz_result.scalars().all()
        quiz_total = len(quizzes)
        quiz_correct = sum(1 for q in quizzes if q.is_correct)
        accuracy: float | None = (
            round(quiz_correct / quiz_total * 100, 1) if quiz_total > 0 else None
        )

        return {
            "study_minutes": study_minutes,
            "active_days": active_days,
            "quiz_total": quiz_total,
            "quiz_correct": quiz_correct,
            "accuracy": accuracy,
        }

    this_week = await _week_stats(this_monday, now)
    last_week = await _week_stats(last_monday, this_monday)

    progress_result = await db.execute(
        select(LearningProgress).where(LearningProgress.user_id == user.id)
    )
    progress_rows = progress_result.scalars().all()
    evidenced_rows = [p for p in progress_rows if has_progress_evidence(p)]
    mastery_avg: float | None = (
        round(sum(p.mastery_score for p in evidenced_rows) / len(evidenced_rows) * 100, 1)
        if evidenced_rows else None
    )

    accuracy_delta: float | None = (
        round(this_week["accuracy"] - last_week["accuracy"], 1)
        if this_week["accuracy"] is not None and last_week["accuracy"] is not None
        else None
    )
    deltas = {
        "study_minutes": this_week["study_minutes"] - last_week["study_minutes"],
        "accuracy": accuracy_delta,
        "quiz_total": this_week["quiz_total"] - last_week["quiz_total"],
    }

    highlights: list[str] = []
    if this_week["active_days"] >= 5:
        highlights.append(f"Studied {this_week['active_days']} days this week!")
    if deltas["accuracy"] is not None and deltas["accuracy"] > 0:
        highlights.append(f"Quiz accuracy improved by {deltas['accuracy']}%")
    if this_week["quiz_total"] > 0:
        highlights.append(f"Completed {this_week['quiz_total']} quiz questions")
    if this_week["study_minutes"] > 0:
        highlights.append(f"Studied for {this_week['study_minutes']} minutes total")
    if not highlights:
        highlights.append("Start studying to see your weekly progress!")

    return {
        "period": {
            "start": this_monday.strftime("%Y-%m-%d"),
            "end": now.strftime("%Y-%m-%d"),
        },
        "this_week": this_week,
        "last_week": last_week,
        "deltas": deltas,
        "mastery_avg": mastery_avg,
        "highlights": highlights[:4],
    }


# ── Memory Stats ──


@router.get("/memory-stats", summary="Get memory statistics", description="Return memory consolidation statistics for the current user.")
async def get_memory_stats_endpoint(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get memory consolidation statistics."""
    from services.agent.memory_agent import get_memory_stats

    return await get_memory_stats(db, user.id)


@router.post("/memory-consolidate", summary="Trigger memory consolidation", description="Run memory consolidation pipeline for the current user.")
async def trigger_consolidation(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Trigger memory consolidation for the user."""
    from services.memory.pipeline import consolidate_memory

    result = await consolidate_memory(db, user.id)
    await db.commit()
    return result


# ── Templates ──


@router.get("/templates", summary="List learning templates", description="Return all available learning templates.")
async def list_templates(db: AsyncSession = Depends(get_db)):
    """List all available learning templates."""
    from services.templates.system import list_templates

    return await list_templates(db)


@router.post("/templates/apply", summary="Apply a learning template", description="Apply a learning template to the user's preferences.")
async def apply_template(
    body: ApplyTemplateRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Apply a learning template to the user's preferences."""
    from services.templates.system import apply_template

    result = await apply_template(db, user.id, body.template_id, body.course_id)
    await db.commit()
    return result


@router.post("/templates/seed", summary="Seed built-in templates", description="Seed built-in learning templates into the database.")
async def seed_templates(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Seed built-in learning templates (run once on setup)."""
    from services.templates.system import seed_builtin_templates

    count = await seed_builtin_templates(db)
    await db.commit()
    return {"seeded": count}
