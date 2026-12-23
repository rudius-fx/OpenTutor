"""v0.15.0 独立题库模块集成与回归测试（D14 / D15 / D16 / D23）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_srs import ProblemSRS
from models.user import User
from services.auth.dependency import get_current_user
from services.practice.annotation import build_practice_problem
from services.practice.question_bank import pull_problems_for_concept
from services.practice.source_policy import (
    is_daily_eligible_priority,
    problem_bank_status,
    problem_source_priority,
    problem_source_weight,
)
from services.review.queue_builder import build_today_queue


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
    user = User(id=uuid.uuid4(), email="bank@example.com", name="Bank Tester")
    course = Course(
        id=uuid.uuid4(),
        user_id=user.id,
        name="C Programming",
        metadata_={"concept_scheduling_enabled": False},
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


def test_source_priority_weights_and_daily_eligibility():
    assert problem_source_priority("imported", None) == "exercise"
    assert problem_source_priority("ai_generated", None) == "ai_generated"
    assert problem_source_weight("imported", {"source_priority": "past_exam"}) > problem_source_weight(
        "imported", {"source_priority": "exercise"}
    )
    assert is_daily_eligible_priority("imported", {"source_priority": "past_exam"}) is False
    assert is_daily_eligible_priority("imported", {"source_priority": "predicted"}) is False
    assert is_daily_eligible_priority("imported", {"source_priority": "mock"}) is False
    assert is_daily_eligible_priority("imported", {"source_priority": "exercise"}) is True
    assert is_daily_eligible_priority("ai_generated", None) is True

    # D15 入库状态：导入题恒入库，staging AI 题首答后入库，历史老 AI 题兼容入库
    assert problem_bank_status("imported", {"bank_status": "staging"}, total_attempts=0) == "in_bank"
    assert problem_bank_status("ai_generated", {"bank_status": "staging"}, total_attempts=0) == "staging"
    assert problem_bank_status("ai_generated", {"bank_status": "staging"}, total_attempts=1) == "in_bank"
    assert problem_bank_status("ai_generated", {}, total_attempts=0) == "in_bank"


@pytest.mark.asyncio
async def test_d14_exam_only_isolation_across_quiz_list_rounds_and_today_queue(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    now = datetime.now(timezone.utc)

    p_exam = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Exam",
        question={
            "question_type": "mc",
            "question": "Past exam question",
            "options": {"A": "1", "B": "2"},
            "correct_answer": "A",
            "explanation": "exp",
            "difficulty_layer": 3,
        },
        source="imported",
        extra_metadata={"source_priority": "past_exam"},
    )
    p_daily = build_practice_problem(
        course_id=course.id,
        content_node_id=None,
        title="Daily",
        question={
            "question_type": "mc",
            "question": "Daily exercise question",
            "options": {"A": "1", "B": "2"},
            "correct_answer": "B",
            "explanation": "exp",
            "difficulty_layer": 1,
        },
        source="imported",
        extra_metadata={"source_priority": "exercise"},
    )
    db_session.add_all([p_exam, p_daily])
    await db_session.flush()
    # v0.47.0 R5：套卷级模考保护（将 p_exam 编入未考课程试卷，取代旧 D14 按单题 source_priority 盲拦）
    from models.generated_asset import GeneratedAsset

    db_session.add(
        GeneratedAsset(
            id=uuid.uuid4(),
            user_id=user.id,
            course_id=course.id,
            asset_type="exam_paper",
            title="2026 真题模拟卷",
            content={
                "duration_minutes": 120,
                "sections": [
                    {
                        "id": "sec-1",
                        "title": "一、单选题",
                        "question_type": "mc",
                        "points_per_question": 5.0,
                        "problem_ids": [str(p_exam.id)],
                    }
                ],
            },
            metadata_={"origin": "manual", "paper_kind": "past_exam", "exam_shield": True},
            batch_id=uuid.uuid4(),
            version=1,
            is_archived=False,
        )
    )
    db_session.add_all([
        ProblemSRS(
            user_id=user.id,
            problem_id=p_exam.id,
            course_id=course.id,
            fsrs_state="review",
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            next_review_at=now - timedelta(hours=2),
        ),
        ProblemSRS(
            user_id=user.id,
            problem_id=p_daily.id,
            course_id=course.id,
            fsrs_state="review",
            fsrs_stability=1.0,
            fsrs_difficulty=5.0,
            next_review_at=now - timedelta(hours=2),
        ),
    ])
    await db_session.commit()

    # 1. GET /api/quiz/{course_id} 必须排除 past_exam
    r_quiz = await api_client.get(f"/api/quiz/{course.id}")
    assert r_quiz.status_code == 200
    ids = {item["id"] for item in r_quiz.json()}
    assert str(p_daily.id) in ids
    assert str(p_exam.id) not in ids

    # 2. 今日队列必须排除 past_exam
    q = await build_today_queue(db_session, user_id=user.id, course_id=course.id, now=now)
    due_ids = {item["problem_id"] for item in q["due"] if item["kind"] == "problem"}
    assert str(p_daily.id) in due_ids
    assert str(p_exam.id) not in due_ids

    # 3. quiz 轮次显式传入真题 ID 被拒绝/过滤，exam 轮次允许
    r_quiz_round = await api_client.post(
        "/api/quiz/rounds",
        json={"course_id": str(course.id), "kind": "quiz", "problem_ids": [str(p_exam.id)]},
    )
    assert r_quiz_round.status_code in (400, 422)

    r_exam_round = await api_client.post(
        "/api/quiz/rounds",
        json={"course_id": str(course.id), "kind": "exam", "problem_ids": [str(p_exam.id)]},
    )
    assert r_exam_round.status_code == 200
    assert len(r_exam_round.json()["items"]) == 1


@pytest.mark.asyncio
async def test_d15_d23_bank_list_zero_leak_staging_promotion_and_user_scoped_stats(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course
    other_user = User(id=uuid.uuid4(), email="other@example.com", name="Other")
    ch = CourseContentTree(id=uuid.uuid4(), course_id=course.id, title="Pointers", level=0)
    kn = KnowledgeNode(
        id=uuid.uuid4(), course_id=course.id, name="Pointer Basics", canonical_name="pointer basics"
    )
    p_ai_staging = build_practice_problem(
        course_id=course.id,
        content_node_id=ch.id,
        title="Pointers",
        question={
            "question_type": "tf",
            "question": "AI staging question?",
            "correct_answer": "True",
            "explanation": "Secret explanation",
            "difficulty_layer": 1,
        },
        source="ai_generated",
        knowledge_points=["Pointer Basics"],
    )
    p_diag = build_practice_problem(
        course_id=course.id,
        content_node_id=ch.id,
        title="Diag",
        question={
            "question_type": "tf",
            "question": "Diagnostic only",
            "correct_answer": "True",
            "explanation": "exp",
        },
        source="derived",
        is_diagnostic=True,
    )
    p_imp = build_practice_problem(
        course_id=course.id,
        content_node_id=ch.id,
        title="Pointers",
        question={
            "question_type": "mc",
            "question": "Imported exercise?",
            "options": {"A": "Yes", "B": "No"},
            "correct_answer": "A",
            "explanation": "Hidden explanation",
            "difficulty_layer": 2,
        },
        source="imported",
        knowledge_points=["Pointer Basics"],
    )
    db_session.add_all([other_user, ch, kn, p_ai_staging, p_diag, p_imp])
    await db_session.flush()
    # 其他用户的作答不应污染当前用户统计
    db_session.add(
        PracticeResult(
            id=uuid.uuid4(),
            user_id=other_user.id,
            problem_id=p_imp.id,
            user_answer="B",
            is_correct=False,
        )
    )
    await db_session.commit()

    # 1. 默认题库列表隐藏 staging AI 题与 is_diagnostic 题，且严格不泄漏答案/解析
    r_bank = await api_client.get(f"/api/question-bank/{course.id}")
    assert r_bank.status_code == 200
    body = r_bank.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == str(p_imp.id)
    assert "correct_answer" not in item
    assert "explanation" not in item
    assert item["total_attempts"] == 0
    assert item["accuracy"] is None

    # 2. include_staging=true 可看到未首答 AI 题，但仍排除 is_diagnostic
    r_with_staging = await api_client.get(
        f"/api/question-bank/{course.id}", params={"include_staging": "true"}
    )
    assert r_with_staging.json()["total"] == 2

    # 3. 首次作答后，AI staging 题自动升格为 in_bank
    r_sub = await api_client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p_ai_staging.id), "user_answer": "True"},
    )
    assert r_sub.status_code == 200

    r_bank_after = await api_client.get(f"/api/question-bank/{course.id}")
    assert r_bank_after.json()["total"] == 2

    # 4. 错题重做同样触发 staging 升格
    p_ai_staging2 = build_practice_problem(
        course_id=course.id,
        content_node_id=ch.id,
        title="Pointers",
        question={
            "question_type": "tf",
            "question": "AI staging via retry?",
            "correct_answer": "True",
            "explanation": "exp",
        },
        source="ai_generated",
        knowledge_points=["Pointer Basics"],
    )
    db_session.add(p_ai_staging2)
    await db_session.flush()
    wa = WrongAnswer(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        problem_id=p_ai_staging2.id,
        user_answer="False",
        correct_answer="True",
        mastered=False,
    )
    db_session.add(wa)
    await db_session.commit()

    r_retry = await api_client.post(
        f"/api/wrong-answers/{wa.id}/retry",
        json={"user_answer": "True"},
    )
    assert r_retry.status_code == 200
    await db_session.refresh(p_ai_staging2)
    assert p_ai_staging2.problem_metadata["bank_status"] == "in_bank"


@pytest.mark.asyncio
async def test_d16_pull_for_concept_difficulty_structure_and_gap_generation(
    api_client: AsyncClient, db_session: AsyncSession, user_and_course
):
    user, course = user_and_course

    # 验证 CourseMetadata.difficulty_structure 越界拦截
    r_bad = await api_client.patch(
        f"/api/courses/{course.id}",
        json={"metadata": {"difficulty_structure": {"1": 99}}},
    )
    assert r_bad.status_code == 422

    r_ok = await api_client.patch(
        f"/api/courses/{course.id}",
        json={"metadata": {"difficulty_structure": {"1": 2, "2": 1, "3": 0}}},
    )
    assert r_ok.status_code == 200

    kn = KnowledgeNode(
        id=uuid.uuid4(), course_id=course.id, name="Struct Init", canonical_name="struct init"
    )
    # 放入 3 道 1 级未答练习题（上限 2，不应超拉）+ 0 道 2 级题（缺口 1）
    probs = [
        build_practice_problem(
            course_id=course.id,
            content_node_id=None,
            title="Struct",
            question={
                "question_type": "tf",
                "question": f"L1 question {i}",
                "correct_answer": "True",
                "explanation": "exp",
                "difficulty_layer": 1,
            },
            source="imported",
            knowledge_points=["Struct Init"],
        )
        for i in range(3)
    ]
    db_session.add_all([kn, *probs])
    await db_session.commit()

    class _StubClient:
        async def extract(self, _sys, _prompt):
            return (
                json.dumps(
                    [
                        {
                            "question_type": "mc",
                            "question": "Generated L2 struct initialization question in C",
                            "options": {"A": "opt1", "B": "opt2", "C": "opt3", "D": "opt4"},
                            "correct_answer": "A",
                            "explanation": "Generated explanation",
                            "difficulty_layer": 2,
                        }
                    ]
                ),
                None,
            )

    await db_session.refresh(course)
    out = await pull_problems_for_concept(
        db_session,
        user_id=user.id,
        course=course,
        concept_id=kn.id,
        auto_generate_missing=True,
        start_round=True,
        llm_client=_StubClient(),
    )
    await db_session.commit()

    assert out["selected_count"] == 3  # 2 道未答 L1 + 1 道补齐 L2
    assert out["generated_count"] == 1
    assert out["missing_by_difficulty"] == {"1": 0, "2": 0, "3": 0}
    assert out["round"] is not None
    assert out["round"]["total_count"] == 3

    # 再开一轮且 replace_active_round=False → 前置 409
    r_conflict = await api_client.post(
        f"/api/question-bank/{course.id}/pull-for-concept",
        json={"concept_id": str(kn.id), "start_round": True, "replace_active_round": False},
    )
    assert r_conflict.status_code == 409
