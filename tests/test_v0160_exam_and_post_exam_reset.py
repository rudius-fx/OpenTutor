"""v0.16.0 单元测试：D20 模拟考试模块 + P4 冲刺考后一键重排。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from libs.datetime_utils import as_utc
from libs.schedule_clock import study_day_for
from main import app
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import ConceptMastery, KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user
from services.practice.annotation import build_practice_problem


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
async def api_client(db_session: AsyncSession):
    user = User(id=uuid.uuid4(), name="Exam Tester", email="exam@test.local")
    db_session.add(user)
    await db_session.commit()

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


async def _seed_user_and_course(db_session, *, metadata: dict | None = None) -> tuple[User, Course]:
    user = (await db_session.execute(select(User).limit(1))).scalar_one_or_none()
    if user is None:
        user = User(id=uuid.uuid4(), name="Exam Tester", email=f"exam-{uuid.uuid4().hex[:6]}@test.local")
        db_session.add(user)
        await db_session.flush()
    course = Course(
        id=uuid.uuid4(),
        user_id=user.id,
        name="C Programming Exam Course",
        metadata_=metadata or {},
    )
    db_session.add(course)
    await db_session.flush()
    return user, course


@pytest.mark.asyncio
async def test_d20_exam_preview_start_anti_leak_and_priority_ordering(api_client, db_session):
    """D20 预览与开考：开放真题/模拟题、排除 AI staging 与诊断题、考中严禁泄露答案解析。"""
    _, course = await _seed_user_and_course(db_session)

    kn = KnowledgeNode(
        id=uuid.uuid4(),
        course_id=course.id,
        name="Pointer Arithmetic",
        canonical_name="pointer arithmetic",
    )
    db_session.add(kn)

    p_past = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Past",
        question={
            "question_type": "mc",
            "question": "Past exam pointer question?",
            "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
            "correct_answer": "A",
            "explanation": "Secret past explanation",
            "difficulty_layer": 3,
        },
        source="imported",
        knowledge_points=["Pointer Arithmetic"],
        extra_metadata={"source_priority": "past_exam", "bank_status": "in_bank"},
    )
    p_mock = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Mock",
        question={
            "question_type": "tf",
            "question": "Mock pointer statement",
            "correct_answer": "True",
            "explanation": "Secret mock explanation",
            "difficulty_layer": 2,
        },
        source="imported",
        knowledge_points=["Pointer Arithmetic"],
        extra_metadata={"source_priority": "mock", "bank_status": "in_bank"},
    )
    # AI staging 题（未答过）不得进入模拟考
    p_ai_staging = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="AI Staging",
        question={
            "question_type": "tf",
            "question": "AI staging question should not enter exam",
            "correct_answer": "False",
            "explanation": "AI exp",
            "difficulty_layer": 1,
        },
        source="ai_generated",
        knowledge_points=["Pointer Arithmetic"],
    )
    # 诊断题不得进入模拟考
    p_diag = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Diagnostic",
        question={
            "question_type": "tf",
            "question": "Diagnostic question should not enter exam",
            "correct_answer": "True",
            "explanation": "Diag exp",
            "difficulty_layer": 1,
        },
        source="imported",
        is_diagnostic=True,
        knowledge_points=["Pointer Arithmetic"],
    )
    db_session.add_all([p_past, p_mock, p_ai_staging, p_diag])
    await db_session.commit()

    # 1. 预览：只包含 2 道正式题（past_exam + mock）
    r_prev = await api_client.post(f"/api/exams/{course.id}/preview", json={})
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["available_count"] == 2
    assert prev["by_source_priority"]["past_exam"] == 1
    assert prev["by_source_priority"]["mock"] == 1
    assert prev["by_source_priority"]["ai_generated"] == 0

    # 2. 按优先级抽 1 道题 → 必然优先抽到 past_exam
    r_start = await api_client.post(
        f"/api/exams/{course.id}/start",
        json={"total_count": 1, "duration_minutes": 45},
    )
    assert r_start.status_code == 200
    started = r_start.json()
    assert started["kind"] == "exam"
    assert started["status"] == "in_progress"
    assert started["time_limit_minutes"] == 45
    assert started["remaining_seconds"] is not None and 2600 <= started["remaining_seconds"] <= 2700
    assert started["total_count"] == 1
    assert started["items"][0]["problem_id"] == str(p_past.id)
    assert started["items"][0]["source_priority"] == "past_exam"
    # D23 防泄题：进行中响应严禁包含答案与解析
    assert "correct_answer" not in started["items"][0]
    assert "explanation" not in started["items"][0]

    # 3. 重复开考（replace_active_exam=False）→ 409
    r_dup = await api_client.post(f"/api/exams/{course.id}/start", json={"total_count": 2})
    assert r_dup.status_code == 409

    # 4. replace_active_exam=True → 替换旧考场并开 2 题新考场
    r_rep = await api_client.post(
        f"/api/exams/{course.id}/start",
        json={"total_count": 2, "duration_minutes": None, "replace_active_exam": True},
    )
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["id"] != started["id"]
    assert rep["time_limit_minutes"] is None
    assert rep["remaining_seconds"] is None
    assert rep["total_count"] == 2

    # 5. GET /active 同样严禁泄露答案解析
    r_act = await api_client.get(f"/api/exams/{course.id}/active")
    assert r_act.status_code == 200
    act = r_act.json()
    assert act["id"] == rep["id"]
    for item in act["items"]:
        assert "correct_answer" not in item
        assert "explanation" not in item


@pytest.mark.asyncio
async def test_d20_exam_submit_blocks_quiz_bypass_and_persists_all_tracks(api_client, db_session):
    """D20 整卷交卷：封堵 /api/quiz/submit 绕过、考中查 report 409、交卷原子落库与重复交卷 409。"""
    user, course = await _seed_user_and_course(db_session)
    kn = KnowledgeNode(
        id=uuid.uuid4(),
        course_id=course.id,
        name="Struct Layout",
        canonical_name="struct layout",
    )
    db_session.add(kn)

    p1 = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Q1",
        question={
            "question_type": "mc",
            "question": "Which keyword declares a struct in C?",
            "options": {"A": "struct", "B": "class", "C": "record", "D": "tuple"},
            "correct_answer": "A",
            "explanation": "Use struct keyword.",
            "difficulty_layer": 1,
        },
        source="imported",
        knowledge_points=["Struct Layout"],
        extra_metadata={"source_priority": "past_exam", "bank_status": "in_bank"},
    )
    p2 = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Q2",
        question={
            "question_type": "tf",
            "question": "Struct variable name decays to pointer.",
            "correct_answer": "False",
            "explanation": "Must use & operator.",
            "difficulty_layer": 2,
        },
        source="imported",
        knowledge_points=["Struct Layout"],
        extra_metadata={"source_priority": "predicted", "bank_status": "in_bank"},
    )
    db_session.add_all([p1, p2])
    await db_session.commit()

    r_start = await api_client.post(
        f"/api/exams/{course.id}/start",
        json={"total_count": 2, "duration_minutes": 30},
    )
    assert r_start.status_code == 200
    round_id = r_start.json()["id"]

    # P0-3 防泄题绕过校验：/api/quiz/submit 不得接受 exam 轮次
    r_bypass = await api_client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p1.id), "user_answer": "A", "round_id": round_id},
    )
    assert r_bypass.status_code == 409

    # 考中查 report 必须 409
    r_early_rep = await api_client.get(f"/api/exams/rounds/{round_id}")
    assert r_early_rep.status_code == 409

    # 整卷交卷：p1 答对，p2 留空（空白直接判错）
    r_sub = await api_client.post(
        f"/api/exams/rounds/{round_id}/submit",
        json={"answers": [{"problem_id": str(p1.id), "user_answer": "A"}]},
    )
    assert r_sub.status_code == 200
    report = r_sub.json()
    assert report["status"] == "completed"
    assert report["total_count"] == 2
    assert report["answered_count"] == 1
    assert report["correct_count"] == 1
    assert report["accuracy"] == 50.0
    assert report["timed_out"] is False
    # 交卷后解锁标准答案与解析
    by_pid = {it["problem_id"]: it for it in report["items"]}
    assert by_pid[str(p1.id)]["is_correct"] is True
    assert by_pid[str(p1.id)]["correct_answer"] == "A"
    assert by_pid[str(p1.id)]["explanation"] == "Use struct keyword."
    assert by_pid[str(p2.id)]["is_correct"] is False
    assert by_pid[str(p2.id)]["correct_answer"] == "False"

    # 重复交卷必须 409
    r_sub2 = await api_client.post(
        f"/api/exams/rounds/{round_id}/submit",
        json={"answers": [{"problem_id": str(p1.id), "user_answer": "A"}]},
    )
    assert r_sub2.status_code == 409

    # 核验所有轨道均已持久化：PracticeResult(2)、WrongAnswer(1)、ProblemSRS(2)、ConceptMastery(1)
    prs = (
        await db_session.execute(
            select(PracticeResult).where(PracticeResult.user_id == user.id)
        )
    ).scalars().all()
    assert len(prs) == 2

    was = (
        await db_session.execute(
            select(WrongAnswer).where(WrongAnswer.user_id == user.id, WrongAnswer.course_id == course.id)
        )
    ).scalars().all()
    assert len(was) == 1
    assert was[0].problem_id == p2.id

    srs_rows = (
        await db_session.execute(
            select(ProblemSRS).where(ProblemSRS.user_id == user.id, ProblemSRS.course_id == course.id)
        )
    ).scalars().all()
    assert len(srs_rows) == 2

    cm_rows = (
        await db_session.execute(
            select(ConceptMastery).where(
                ConceptMastery.user_id == user.id,
                ConceptMastery.knowledge_node_id == kn.id,
            )
        )
    ).scalars().all()
    assert len(cm_rows) == 1
    assert cm_rows[0].practice_count >= 1

    # 历史列表与复盘详情均可查
    r_hist = await api_client.get(f"/api/exams/{course.id}/history")
    assert r_hist.status_code == 200
    assert len(r_hist.json()) == 1
    assert r_hist.json()[0]["id"] == round_id

    r_rep = await api_client.get(f"/api/exams/rounds/{round_id}")
    assert r_rep.status_code == 200
    assert r_rep.json()["correct_count"] == 1


@pytest.mark.asyncio
async def test_p4_post_exam_reset_smooth_spread_and_clear_sprint_only(api_client, db_session):
    """P4 考后一键重排：解除冲刺、平滑分散近期 ProblemSRS 与 ConceptMastery，不拉早远期记忆，不改 stability。"""
    now_utc = datetime.now(timezone.utc)
    today = study_day_for(now_utc, tz_name="Asia/Shanghai", cutoff_hour=4)

    user, course = await _seed_user_and_course(
        db_session,
        metadata={
            "exam_date": (today + timedelta(days=2)).isoformat(),
            "sprint_window_days": 14,
            "sprint": True,
            "difficulty_structure": {"1": 5, "2": 3, "3": 2},
        },
    )

    # 构造 4 道题：2 道近期堆积（review + learning）、1 道远期稳固（+25d 不得被拉早）、1 道已暂停（不得重排）
    probs: list[PracticeProblem] = []
    for idx in range(4):
        extra = {"source_priority": "exercise", "bank_status": "in_bank"}
        if idx == 3:
            extra["review_suspended"] = True
        probs.append(
            build_practice_problem(
                course_id=course.id,
                content_node_id=None,
                title=f"P{idx}",
                question={
                    "question_type": "tf",
                    "question": f"Post-exam problem {idx}",
                    "correct_answer": "True",
                    "explanation": "exp",
                    "difficulty_layer": 1,
                },
                source="imported",
                extra_metadata=extra,
            )
        )
    db_session.add_all(probs)
    await db_session.flush()

    far_due = now_utc + timedelta(days=25)
    srs_list = [
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=probs[0].id,
            course_id=course.id,
            fsrs_stability=1.5,
            fsrs_difficulty=6.0,
            fsrs_reps=3,
            fsrs_state="review",
            next_review_at=now_utc - timedelta(hours=2),
        ),
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=probs[1].id,
            course_id=course.id,
            fsrs_stability=4.0,
            fsrs_difficulty=5.0,
            fsrs_reps=2,
            fsrs_state="learning",
            next_review_at=now_utc + timedelta(hours=3),
        ),
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=probs[2].id,
            course_id=course.id,
            fsrs_stability=30.0,
            fsrs_difficulty=4.0,
            fsrs_reps=6,
            fsrs_state="review",
            next_review_at=far_due,
        ),
        ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=probs[3].id,
            course_id=course.id,
            fsrs_stability=2.0,
            fsrs_difficulty=5.0,
            fsrs_reps=2,
            fsrs_state="review",
            next_review_at=now_utc - timedelta(hours=1),
            review_suspended=True,
        ),
    ]
    db_session.add_all(srs_list)

    # 构造 3 个概念：2 个近期堆积（其中 1 个带会话重试 learning_step=1）、1 个远期稳固（+20d 不得拉早）
    nodes = [
        KnowledgeNode(id=uuid.uuid4(), course_id=course.id, name=f"Concept {i}", canonical_name=f"concept {i}")
        for i in range(3)
    ]
    db_session.add_all(nodes)
    await db_session.flush()

    cms = [
        ConceptMastery(
            id=uuid.uuid4(),
            user_id=user.id,
            knowledge_node_id=nodes[0].id,
            mastery_score=0.4,
            stability_days=1.2,
            due_date=today,
            next_review_at=now_utc,
            learning_step=1,
            retry_at=now_utc + timedelta(minutes=10),
            review_suspended=False,
        ),
        ConceptMastery(
            id=uuid.uuid4(),
            user_id=user.id,
            knowledge_node_id=nodes[1].id,
            mastery_score=0.6,
            stability_days=5.5,
            due_date=today + timedelta(days=1),
            next_review_at=now_utc + timedelta(days=1),
            learning_step=0,
            review_suspended=False,
        ),
        ConceptMastery(
            id=uuid.uuid4(),
            user_id=user.id,
            knowledge_node_id=nodes[2].id,
            mastery_score=0.9,
            stability_days=25.0,
            due_date=today + timedelta(days=20),
            next_review_at=now_utc + timedelta(days=20),
            learning_step=0,
            review_suspended=False,
        ),
    ]
    db_session.add_all(cms)
    await db_session.commit()

    # 执行 smooth_spread（spread_days=7）
    r_reset = await api_client.post(
        f"/api/courses/{course.id}/post-exam-reset",
        json={"mode": "smooth_spread", "spread_days": 7},
    )
    assert r_reset.status_code == 200
    body = r_reset.json()
    assert body["mode"] == "smooth_spread"
    assert body["spread_days"] == 7
    assert body["cleared_exam_date"] == (today + timedelta(days=2)).isoformat()
    assert body["cleared_forced_sprint"] is True
    assert body["rescheduled_problems"] == 2
    assert body["rescheduled_concepts"] == 2

    # 核验课程 metadata：exam_date 已归档到 last_exam_date，原有 difficulty_structure 完好保留
    await db_session.refresh(course)
    assert "exam_date" not in course.metadata_
    assert course.metadata_["last_exam_date"] == (today + timedelta(days=2)).isoformat()
    assert course.metadata_["sprint"] is False
    assert course.metadata_["difficulty_structure"] == {"1": 5, "2": 3, "3": 2}

    # 核验 ProblemSRS：薄弱题（1.5）排得比稳固题（4.0）更早，且均落入 [+1d, +7d]；远期题与暂停题未动；stability 未变
    for s in srs_list:
        await db_session.refresh(s)
    assert as_utc(srs_list[0].next_review_at) < as_utc(srs_list[1].next_review_at)
    assert srs_list[0].fsrs_stability == pytest.approx(1.5)
    assert srs_list[1].fsrs_stability == pytest.approx(4.0)
    assert abs((as_utc(srs_list[2].next_review_at) - far_due).total_seconds()) < 2
    assert as_utc(srs_list[3].next_review_at) < now_utc  # 暂停题未动

    # 核验 ConceptMastery：双时钟同步、learning_step/retry_at 已清空、远期概念未拉早、stability_days 未变
    for cm in cms:
        await db_session.refresh(cm)
    assert cms[0].learning_step == 0
    assert cms[0].retry_at is None
    assert cms[0].due_date is not None and today + timedelta(days=1) <= cms[0].due_date <= today + timedelta(days=7)
    assert cms[1].due_date is not None and cms[0].due_date <= cms[1].due_date <= today + timedelta(days=7)
    assert cms[0].next_review_at is not None and cms[1].next_review_at is not None
    assert cms[0].stability_days == pytest.approx(1.2)
    assert cms[2].due_date == today + timedelta(days=20)

    # 再测 clear_sprint_only：强制开启 sprint=True 但无 exam_date → 仅关冲刺、不覆盖已有 last_exam_date、不动排期
    course.metadata_ = {**course.metadata_, "sprint": True}
    await db_session.commit()
    r_only = await api_client.post(
        f"/api/courses/{course.id}/post-exam-reset",
        json={"mode": "clear_sprint_only"},
    )
    assert r_only.status_code == 200
    only_body = r_only.json()
    assert only_body["cleared_exam_date"] is None
    assert only_body["cleared_forced_sprint"] is True
    assert only_body["rescheduled_problems"] == 0
    assert only_body["rescheduled_concepts"] == 0
    await db_session.refresh(course)
    assert course.metadata_["last_exam_date"] == (today + timedelta(days=2)).isoformat()
    assert course.metadata_["sprint"] is False
