"""回归测试：POST /api/blocks/events 跳过已删/无效 course_id，避免 FK 报错与 503 重试风暴。"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from models.course import Course
from models.preference import PreferenceSignal
from models.user import User
from routers import block_routes
from services.auth.dependency import get_current_user
from services.block_decision.preference import record_block_event


@pytest_asyncio.fixture
async def block_events_env():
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
        owner = User(id=uuid.uuid4(), name="Owner", email="owner@example.com")
        other = User(id=uuid.uuid4(), name="Other", email="other@example.com")
        seed_db.add_all([owner, other])
        await seed_db.flush()
        course = Course(id=uuid.uuid4(), user_id=owner.id, name="Valid Course")
        other_course = Course(id=uuid.uuid4(), user_id=other.id, name="Other Course")
        seed_db.add_all([course, other_course])
        await seed_db.commit()

    app = FastAPI()
    app.include_router(block_routes.router, prefix="/api/blocks")

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        async with factory() as session:
            return (await session.execute(select(User).where(User.id == owner.id))).scalar_one()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, factory, owner, course, other_course

    await engine.dispose()


@pytest.mark.asyncio
async def test_post_block_events_skips_deleted_and_unauthorized_courses(block_events_env):
    client, factory, owner, course, other_course = block_events_env
    deleted_course_id = str(uuid.uuid4())

    resp = await client.post(
        "/api/blocks/events",
        json={
            "events": [
                {
                    "block_type": "chapter_list",
                    "event_type": "view",
                    "duration_ms": 18428,
                    "course_id": deleted_course_id,
                },
                {
                    "block_type": "quiz",
                    "event_type": "approve",
                    "duration_ms": 0,
                    "course_id": str(other_course.id),
                },
                {
                    "block_type": "notes",
                    "event_type": "view",
                    "duration_ms": 5000,
                    "course_id": "not-a-uuid",
                },
                {
                    "block_type": "chapter_list",
                    "event_type": "view",
                    "duration_ms": 12000,
                    "course_id": str(course.id),
                },
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"recorded": 1, "skipped": 3}

    async with factory() as db:
        signals = (
            await db.execute(select(PreferenceSignal).where(PreferenceSignal.user_id == owner.id))
        ).scalars().all()
        assert len(signals) == 1
        assert signals[0].course_id == course.id


@pytest.mark.asyncio
async def test_record_block_event_savepoint_does_not_poison_session(block_events_env):
    _client, factory, owner, course, _other_course = block_events_env
    async with factory() as db:
        # 先写入一条非法 course_id（触发 FK 失败），SAVEPOINT 应回滚自身而不污染外层事务
        await record_block_event(
            db=db,
            user_id=owner.id,
            course_id=uuid.uuid4(),
            event_type="view",
            block_type="chapter_list",
            metadata={"duration_ms": 1000},
        )
        # 紧接着在同一事务内写入合法事件并 commit 应成功
        await record_block_event(
            db=db,
            user_id=owner.id,
            course_id=course.id,
            event_type="approve",
            block_type="quiz",
        )
        await db.commit()

        signals = (
            await db.execute(select(PreferenceSignal).where(PreferenceSignal.user_id == owner.id))
        ).scalars().all()
        assert len(signals) == 1
        assert signals[0].course_id == course.id
