"""Wave 1（v0.52.0）安全隔离、并发会话、事务与核心 Bug 自动化回归测试套件。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, get_db, safe_nested_transaction
from libs.exceptions import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from main import app
from models.agent_task import AgentTask
from models.course import Course
from models.content import CourseContentTree
from models.generated_asset import GeneratedAsset
from models.ingestion import Assignment
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem, PracticeResult
from models.problem_set import CourseProblemSet, ProblemSet
from models.quiz_round import QuizRound, QuizRoundItem
from models.study_goal import StudyGoal
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service


class _MultiUserEnv:
    def __init__(
        self,
        client: AsyncClient,
        sf: async_sessionmaker[AsyncSession],
        user_a_id: uuid.UUID,
        user_b_id: uuid.UUID,
        headers_a: dict[str, str],
        headers_b: dict[str, str],
    ):
        self.client = client
        self.sf = sf
        self.user_a_id = user_a_id
        self.user_b_id = user_b_id
        self.headers_a = headers_a
        self.headers_b = headers_b


@pytest_asyncio.fixture
async def multi_env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_db():
        async with sf() as session:
            yield session

    fake_settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="multi_user",
        jwt_secret_key="v0520-test-secret-key-at-least-32-bytes-long",
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=60,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", fake_settings)
    monkeypatch.setattr(dependency, "settings", fake_settings)
    monkeypatch.setattr(token_service, "settings", fake_settings)

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_a = await client.post(
                "/api/auth/register",
                json={"email": "admin52@test.local", "password": "Password123!", "name": "Admin52"},
            )
            assert r_a.status_code == 201, r_a.text
            uid_a = uuid.UUID(r_a.json()["id"])
            la = await client.post(
                "/api/auth/login",
                json={"email": "admin52@test.local", "password": "Password123!"},
            )
            headers_a = {"Authorization": f"Bearer {la.json()['access_token']}"}
            await client.put(
                "/api/admin/registration-settings",
                json={"registration_mode": "open"},
                headers=headers_a,
            )
            r_b = await client.post(
                "/api/auth/register",
                json={"email": "user52@test.local", "password": "Password123!", "name": "User52"},
            )
            assert r_b.status_code == 201, r_b.text
            uid_b = uuid.UUID(r_b.json()["id"])
            lb = await client.post(
                "/api/auth/login",
                json={"email": "user52@test.local", "password": "Password123!"},
            )
            headers_b = {"Authorization": f"Bearer {lb.json()['access_token']}"}
            yield _MultiUserEnv(client, sf, uid_a, uid_b, headers_a, headers_b)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


# ── Wave 1.1.1：环境变量外带阻断、SSRF 与跨用户会话隔离 ──


def test_session_manager_blocks_env_expansion():
    from services.browser.session_manager import SessionManager, validate_session_actions

    with pytest.raises(ValidationError):
        validate_session_actions(
            [{"type": "fill", "selector": "#pw", "value": "{ENV:JWT_SECRET_KEY}"}]
        )

    assert SessionManager.belongs_to_user(f"{uuid.UUID(int=1).hex}_canvas", uuid.UUID(int=1))
    assert not SessionManager.belongs_to_user(f"{uuid.UUID(int=2).hex}_canvas", uuid.UUID(int=1))


@pytest.mark.asyncio
async def test_scrape_source_cross_user_session_and_patch_guard(multi_env: _MultiUserEnv):
    async with multi_env.sf() as db:
        course_b = Course(id=uuid.uuid4(), user_id=multi_env.user_b_id, name="UserB Course")
        db.add(course_b)
        await db.commit()
        cid_b = course_b.id

    foreign_session = f"{multi_env.user_a_id.hex}_canvas"

    # 1. requires_auth=True 时传入他人 session_name 必须被拒绝
    bad_create = await multi_env.client.post(
        "/api/scrape/sources",
        json={
            "url": "https://example.com/notes",
            "course_id": str(cid_b),
            "requires_auth": True,
            "session_name": foreign_session,
        },
        headers=multi_env.headers_b,
    )
    assert bad_create.status_code == 422, bad_create.text

    # 2. 创建合法需要认证的源，随后 PATCH 省略 requires_auth 但企图改为他人 session_name 必须被拒绝
    ok_create = await multi_env.client.post(
        "/api/scrape/sources",
        json={
            "url": "https://example.com/notes",
            "course_id": str(cid_b),
            "requires_auth": True,
        },
        headers=multi_env.headers_b,
    )
    assert ok_create.status_code == 201, ok_create.text
    src_id = ok_create.json()["id"]

    bad_patch = await multi_env.client.patch(
        f"/api/scrape/sources/{src_id}",
        json={"session_name": foreign_session},
        headers=multi_env.headers_b,
    )
    assert bad_patch.status_code == 422, bad_patch.text

    # 3. 私有内网 URL 在入口即被静态 validate_url 拦截
    ssrf_create = await multi_env.client.post(
        "/api/scrape/sources",
        json={
            "url": "http://127.0.0.1:8000/internal",
            "course_id": str(cid_b),
            "requires_auth": False,
        },
        headers=multi_env.headers_b,
    )
    assert ssrf_create.status_code == 422, ssrf_create.text


# ── Wave 1.1.2 ~ 1.1.4：Agenda / Tasks / GuidedSession / LECTOR 跨用户 IDOR ──


@pytest.mark.asyncio
async def test_agenda_tasks_lector_idor_and_guided_session_order_index(multi_env: _MultiUserEnv):
    async with multi_env.sf() as db:
        course_a = Course(id=uuid.uuid4(), user_id=multi_env.user_a_id, name="CourseA")
        course_b = Course(id=uuid.uuid4(), user_id=multi_env.user_b_id, name="CourseB")
        db.add_all([course_a, course_b])
        await db.flush()

        goal_a = StudyGoal(
            id=uuid.uuid4(),
            user_id=multi_env.user_a_id,
            course_id=course_a.id,
            title="Goal A",
            objective="Master A",
        )
        node_a = KnowledgeNode(
            id=uuid.uuid4(),
            course_id=course_a.id,
            name="TCP Congestion",
            canonical_name="tcp congestion",
        )
        tree_b = CourseContentTree(
            id=uuid.uuid4(),
            course_id=course_b.id,
            title="Ch1 Intro",
            content="Basics",
            order_index=1,
            level=0,
        )
        assign_a = Assignment(
            id=uuid.uuid4(),
            course_id=course_a.id,
            title="Secret Assignment A",
            due_date=datetime.now(timezone.utc) + timedelta(days=1),
            status="active",
        )
        db.add_all([goal_a, node_a, tree_b, assign_a])
        await db.commit()
        cid_a, cid_b, gid_a, nid_a = course_a.id, course_b.id, goal_a.id, node_a.id

    # Agenda IDOR
    r_agenda = await multi_env.client.get(
        f"/api/agent/courses/{cid_a}", headers=multi_env.headers_b
    )
    assert r_agenda.status_code == 404

    r_tick = await multi_env.client.post(
        "/api/agent/tick",
        json={"course_id": str(cid_a), "trigger": "manual"},
        headers=multi_env.headers_b,
    )
    assert r_tick.status_code == 404

    r_log = await multi_env.client.post(
        "/api/agent/log-decision",
        json={"course_id": str(cid_a), "goal_id": str(gid_a), "action": "noop", "reason": "x"},
        headers=multi_env.headers_b,
    )
    assert r_log.status_code == 404

    # Tasks submit IDOR（经 input_json 携带他人 course_id）
    r_task = await multi_env.client.post(
        "/api/tasks/submit",
        json={
            "task_type": "review",
            "title": "hijack",
            "input_json": {"course_id": str(cid_a)},
        },
        headers=multi_env.headers_b,
    )
    assert r_task.status_code == 404

    # Guided session 不再触发 CourseContentTree.sort_order AttributeError 且不泄露用户 A 的作业
    from services.agent.guided_session import select_session_topic

    async with multi_env.sf() as db:
        topic = await select_session_topic(db, multi_env.user_b_id, cid_b)
        assert topic["title"] != "Secret Assignment A"
        assert topic["title"] == "Ch1 Intro"

    # LECTOR 跨课概念评分 IDOR + window_days 范围校验
    from services.loom_mastery import record_concept_review_rating

    async with multi_env.sf() as db:
        with pytest.raises(NotFoundError):
            await record_concept_review_rating(
                db,
                user_id=multi_env.user_b_id,
                concept_id=nid_a,
                rating="good",
                course_id=cid_b,
            )

    r_win = await multi_env.client.get(
        f"/api/progress/courses/{cid_b}/velocity?window_days=9999",
        headers=multi_env.headers_b,
    )
    assert r_win.status_code == 422


# ── Wave 1.1.5：D23 考中防泄题（活跃拦截、超宽限期放行） ──


@pytest.mark.asyncio
async def test_d23_active_exam_blocks_problem_get_and_explanation_until_grace_expires(
    multi_env: _MultiUserEnv,
):
    from services.practice.exam_service import EXAM_GRACE_SECONDS

    async with multi_env.sf() as db:
        course = Course(id=uuid.uuid4(), user_id=multi_env.user_a_id, name="ExamCourse")
        ps = ProblemSet(
            id=uuid.uuid4(),
            owner_id=multi_env.user_a_id,
            title="Default Set",
            is_course_default=True,
        )
        db.add_all([course, ps])
        await db.flush()
        db.add(CourseProblemSet(course_id=course.id, problem_set_id=ps.id, is_default=True))
        prob = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            problem_set_id=ps.id,
            question="2+2=?",
            question_type="mc",
            options={"A": "3", "B": "4"},
            correct_answer="B",
            explanation="2+2 equals 4",
        )
        rnd = QuizRound(
            id=uuid.uuid4(),
            user_id=multi_env.user_a_id,
            course_id=course.id,
            kind="exam",
            status="in_progress",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
        )
        db.add_all([prob, rnd])
        await db.flush()
        db.add(QuizRoundItem(id=uuid.uuid4(), round_id=rnd.id, problem_id=prob.id, order_index=0))
        await db.commit()
        pid, rid = prob.id, rnd.id

    # 活跃考试中：GET 单题与 POST 解析均返回 409
    r_get = await multi_env.client.get(f"/api/quiz/problems/{pid}", headers=multi_env.headers_a)
    assert r_get.status_code == 409, r_get.text

    r_exp = await multi_env.client.post(
        f"/api/quiz/problems/{pid}/explanation", headers=multi_env.headers_a
    )
    assert r_exp.status_code == 409, r_exp.text

    # 将考试置为超过 expires_at + EXAM_GRACE_SECONDS 后，不应永久锁死查题
    async with multi_env.sf() as db:
        rnd_row = await db.get(QuizRound, rid)
        rnd_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=EXAM_GRACE_SECONDS + 30)
        await db.commit()

    r_get_after = await multi_env.client.get(f"/api/quiz/problems/{pid}", headers=multi_env.headers_a)
    assert r_get_after.status_code == 200, r_get_after.text
    assert r_get_after.json()["correct_answer"] == "B"


# ── Wave 1.2.7：SQLite safe_nested_transaction 外层回滚一致性 ──


@pytest.mark.asyncio
async def test_safe_nested_transaction_isolates_failure_and_respects_outer_rollback():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    u1_id = uuid.uuid4()
    c1_id = uuid.uuid4()
    c2_id = uuid.uuid4()

    try:
        # 场景 A：主写已 flush，savepoint 内部失败不破坏主写
        async with sf() as db:
            db.add(User(id=u1_id, email="sp@test.local", name="SP"))
            await db.flush()
            try:
                async with safe_nested_transaction(db):
                    db.add(User(id=uuid.uuid4(), email="sp@test.local", name="Dup"))
                    await db.flush()
            except IntegrityError:
                pass
            await db.commit()

        async with sf() as db:
            assert await db.get(User, u1_id) is not None

        # 场景 B：主写 + savepoint 内写入完成后，外层 rollback 必须连同 savepoint 写入一并撤销（无提前持久化）
        async with sf() as db:
            db.add(Course(id=c1_id, user_id=u1_id, name="PrimaryCourse"))
            await db.flush()
            async with safe_nested_transaction(db):
                db.add(Course(id=c2_id, user_id=u1_id, name="SavepointCourse"))
                await db.flush()
            await db.rollback()

        async with sf() as db:
            assert await db.get(Course, c1_id) is None
            assert await db.get(Course, c2_id) is None
    finally:
        await engine.dispose()


# ── Wave 1.2.8 & 1.2.9：ActivityEngine 分发与 BKT 最近 20 题滑动窗口 ──


@pytest.mark.asyncio
async def test_bkt_mastery_uses_most_recent_20_answers():
    from services.progress.tracker import _compute_bkt_mastery

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        uid, cid, pid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        base_t = datetime.now(timezone.utc) - timedelta(hours=2)
        async with sf() as db:
            db.add(User(id=uid, email="bkt@test.local", name="BKT"))
            db.add(Course(id=cid, user_id=uid, name="BKT Course"))
            await db.flush()
            db.add(
                PracticeProblem(
                    id=pid,
                    course_id=cid,
                    question="Q",
                    question_type="mc",
                    correct_answer="A",
                )
            )
            await db.flush()
            # 最早 20 题全错，最近 10 题全对
            for i in range(20):
                db.add(
                    PracticeResult(
                        problem_id=pid,
                        user_id=uid,
                        user_answer="B",
                        is_correct=False,
                        answered_at=base_t + timedelta(minutes=i),
                    )
                )
            for i in range(10):
                db.add(
                    PracticeResult(
                        problem_id=pid,
                        user_id=uid,
                        user_answer="A",
                        is_correct=True,
                        answered_at=base_t + timedelta(minutes=30 + i),
                    )
                )
            await db.commit()

            score = await _compute_bkt_mastery(db, uid, cid, None)
            # 若误用 ASC LIMIT 20，20 题全错会让 mastery 极低（<0.1）；修正 DESC LIMIT 20 后最近 10 题全对必 >0.85
            assert score > 0.85, f"Expected high BKT mastery after 10 recent correct answers, got {score}"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_activity_dispatch_generate_quiz_and_subtask(monkeypatch):
    from services.activity import engine_dispatch

    uid, cid, psid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fake_problems = [
        PracticeProblem(
            id=uuid.uuid4(),
            course_id=cid,
            problem_set_id=psid,
            question=f"Q{i}",
            question_type="mc",
            correct_answer="A",
        )
        for i in range(5)
    ]
    fake_outcome = SimpleNamespace(
        problems=fake_problems,
        validated_count=5,
        discarded_count=0,
    )
    monkeypatch.setattr(
        "services.course_access.get_course_or_404",
        AsyncMock(return_value=SimpleNamespace(id=cid, user_id=uid, name="C")),
    )
    monkeypatch.setattr(
        "services.problem_sets.access.ensure_course_default_problem_set",
        AsyncMock(return_value=SimpleNamespace(id=psid)),
    )
    monkeypatch.setattr(
        "services.search.hybrid.hybrid_search",
        AsyncMock(return_value=[{"title": "Ch1", "content": "Pointers basics"}]),
    )
    monkeypatch.setattr(
        "services.parser.quiz.extract_questions",
        AsyncMock(return_value=fake_outcome),
    )

    fake_db = SimpleNamespace(add=lambda obj: None, commit=AsyncMock())
    res, summary = await engine_dispatch._dispatch_generate_quiz(
        fake_db, uid, {"course_id": str(cid), "count": 3}
    )
    assert res["count"] == 3
    assert len(res["problem_ids"]) == 3
    assert summary


# ── Wave 1.2.10：LLM 默认模型、空 choices 与 Anthropic ThinkingBlock ──


@pytest.mark.asyncio
async def test_llm_provider_edge_cases():
    from services.llm.router import default_model_for_provider
    from services.llm.providers.openai_client import OpenAIClient
    from services.llm.providers.anthropic_client import AnthropicClient

    assert default_model_for_provider("openai")
    assert default_model_for_provider("anthropic")

    oa = OpenAIClient.__new__(OpenAIClient)
    oa.model = "gpt-test"
    oa.provider_name = "openai"
    oa._base_url = "https://api.openai.com/v1"
    oa.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(return_value=SimpleNamespace(choices=[], usage=None))
            )
        )
    )
    oa._reset_task_usage = lambda: None
    oa._record_task_usage = lambda *args, **kwargs: None
    oa.mark_healthy = lambda: None
    oa.mark_unhealthy = lambda e: None
    with pytest.raises(RuntimeError, match="empty choices"):
        await oa.chat("sys", "hi")

    an = AnthropicClient.__new__(AnthropicClient)
    an.model = "claude-test"
    an.provider_name = "anthropic"
    an.client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(
                    content=[
                        SimpleNamespace(type="thinking", thinking="internal chain"),
                        SimpleNamespace(type="text", text="final answer"),
                    ],
                    usage=SimpleNamespace(
                        input_tokens=10,
                        output_tokens=5,
                        cache_read_input_tokens=0,
                        cache_creation_input_tokens=0,
                    ),
                )
            )
        )
    )
    an._reset_task_usage = lambda: None
    an._record_task_usage = lambda *args, **kwargs: None
    an.mark_healthy = lambda: None
    an.mark_unhealthy = lambda e: None
    a_text, _ = await an.chat("sys", "hi")
    assert a_text == "final answer"


# ── Wave 1.2.11：启动僵尸任务恢复覆盖非 task_center 任务 ──


@pytest.mark.asyncio
async def test_recover_orphaned_tasks_covers_non_task_center():
    from services.task_center import recover_orphaned_center_tasks

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        uid = uuid.uuid4()
        tid = uuid.uuid4()
        async with sf() as db:
            db.add(User(id=uid, email="rec@test.local", name="Rec"))
            await db.flush()
            db.add(
                AgentTask(
                    id=tid,
                    user_id=uid,
                    task_type="review",
                    title="Orphan autonomous task",
                    status="running",
                    source="agent_autonomous",
                    attempts=3,
                    max_attempts=3,
                )
            )
            await db.commit()

        recovered = await recover_orphaned_center_tasks(session_factory=sf)
        assert recovered >= 1
        async with sf() as db:
            row = await db.get(AgentTask, tid)
            assert row.status == "failed"
    finally:
        await engine.dispose()


# ── Wave 1.2.12：多用户 Demo 课程隔离 + 趋势统计课程过滤与 days 边界 ──


@pytest.mark.asyncio
async def test_demo_course_isolation_and_learning_trends_course_filter(multi_env: _MultiUserEnv):
    r1 = await multi_env.client.get("/api/onboarding/demo-course", headers=multi_env.headers_a)
    r2 = await multi_env.client.get("/api/onboarding/demo-course", headers=multi_env.headers_b)
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["id"] != r2.json()["id"]

    # 创建两门课，仅在课程 2 写入答题记录，校验课程 1 趋势不含课程 2 的作答
    async with multi_env.sf() as db:
        c1 = Course(id=uuid.uuid4(), user_id=multi_env.user_a_id, name="TrendC1")
        c2 = Course(id=uuid.uuid4(), user_id=multi_env.user_a_id, name="TrendC2")
        db.add_all([c1, c2])
        await db.flush()
        p2 = PracticeProblem(
            id=uuid.uuid4(),
            course_id=c2.id,
            question="Other course Q",
            question_type="mc",
            correct_answer="A",
        )
        db.add(p2)
        await db.flush()
        db.add(
            PracticeResult(
                problem_id=p2.id,
                user_id=multi_env.user_a_id,
                user_answer="A",
                is_correct=True,
                answered_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()
        c1_id, c2_id = c1.id, c2.id

    t1 = await multi_env.client.get(
        f"/api/progress/courses/{c1_id}/trends?days=7", headers=multi_env.headers_a
    )
    t2 = await multi_env.client.get(
        f"/api/progress/courses/{c2_id}/trends?days=7", headers=multi_env.headers_a
    )
    assert t1.status_code == 200 and t2.status_code == 200
    assert sum(d["quiz_total"] for d in t1.json()["trend"]) == 0
    assert sum(d["quiz_total"] for d in t2.json()["trend"]) == 1

    bad_days = await multi_env.client.get(
        f"/api/progress/courses/{c1_id}/trends?days=9999", headers=multi_env.headers_a
    )
    assert bad_days.status_code == 422


# ── Wave 1.2.13：分片上传并发安全 + 导入应用前置校验与断点续跑 + 模考宽限期 ──


@pytest.mark.asyncio
async def test_chunked_upload_failure_restores_uploading_and_concurrent_complete(tmp_path, monkeypatch):
    from io import BytesIO
    from services import chunked_upload

    monkeypatch.setattr(chunked_upload.settings, "upload_dir", str(tmp_path / "uploads"))

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        uid = uuid.uuid4()
        async with sf() as db:
            db.add(User(id=uid, email="up@test.local", name="Up"))
            await db.commit()

            sess = await chunked_upload.create_upload_session(
                db, user_id=uid, course_id=None, filename="demo.txt", total_size=5
            )
            sid = uuid.UUID(sess["session_id"])
            up = UploadFile(filename="part0", file=BytesIO(b"hello"))
            await chunked_upload.save_upload_chunk(
                db, user_id=uid, session_id=sid, chunk_index=0, file=up
            )

            # 首次校验 SHA256 失败：应清理孤儿文件、恢复 status='uploading' 且保留分片
            with pytest.raises(ValidationError):
                await chunked_upload.complete_upload_session(
                    db, user_id=uid, session_id=sid, expected_sha256="0" * 64
                )

            row = await db.get(GeneratedAsset, sid)
            assert row.content["status"] == "uploading"
            assert chunked_upload._chunk_dir(sid).exists()

            # 重试成功，并发二次调用被串行拦截
            async def _complete_once():
                async with sf() as s:
                    return await chunked_upload.complete_upload_session(
                        s, user_id=uid, session_id=sid
                    )

            results = await asyncio.gather(_complete_once(), _complete_once(), return_exceptions=True)
            ok_results = [r for r in results if isinstance(r, dict)]
            err_results = [r for r in results if isinstance(r, ValidationError)]
            assert len(ok_results) == 1
            assert len(err_results) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_unified_import_apply_prevalidates_and_reuses_checkpoint(monkeypatch):
    from services.import_center import pipeline

    monkeypatch.setattr(
        dependency,
        "settings",
        SimpleNamespace(deployment_mode="multi_user", auth_enabled=True),
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        uid = uuid.uuid4()
        jid = uuid.uuid4()
        async with sf() as db:
            user = User(id=uid, email="imp@test.local", name="Learner", role="learner")
            db.add(user)
            db.add(
                GeneratedAsset(
                    id=jid,
                    user_id=uid,
                    course_id=None,
                    asset_type=pipeline.UNIFIED_IMPORT_ASSET_TYPE,
                    title="Import Job",
                    content={
                        "status": "ready_for_review",
                        "options": {"import_mode": "bank"},
                        "candidate_problems": [
                            {
                                "question": "1+1=?",
                                "question_type": "mc",
                                "options": {"A": "1", "B": "2"},
                                "correct_answer": "B",
                            }
                        ],
                        "candidate_flashcards": [],
                        "resolved_sources": [{"filename": "sample.txt"}],
                    },
                )
            )
            await db.commit()

            # 1. 普通用户请求 guest_public 必须在首个 commit 前即被 403 拦截，且不会产生半落库题目集
            with pytest.raises(PermissionDeniedError):
                await pipeline.apply_unified_import_job(
                    db,
                    user_id=uid,
                    job_id=jid,
                    target_mode="new_set",
                    new_set_title="Forbidden Guest Set",
                    new_set_visibility="guest_public",
                    user=user,
                )
            ps_count = len((await db.execute(select(ProblemSet))).scalars().all())
            assert ps_count == 0
            row = await db.get(GeneratedAsset, jid)
            assert row.content["status"] == "ready_for_review"

            # 2. 模拟阶段 2（import_practice_problems）首次抛错，校验已创建题目集被写入 apply_checkpoint 且重试复用同一题集
            real_import = pipeline.import_practice_problems
            call_count = {"n": 0}

            async def _flaky_import(*args, **kwargs):
                call_count["n"] += 1
                if call_count["n"] == 1:
                    raise RuntimeError("transient stage 2 failure")
                return await real_import(*args, **kwargs)

            monkeypatch.setattr(pipeline, "import_practice_problems", _flaky_import)

            with pytest.raises(RuntimeError, match="transient stage 2 failure"):
                await pipeline.apply_unified_import_job(
                    db,
                    user_id=uid,
                    job_id=jid,
                    target_mode="new_set",
                    new_set_title="Checkpoint Set",
                    new_set_visibility="private",
                    user=user,
                )

            all_sets_after_fail = (await db.execute(select(ProblemSet))).scalars().all()
            assert len(all_sets_after_fail) == 1
            first_set_id = all_sets_after_fail[0].id
            row_after_fail = await db.get(GeneratedAsset, jid)
            assert row_after_fail.content["status"] == "ready_for_review"
            assert row_after_fail.content["apply_checkpoint"]["created_problem_set_id"] == str(first_set_id)

            # 重试应直接复用 first_set_id，绝不新建第 2 个孤儿题集
            applied = await pipeline.apply_unified_import_job(
                db,
                user_id=uid,
                job_id=jid,
                target_mode="new_set",
                new_set_title="Checkpoint Set",
                new_set_visibility="private",
                user=user,
            )
            assert applied["status"] == "applied"
            all_sets_after_retry = (await db.execute(select(ProblemSet))).scalars().all()
            assert len(all_sets_after_retry) == 1
            assert all_sets_after_retry[0].id == first_set_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_exam_submit_beyond_grace_abandons_and_guest_timed_out_uses_expires_at():
    from services.practice.exam_service import (
        EXAM_GRACE_SECONDS,
        grade_guest_exam_from_paper,
        submit_exam_round,
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        uid, cid, pid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        now = datetime.now(timezone.utc)
        async with sf() as db:
            db.add(User(id=uid, email="ex@test.local", name="Exam"))
            db.add(Course(id=cid, user_id=uid, name="ExamC"))
            await db.flush()
            prob = PracticeProblem(
                id=pid,
                course_id=cid,
                question="1+1=?",
                question_type="mc",
                options={"A": "2", "B": "3"},
                correct_answer="A",
            )
            expired_round = QuizRound(
                id=uuid.uuid4(),
                user_id=uid,
                course_id=cid,
                kind="exam",
                status="in_progress",
                created_at=now - timedelta(hours=2),
                expires_at=now - timedelta(seconds=EXAM_GRACE_SECONDS + 20),
            )
            paper = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=uid,
                course_id=cid,
                asset_type="exam_paper",
                title="Guest Paper",
                content={
                    "duration_minutes": 10,
                    "sections": [
                        {
                            "id": "sec-1",
                            "title": "Choice",
                            "question_type": "mc",
                            "points_per_question": 10,
                            "problem_ids": [str(pid)],
                        }
                    ],
                },
            )
            db.add_all([prob, expired_round, paper])
            await db.flush()
            db.add(QuizRoundItem(id=uuid.uuid4(), round_id=expired_round.id, problem_id=pid, order_index=0))
            await db.commit()

            # 超过宽限期交卷必须落库 abandoned 并抛 409
            with pytest.raises(ConflictError):
                await submit_exam_round(db, user_id=uid, round_id=expired_round.id, answers=[])

            fresh_round = await db.get(QuizRound, expired_round.id)
            assert fresh_round.status == "abandoned"

            # 访客在 expires_at 之后（但在宽限期内，如超出 30s）交卷：timed_out 必须为 True
            guest_rep = await grade_guest_exam_from_paper(
                db,
                paper=paper,
                answers=[{"problem_id": pid, "user_answer": "A"}],
                started_at=now - timedelta(minutes=10, seconds=30),
                duration_minutes=10,
            )
            assert guest_rep["timed_out"] is True
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_exam_default_difficulty_is_l2_and_goal_delete_and_zh_greeting(tmp_path):
    """回归：模考 NULL 难度默认归 L2、目标支持归属校验删除、中文欢迎语反映真实待复习错题。"""
    from models.course import Course
    from models.generated_asset import GeneratedAsset
    from models.ingestion import WrongAnswer
    from models.practice import PracticeProblem
    from models.study_goal import StudyGoal
    from models.user import User
    from routers.chat import get_greeting
    from routers.goals import delete_goal
    from services.practice.exam_service import grade_guest_exam_from_paper

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db:
            uid = uuid.uuid4()
            other_uid = uuid.uuid4()
            cid = uuid.uuid4()
            pid = uuid.uuid4()
            now = datetime.now(timezone.utc)
            user = User(id=uid, name="QA Owner")
            other = User(id=other_uid, name="Other User")
            course = Course(id=cid, user_id=uid, name="Python 基础")
            prob = PracticeProblem(
                id=pid,
                course_id=cid,
                question_type="mc",
                question="1+1=?",
                options={"A": "2", "B": "3"},
                correct_answer="A",
                difficulty_layer=None,  # NULL 默认按 L2 统计（与题库一致）
                order_index=0,
            )
            paper = GeneratedAsset(
                id=uuid.uuid4(),
                user_id=uid,
                course_id=cid,
                asset_type="exam_paper",
                title="Default L2 Paper",
                content={
                    "duration_minutes": 10,
                    "sections": [
                        {
                            "id": "sec-1",
                            "title": "Choice",
                            "question_type": "mc",
                            "points_per_question": 2,
                            "problem_ids": [str(pid)],
                        }
                    ],
                },
            )
            wa = WrongAnswer(
                id=uuid.uuid4(),
                user_id=uid,
                course_id=cid,
                problem_id=pid,
                user_answer="B",
                correct_answer="A",
                mastered=False,
            )
            goal = StudyGoal(
                id=uuid.uuid4(),
                user_id=uid,
                course_id=cid,
                title="完成第一章",
                objective="掌握基础语法",
                status="active",
            )
            db.add_all([user, other, course, prob, paper, wa, goal])
            await db.commit()

            # 1. 模考报告 NULL 难度归类为 L2（key="2"）而非 L1
            rep = await grade_guest_exam_from_paper(
                db,
                paper=paper,
                answers=[{"problem_id": pid, "user_answer": "A"}],
                started_at=now - timedelta(minutes=1),
                duration_minutes=10,
            )
            assert [b["key"] for b in rep["by_difficulty"]] == ["2"]

            # 2. 中文欢迎语按 lang=zh 返回中文，并如实反映未掌握错题，不误报「暂无待复习」
            greet = await get_greeting(course_id=cid, lang="zh", db=db, user=user)
            assert "欢迎回到 **Python 基础**" in greet["greeting"]
            assert "待复习" in greet["greeting"]
            assert "caught up" not in greet["greeting"]

            # 3. 删除目标严格校验 user_id：跨用户 404，本人删除成功
            with pytest.raises(NotFoundError):
                await delete_goal(goal.id, user=other, db=db)
            await delete_goal(goal.id, user=user, db=db)
            assert await db.get(StudyGoal, goal.id) is None
    finally:
        await engine.dispose()
