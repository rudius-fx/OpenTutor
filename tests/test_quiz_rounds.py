"""M1d 行为测试：测验轮次防重复开轮、同轮重复提交 409、整轮自动归档、归档防死锁、不可判题过滤与过期收敛。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError, ConflictError
from models.course import Course
from models.practice import PracticeProblem, PracticeResult
from models.quiz_round import QuizRound, QuizRoundItem
from models.user import User
from routers import quiz as quiz_router
from services.auth.dependency import get_current_user
from services.practice.quiz_rounds import apply_round_item_answer


@pytest_asyncio.fixture
async def round_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as seed_db:
        user = User(id=uuid.uuid4(), name="M1d Owner", email="m1d@example.com")
        seed_db.add(user)
        await seed_db.flush()
        course = Course(id=uuid.uuid4(), user_id=user.id, name="408 计网")
        seed_db.add(course)
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.include_router(quiz_router.router, prefix="/api/quiz")

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        async with factory() as session:
            return (await session.execute(select(User).where(User.id == user.id))).scalar_one()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, factory, user, course

    await engine.dispose()


@pytest.mark.asyncio
async def test_round_lifecycle_duplicate_submit_409_and_auto_complete(round_env):
    client, factory, user, course = round_env
    async with factory() as db:
        p1 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="TCP 是面向连接的？", correct_answer="True", explanation="是。", order_index=1,
        )
        p2 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="UDP 提供可靠交付？", correct_answer="False", explanation="否。", order_index=2,
        )
        db.add_all([p1, p2])
        await db.commit()
        p1_id, p2_id = p1.id, p2.id

    # 1. 开启一轮
    r_start = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    assert r_start.status_code == 200, r_start.text
    round_data = r_start.json()
    round_id = round_data["id"]
    assert round_data["status"] == "in_progress"
    assert round_data["total_count"] == 2
    assert round_data["answered_count"] == 0

    # 2. 同课同类型不能同时开第二轮 → 409
    r_dup = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    assert r_dup.status_code == 409

    # 3. 答第 1 题
    r_sub1 = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p1_id), "user_answer": "True", "round_id": round_id},
    )
    assert r_sub1.status_code == 200, r_sub1.text
    b1 = r_sub1.json()
    assert b1["is_correct"] is True
    assert b1["round_progress"]["answered_count"] == 1
    assert b1["round_progress"]["status"] == "in_progress"

    # 4. 同一轮内重复提交第 1 题 → 必须返回 409 且零副作用（PracticeResult 仍只有 1 条）
    r_sub1_dup = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p1_id), "user_answer": "False", "round_id": round_id},
    )
    assert r_sub1_dup.status_code == 409
    async with factory() as db:
        results = (
            await db.execute(select(PracticeResult).where(PracticeResult.user_id == user.id))
        ).scalars().all()
        assert len(results) == 1

    # 5. 未答完可续做：GET /rounds/active 准确返回第 1 题已答、第 2 题未答
    r_active = await client.get(f"/api/quiz/rounds/active?course_id={course.id}")
    assert r_active.status_code == 200
    active_body = r_active.json()
    assert active_body["id"] == round_id
    assert active_body["answered_count"] == 1

    # 6. 答第 2 题 → 整轮自动 completed，completed_at 有值，移入往次记录
    r_sub2 = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p2_id), "user_answer": "False", "round_id": round_id},
    )
    assert r_sub2.status_code == 200, r_sub2.text
    b2 = r_sub2.json()
    assert b2["round_progress"]["status"] == "completed"
    assert b2["round_progress"]["completed_at"] is not None

    r_active2 = await client.get(f"/api/quiz/rounds/active?course_id={course.id}")
    assert r_active2.status_code == 200
    assert r_active2.json() is None

    r_hist = await client.get(f"/api/quiz/rounds/history?course_id={course.id}")
    assert r_hist.status_code == 200
    hist = r_hist.json()
    assert len(hist) == 1
    assert hist[0]["id"] == round_id
    assert hist[0]["status"] == "completed"
    assert hist[0]["correct_count"] == 2

    # 7. 整轮完成后允许开启新一轮
    r_start2 = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    assert r_start2.status_code == 200


@pytest.mark.asyncio
async def test_round_filters_ungradable_and_reconciles_on_archive_without_deadlock(round_env):
    client, factory, _user, course = round_env
    async with factory() as db:
        p_ungradable = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="缺答案判断题", correct_answer=None, order_index=1,
        )
        p_no_ans = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="mc",
            question="缺答案选择题", options={"A": "1"}, correct_answer=None, order_index=2,
        )
        p1 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="可判题 1", correct_answer="True", explanation="解析", order_index=3,
        )
        p2 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="可判题 2", correct_answer="False", explanation="解析", order_index=4,
        )
        db.add_all([p_ungradable, p_no_ans, p1, p2])
        await db.commit()
        p1_id, p2_id = p1.id, p2.id

    # 开轮必须自动过滤掉 free_response 与无答案题，只纳入 2 道可判题
    r_start = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    assert r_start.status_code == 200
    round_id = r_start.json()["id"]
    assert {it["problem_id"] for it in r_start.json()["items"]} == {str(p1_id), str(p2_id)}

    # 答完第 1 题后软归档未答的第 2 题 → 轮次必须自动收敛为 completed，绝不死锁
    assert (
        await client.post(
            "/api/quiz/submit",
            json={"problem_id": str(p1_id), "user_answer": "True", "round_id": round_id},
        )
    ).status_code == 200

    r_del = await client.delete(f"/api/quiz/problems/{p2_id}")
    assert r_del.status_code == 200

    r_active = await client.get(f"/api/quiz/rounds/active?course_id={course.id}")
    assert r_active.json() is None
    r_hist = await client.get(f"/api/quiz/rounds/history?course_id={course.id}")
    assert r_hist.json()[0]["status"] == "completed"


@pytest.mark.asyncio
async def test_round_abandon_expiry_and_atomic_update_conflict(round_env):
    client, factory, _user, course = round_env
    async with factory() as db:
        p1 = PracticeProblem(
            id=uuid.uuid4(), course_id=course.id, question_type="tf",
            question="题 1", correct_answer="True", explanation="解析", order_index=1,
        )
        db.add(p1)
        await db.commit()
        p1_id = p1.id

    # 1. 放弃轮次后允许新开
    r1 = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    rid1 = r1.json()["id"]
    r_ab = await client.post(f"/api/quiz/rounds/{rid1}/abandon")
    assert r_ab.status_code == 200 and r_ab.json()["status"] == "abandoned"

    # 2. 过期轮次在 GET /rounds/active 自动收敛落库，允许新开
    r2 = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    rid2 = uuid.UUID(r2.json()["id"])
    async with factory() as db:
        row = await db.get(QuizRound, rid2)
        row.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        await db.commit()

    assert (await client.get(f"/api/quiz/rounds/active?course_id={course.id}")).json() is None
    r3 = await client.post("/api/quiz/rounds", json={"course_id": str(course.id)})
    assert r3.status_code == 200
    rid3 = uuid.UUID(r3.json()["id"])

    # 3. 条件原子更新：模拟两个并发请求拿到同一个未答 item，第二个必须抛 ConflictError
    async with factory() as db:
        round_obj = await db.get(QuizRound, rid3)
        item = (
            await db.execute(
                select(QuizRoundItem).where(
                    QuizRoundItem.round_id == rid3,
                    QuizRoundItem.problem_id == p1_id,
                )
            )
        ).scalar_one()
        progress = await apply_round_item_answer(
            db, round_obj=round_obj, item=item, user_answer="True", is_correct=True
        )
        assert progress["status"] == "completed"
        await db.commit()

        with pytest.raises(ConflictError):
            await apply_round_item_answer(
                db, round_obj=round_obj, item=item, user_answer="False", is_correct=False
            )
