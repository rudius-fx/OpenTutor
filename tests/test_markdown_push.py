"""测试 POST /api/content/markdown（M1）：幂等替换、Frontmatter、外键进度保护与显式归档。"""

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
from libs.exceptions import AppError
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.problem_srs import ProblemSRS
from models.progress import LearningProgress
from models.user import User
from routers import upload as upload_router
from services.auth.dependency import get_current_user


@pytest_asyncio.fixture
async def markdown_env():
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
        user = User(id=uuid.uuid4(), name="Obsidian Owner", email="owner@example.com")
        seed_db.add(user)
        await seed_db.flush()
        course = Course(id=uuid.uuid4(), user_id=user.id, name="408 OS")
        seed_db.add(course)
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_req, exc: AppError):
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    app.state.test_session_factory = factory
    app.include_router(upload_router.router, prefix="/api/content")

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
async def test_push_markdown_idempotent_across_crlf_and_frontmatter(markdown_env):
    client, factory, _user, course = markdown_env
    md_lf = "---\ntitle: Chapter 3\n# comment should not become heading\ntags: [os]\n---\n\n# 进程管理\n进程是资源分配的基本单位。\n\n## 调度算法\n时间片轮转与多级反馈队列。\n"
    md_crlf = md_lf.replace("\n", "\r\n")

    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "408\\OS\\第3章.md", "content": md_lf},
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["status"] == "ok"
    assert b1["path"] == "408/OS/第3章.md"
    assert b1["nodes_created"] >= 1

    async with factory() as db:
        nodes = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().all()
        titles = [n.title for n in nodes]
        assert not any("comment should not become heading" in t for t in titles)
        assert any((n.metadata_ or {}).get("frontmatter") for n in nodes)
        first_node_ids = {n.id for n in nodes}

    # 同一内容用 Windows CRLF 重推应命中内容哈希短路
    r2 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "408/OS/第3章.md", "content": md_crlf},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "unchanged"

    async with factory() as db:
        after_ids = {
            n.id
            for n in (
                await db.execute(
                    select(CourseContentTree).where(CourseContentTree.course_id == course.id)
                )
            ).scalars().all()
        }
        assert after_ids == first_node_ids


@pytest.mark.asyncio
async def test_replace_preserves_problems_srs_and_learning_progress(markdown_env):
    client, factory, user, course = markdown_env
    v1 = "# 虚拟内存\n分页与分段。\n\n## 页面置换\nLRU 与 Clock 算法。\n"
    v2 = "# 虚拟内存\n分页、分段与段页式（已修订）。\n\n## 页面置换\n新增工作集模型。\n"

    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "408/OS/vm.md", "content": v1},
    )
    assert r1.status_code == 200

    async with factory() as db:
        nodes = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().all()
        target_node = next((n for n in nodes if "页面置换" in n.title), nodes[0])

        problem = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=target_node.id,
            question_type="mc",
            question="哪种算法可能出现 Belady 异常？",
            options={"A": "FIFO", "B": "LRU"},
            correct_answer="A",
            order_index=1,
        )
        db.add(problem)
        await db.flush()

        due_time = datetime.now(timezone.utc) + timedelta(days=3)
        srs = ProblemSRS(
            id=uuid.uuid4(),
            user_id=user.id,
            problem_id=problem.id,
            course_id=course.id,
            fsrs_stability=4.5,
            fsrs_difficulty=5.0,
            fsrs_reps=2,
            fsrs_state="review",
            next_review_at=due_time,
            total_reviews=2,
            total_correct=2,
        )
        progress = LearningProgress(
            id=uuid.uuid4(),
            user_id=user.id,
            course_id=course.id,
            content_node_id=target_node.id,
            status="reviewed",
            mastery_score=0.72,
            quiz_attempts=4,
            quiz_correct=3,
            fsrs_stability=3.2,
        )
        db.add_all([srs, progress])
        await db.commit()
        pid, srs_id, prog_id, old_title = problem.id, srs.id, progress.id, target_node.title
        old_node_id, old_identity_key = target_node.id, target_node.identity_key
        assert old_identity_key is not None

    # 默认更新正文：原地 Upsert 保留节点 id 与 identity_key，不归档旧题，不销毁 LearningProgress
    r2 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "408/OS/vm.md", "content": v2},
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["status"] == "ok"
    assert b2["archived_problems"] == 0
    assert b2["nodes_updated"] >= 1
    assert b2["nodes_retired"] == 0
    assert b2["sync_run_id"] is not None

    async with factory() as db:
        prob_after = await db.get(PracticeProblem, pid)
        srs_after = await db.get(ProblemSRS, srs_id)
        prog_after = await db.get(LearningProgress, prog_id)
        assert prob_after is not None and prob_after.is_archived is False
        assert prob_after.content_node_id == old_node_id
        assert srs_after is not None and srs_after.fsrs_stability == pytest.approx(4.5)
        assert prog_after is not None and prog_after.mastery_score == pytest.approx(0.72)
        assert prog_after.content_node_id == old_node_id
        new_node = await db.get(CourseContentTree, old_node_id)
        assert new_node is not None and new_node.title == old_title
        assert new_node.identity_key == old_identity_key
        assert new_node.retired_at is None


@pytest.mark.asyncio
async def test_explicit_archive_old_problems_and_replace_false_conflict(markdown_env):
    client, factory, user, course = markdown_env
    r1 = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "math/ch1.md", "content": "# 极限\n基础定义。"},
    )
    assert r1.status_code == 200

    # replace=false 时冲突返回 409
    r_conflict = await client.post(
        "/api/content/markdown",
        json={
            "course_id": str(course.id),
            "path": "math/ch1.md",
            "content": "# 极限\n新内容",
            "replace": False,
        },
    )
    assert r_conflict.status_code == 409

    async with factory() as db:
        node = (
            await db.execute(
                select(CourseContentTree).where(CourseContentTree.course_id == course.id)
            )
        ).scalars().first()
        prob = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            content_node_id=node.id,
            question_type="tf",
            question="极限唯一性成立？",
            correct_answer="True",
            order_index=1,
        )
        prog = LearningProgress(
            id=uuid.uuid4(),
            user_id=user.id,
            course_id=course.id,
            content_node_id=node.id,
            mastery_score=0.5,
        )
        db.add_all([prob, prog])
        await db.commit()
        pid, prog_id = prob.id, prog.id

    # 显式 archive_old_problems=True：旧题归档，但 LearningProgress 依然保留
    r2 = await client.post(
        "/api/content/markdown",
        json={
            "course_id": str(course.id),
            "path": "math/ch1.md",
            "content": "# 极限\n重构后的内容。",
            "archive_old_problems": True,
        },
    )
    assert r2.status_code == 200
    assert r2.json()["archived_problems"] == 1

    async with factory() as db:
        prob_after = await db.get(PracticeProblem, pid)
        prog_after = await db.get(LearningProgress, prog_id)
        assert prob_after.is_archived is True
        assert prob_after.content_node_id is None
        assert prog_after is not None and prog_after.mastery_score == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_invalid_path_rejected_and_frontmatter_only_fallback(markdown_env):
    client, _factory, _user, course = markdown_env

    bad = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "../secret.md", "content": "hi"},
    )
    assert bad.status_code in (400, 422)

    fm_only = await client.post(
        "/api/content/markdown",
        json={"course_id": str(course.id), "path": "notes/meta.md", "content": "---\nk: v\n---\n"},
    )
    assert fm_only.status_code == 200
    assert fm_only.json()["nodes_created"] == 1
