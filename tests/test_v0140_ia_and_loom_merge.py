"""v0.14.0 集成与回归测试：
1. 全局作息与目标保持率设置（GET/PUT /api/preferences/scheduling + 画像列表隔离 + upsert 清除 dismissed_at）
2. 课程 PATCH metadata 显式传 null 清除 desired_retention 回退全局默认
3. FSRS 保持率换算（R=0.90 恒等、非 0.90 同步 next_review_at、degraded/rating=1 不缩放）
4. 单概念手动调期 action='reschedule'（due_date / offset_days 互斥与清零 learning_step/retry_at）
5. 本章错题子树过滤（列表与 /stats 口径一致 + 返回 content_node_id）
6. LOOM 转正（图谱/路径/LOOM 无 404 门控 + 概念级遗忘预测暂停隔离）
7. 今日队列 by_course 返回 est_minutes 并读取用户自定义日切小时
8. 每日记忆时间线（全量首学日跨 30 天+含归档题不误判为新学）
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.schedule_clock import study_day_cutoff_utc, study_day_for
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.preference import UserPreference
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user
from services.loom_mastery import apply_concept_srs_action, update_concept_mastery
from services.preference.engine import save_preference
from services.review.queue_builder import build_today_queue
from services.spaced_repetition.forgetting_forecast import predict_forgetting
from services.spaced_repetition.retention import scheduled_days_for_retention


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def user_and_course(db_session: AsyncSession):
    user = User(id=uuid.uuid4(), email="v0140@example.com", name="Tester")
    course = Course(
        id=uuid.uuid4(),
        user_id=user.id,
        name="C Programming",
        metadata_={"concept_scheduling_enabled": True},
    )
    db_session.add_all([user, course])
    await db_session.commit()
    return user, course


@pytest_asyncio.fixture
async def api_client(db_session: AsyncSession, user_and_course):
    user, _ = user_and_course

    async def _override_db():
        yield db_session

    async def _override_user():
        return user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_scheduling_preferences_crud_and_dismiss_reset(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, _ = user_and_course

    # 默认值
    resp = await api_client.get("/api/preferences/scheduling")
    assert resp.status_code == 200
    body = resp.json()
    assert body["day_cutoff_hour"] == 4
    assert body["default_desired_retention"] == 0.9

    # 更新作息与保持率
    resp = await api_client.put(
        "/api/preferences/scheduling",
        json={
            "day_cutoff_hour": 6,
            "schedule_timezone": "Asia/Tokyo",
            "default_desired_retention": 0.85,
        },
    )
    assert resp.status_code == 200
    updated = resp.json()
    assert updated == {
        "day_cutoff_hour": 6,
        "schedule_timezone": "Asia/Tokyo",
        "default_desired_retention": 0.85,
    }

    # 画像列表不应包含 3 个系统调度维度
    list_resp = await api_client.get("/api/preferences/")
    assert list_resp.status_code == 200
    dims = {p["dimension"] for p in list_resp.json()}
    assert "day_cutoff_hour" not in dims
    assert "schedule_timezone" not in dims
    assert "default_desired_retention" not in dims

    # 若偏好曾被软删除，save_preference upsert 应自动清除 dismissed_at
    pref = (
        await db_session.execute(
            select(UserPreference).where(
                UserPreference.user_id == user.id,
                UserPreference.dimension == "day_cutoff_hour",
            )
        )
    ).scalars().first()
    assert pref is not None
    pref.dismissed_at = datetime.now(timezone.utc)
    pref.dismissal_reason = "manual"
    await db_session.commit()

    await save_preference(
        db_session,
        user.id,
        dimension="day_cutoff_hour",
        value="2",
        scope="global",
        source="settings",
    )
    await db_session.commit()
    await db_session.refresh(pref)
    assert pref.value == "2"
    assert pref.dismissed_at is None
    assert pref.dismissal_reason is None


@pytest.mark.asyncio
async def test_course_patch_metadata_null_clears_desired_retention(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    _, course = user_and_course

    r1 = await api_client.patch(
        f"/api/courses/{course.id}",
        json={"metadata": {"desired_retention": 0.85}},
    )
    assert r1.status_code == 200
    assert r1.json()["metadata"]["desired_retention"] == 0.85

    # 显式传 null 清除课程覆盖（回退全局默认）
    r2 = await api_client.patch(
        f"/api/courses/{course.id}",
        json={"metadata": {"desired_retention": None}},
    )
    assert r2.status_code == 200
    assert "desired_retention" not in (r2.json()["metadata"] or {})


def test_retention_formula_identity_and_monotonicity():
    # R == 0.90 精确恒等 max(1, round(S))
    assert scheduled_days_for_retention(10.0, 0.90) == 10
    assert scheduled_days_for_retention(3.4, 0.90) == 3
    # R 越低间隔越长，R 越高间隔越短
    assert scheduled_days_for_retention(10.0, 0.80) > 10
    assert scheduled_days_for_retention(10.0, 0.95) < 10


@pytest.mark.asyncio
async def test_retention_scaling_syncs_next_review_at_and_reschedule_action(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    course.metadata_ = {"concept_scheduling_enabled": True, "desired_retention": 0.80}
    kn = KnowledgeNode(
        id=uuid.uuid4(),
        course_id=course.id,
        name="Pointer Arithmetic",
        canonical_name="pointer arithmetic",
    )
    cm = ConceptMastery(
        user_id=user.id,
        knowledge_node_id=kn.id,
        mastery_score=0.7,
        practice_count=3,
        correct_count=3,
        wrong_count=0,
        stability_days=10.0,
        fsrs_difficulty=5.0,
        last_practiced_at=datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc),
    )
    db_session.add_all([kn, cm])
    await db_session.commit()

    now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    updated = await update_concept_mastery(
        db_session,
        user.id,
        "Pointer Arithmetic",
        course.id,
        correct=True,
        now=now,
    )
    await db_session.commit()
    assert updated is not None
    # R=0.80 缩放后，next_review_at 必须与 due_date 日切点严格同步
    expected_utc = study_day_cutoff_utc(updated.due_date)
    assert updated.next_review_at.replace(tzinfo=timezone.utc) == expected_utc

    # 手动调期 reschedule（通过 HTTP 路由验证）
    # 模拟处于暂停和重试阶梯，reschedule 应清零
    updated.review_suspended = True
    updated.learning_step = 2
    updated.retry_at = now + timedelta(minutes=10)
    await db_session.commit()

    target_date = (study_day_for(datetime.now(timezone.utc)) + timedelta(days=5)).isoformat()
    res = await api_client.post(
        f"/api/courses/{course.id}/concepts/{kn.id}/srs-action",
        json={"action": "reschedule", "due_date": target_date},
    )
    assert res.status_code == 200
    payload = res.json()
    assert payload["action"] == "reschedule"
    assert payload["due_date"] == target_date
    assert payload["review_suspended"] is False

    await db_session.refresh(updated)
    assert updated.learning_step == 0
    assert updated.retry_at is None
    assert updated.review_suspended is False

    # 互斥校验：同时传 due_date 和 offset_days 报错
    bad = await api_client.post(
        f"/api/courses/{course.id}/concepts/{kn.id}/srs-action",
        json={"action": "reschedule", "due_date": target_date, "offset_days": 3},
    )
    assert bad.status_code in (400, 422)


@pytest.mark.asyncio
async def test_wrong_answers_chapter_subtree_filter_and_stats_consistency(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    ch1 = CourseContentTree(id=uuid.uuid4(), course_id=course.id, title="Chapter 1", level=0)
    sub1 = CourseContentTree(
        id=uuid.uuid4(), course_id=course.id, parent_id=ch1.id, title="Section 1.1", level=1
    )
    ch2 = CourseContentTree(id=uuid.uuid4(), course_id=course.id, title="Chapter 2", level=0)
    p1 = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=sub1.id,
        question_type="mc",
        question="Q in 1.1",
        correct_answer="A",
    )
    p2 = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        content_node_id=ch2.id,
        question_type="mc",
        question="Q in 2",
        correct_answer="B",
    )
    wa1 = WrongAnswer(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        problem_id=p1.id,
        user_answer="C",
        correct_answer="A",
        mastered=False,
    )
    wa2 = WrongAnswer(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        problem_id=p2.id,
        user_answer="C",
        correct_answer="B",
        mastered=False,
    )
    db_session.add_all([ch1, sub1, ch2, p1, p2, wa1, wa2])
    await db_session.commit()

    # 选父章 ch1（含子章）→ 只返回 sub1 的错题，且 stats.total == 1
    list_res = await api_client.get(
        f"/api/wrong-answers/{course.id}",
        params={"content_node_id": str(ch1.id), "include_descendants": "true"},
    )
    assert list_res.status_code == 200
    items = list_res.json()
    assert len(items) == 1
    assert items[0]["id"] == str(wa1.id)
    assert items[0]["content_node_id"] == str(sub1.id)

    stats_res = await api_client.get(
        f"/api/wrong-answers/{course.id}/stats",
        params={"content_node_id": str(ch1.id), "include_descendants": "true"},
    )
    assert stats_res.status_code == 200
    assert stats_res.json()["total"] == 1
    assert stats_res.json()["unmastered"] == 1

    # 选父章 ch1（不含子章）→ 0 条
    strict_res = await api_client.get(
        f"/api/wrong-answers/{course.id}",
        params={"content_node_id": str(ch1.id), "include_descendants": "false"},
    )
    assert strict_res.status_code == 200
    assert strict_res.json() == []


@pytest.mark.asyncio
async def test_loom_promoted_and_concept_forgetting_forecast_excludes_suspended(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    kn_active = KnowledgeNode(
        id=uuid.uuid4(), course_id=course.id, name="Struct", canonical_name="struct"
    )
    kn_paused = KnowledgeNode(
        id=uuid.uuid4(), course_id=course.id, name="Union", canonical_name="union"
    )
    old_time = datetime.now(timezone.utc) - timedelta(days=30)
    cm_active = ConceptMastery(
        user_id=user.id,
        knowledge_node_id=kn_active.id,
        mastery_score=0.5,
        practice_count=2,
        correct_count=1,
        wrong_count=1,
        stability_days=1.0,
        last_practiced_at=old_time,
        review_suspended=False,
    )
    cm_paused = ConceptMastery(
        user_id=user.id,
        knowledge_node_id=kn_paused.id,
        mastery_score=0.5,
        practice_count=2,
        correct_count=1,
        wrong_count=1,
        stability_days=1.0,
        last_practiced_at=old_time,
        review_suspended=True,
    )
    db_session.add_all([kn_active, kn_paused, cm_active, cm_paused])
    await db_session.commit()

    # LOOM 端点直接 200，不再 404
    g_res = await api_client.get(f"/api/progress/courses/{course.id}/knowledge-graph")
    assert g_res.status_code == 200
    lp_res = await api_client.get(f"/api/progress/courses/{course.id}/learning-path")
    assert lp_res.status_code == 200
    loom_res = await api_client.get(f"/api/progress/courses/{course.id}/loom")
    assert loom_res.status_code == 200

    # 遗忘预测读 ConceptMastery，已暂停概念不计入 urgent_count
    fc = await predict_forgetting(db_session, user.id, course.id)
    assert fc["source"] == "concept"
    assert fc["total_items"] == 2
    assert fc["urgent_count"] == 1
    by_title = {p["title"]: p for p in fc["predictions"]}
    assert by_title["Union"]["urgency"] == "suspended"
    assert by_title["Union"]["review_suspended"] is True
    assert by_title["Struct"]["urgency"] == "overdue"


@pytest.mark.asyncio
async def test_today_queue_by_course_est_minutes_and_memory_timeline_first_study_day(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    now = datetime.now(timezone.utc)
    today = study_day_for(now)

    # 旧题（已归档！）45 天前首次作答，今日再次练习同一概念 → 今日必须算“复习”而非“新学”
    p_old_archived = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="mc",
        question="Old pointer Q",
        knowledge_points=["Pointers"],
        is_archived=True,
    )
    p_active = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="short_answer",
        question="Active pointer Q",
        knowledge_points=["Pointers"],
        is_archived=False,
    )
    p_brand_new = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="mc",
        question="New recursion Q",
        knowledge_points=["Recursion"],
        is_archived=False,
    )
    r_45d_ago = PracticeResult(
        id=uuid.uuid4(),
        user_id=user.id,
        problem_id=p_old_archived.id,
        user_answer="A",
        is_correct=True,
        answered_at=now - timedelta(days=45),
    )
    r_today_review = PracticeResult(
        id=uuid.uuid4(),
        user_id=user.id,
        problem_id=p_active.id,
        user_answer="A",
        is_correct=True,
        answered_at=now,
    )
    r_today_new = PracticeResult(
        id=uuid.uuid4(),
        user_id=user.id,
        problem_id=p_brand_new.id,
        user_answer="B",
        is_correct=False,
        answered_at=now,
    )
    # 同时构造 ProblemSRS 测 by_course.est_minutes
    course.metadata_ = {"concept_scheduling_enabled": False}
    srs = ProblemSRS(
        user_id=user.id,
        problem_id=p_active.id,
        course_id=course.id,
        fsrs_state="review",
        fsrs_stability=2.0,
        fsrs_difficulty=5.0,
        next_review_at=now - timedelta(hours=1),
    )
    db_session.add_all(
        [p_old_archived, p_active, p_brand_new, r_45d_ago, r_today_review, r_today_new, srs]
    )
    await db_session.commit()

    # 1. 验证 memory-timeline 30 天窗口不会被 45 天前归档记录截断误判
    tl_res = await api_client.get("/api/progress/memory-timeline", params={"days": 30})
    assert tl_res.status_code == 200
    tl = tl_res.json()
    today_entry = next(d for d in tl["timeline"] if d["date"] == today.isoformat())
    new_names = {c["concept_name"] for c in today_entry["new_concepts"]}
    rev_names = {c["concept_name"] for c in today_entry["reviewed_concepts"]}
    assert "Recursion" in new_names
    assert "Pointers" not in new_names
    assert "Pointers" in rev_names

    # 2. 验证 by_course 携带 est_minutes
    q = await build_today_queue(db_session, user_id=user.id, now=now)
    assert len(q["by_course"]) == 1
    assert q["by_course"][0]["est_minutes"] >= 1
