"""v0.25.0 P7 掌握度口径（无证据写 null 不写 0）与出题硬约束/CourseContentTree 自检后端测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from main import app
from models.content import CourseContentTree
from models.course import Course
from models.practice import PracticeProblem
from models.progress import LearningProgress
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.parser import quiz as quiz_parser
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-p7-mastery-quiz-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "p7_owner@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'p7_test.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="single_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory)
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _register_owner(client: AsyncClient) -> tuple[uuid.UUID, dict[str, str]]:
    reg = await client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "name": "P7 Owner"},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    return uuid.UUID(me.json()["id"]), headers


@pytest.mark.asyncio
async def test_d11_no_evidence_returns_null_not_zero_across_progress_endpoints(api):
    user_id, headers = await _register_owner(api.client)

    # 0 门课时 overview 的 average_mastery 为 None
    ov0 = await api.client.get("/api/progress/overview", headers=headers)
    assert ov0.status_code == 200
    assert ov0.json()["average_mastery"] is None

    async with api.factory() as db:
        course = Course(user_id=user_id, name="高等数学")
        db.add(course)
        await db.flush()
        # 插入一条无任何学习/作答证据的空行，不应拉低或伪造 0% 掌握度
        db.add(
            LearningProgress(
                user_id=user_id,
                course_id=course.id,
                mastery_score=0.0,
                quiz_attempts=0,
                quiz_correct=0,
                time_spent_minutes=0,
            )
        )
        await db.commit()
        course_id = course.id

    cp = await api.client.get(f"/api/progress/courses/{course_id}", headers=headers)
    assert cp.status_code == 200
    assert cp.json()["average_mastery"] is None

    ov = await api.client.get("/api/progress/overview", headers=headers)
    assert ov.status_code == 200
    assert ov.json()["average_mastery"] is None
    assert ov.json()["course_summaries"][0]["average_mastery"] is None

    tr = await api.client.get(f"/api/progress/courses/{course_id}/trends", headers=headers)
    assert tr.status_code == 200
    assert tr.json()["current_mastery"] is None

    wk = await api.client.get("/api/progress/weekly-report", headers=headers)
    assert wk.status_code == 200
    wk_data = wk.json()
    assert wk_data["mastery_avg"] is None
    assert wk_data["this_week"]["accuracy"] is None
    assert wk_data["last_week"]["accuracy"] is None
    assert wk_data["deltas"]["accuracy"] is None

    # 写入真实作答证据后，各端点应返回正常浮点掌握度
    async with api.factory() as db:
        lp = (
            await db.execute(
                select(LearningProgress).where(LearningProgress.course_id == course_id)
            )
        ).scalar_one()
        lp.quiz_attempts = 4
        lp.quiz_correct = 3
        lp.mastery_score = 0.75
        await db.commit()

    cp2 = await api.client.get(f"/api/progress/courses/{course_id}", headers=headers)
    assert cp2.json()["average_mastery"] == pytest.approx(0.75)

    ov2 = await api.client.get("/api/progress/overview", headers=headers)
    assert ov2.json()["average_mastery"] == pytest.approx(0.75)
    assert ov2.json()["course_summaries"][0]["average_mastery"] == pytest.approx(0.75)

    tr2 = await api.client.get(f"/api/progress/courses/{course_id}/trends", headers=headers)
    assert tr2.json()["current_mastery"] == pytest.approx(75.0)

    wk2 = await api.client.get("/api/progress/weekly-report", headers=headers)
    assert wk2.json()["mastery_avg"] == pytest.approx(75.0)


@pytest.mark.asyncio
async def test_m7_extraction_prompt_constraints_and_temperature_zero(monkeypatch):
    # 1. 验证硬约束与 short_answer（合并原 calculation）已注入 EXTRACTION_PROMPT
    assert "short_answer" in quiz_parser.QUESTION_TYPES
    assert "Strict in-scope constraint" in quiz_parser.EXTRACTION_PROMPT
    assert "Coverage self-check" in quiz_parser.EXTRACTION_PROMPT
    assert "Anti-parroting" in quiz_parser.EXTRACTION_PROMPT

    # 2. 验证 extract_questions 与 generate_concept_questions 均透传 temperature=0.0
    calls: list[dict] = []

    class _RecordingClient:
        async def chat(self, system_prompt: str, user_message: str, *, temperature: float | None = None):
            calls.append({"temperature": temperature, "sys": system_prompt})
            return json.dumps(
                [
                    {
                        "question_type": "tf",
                        "question": "栈遵循后进先出原则。",
                        "options": None,
                        "correct_answer": "True",
                        "explanation": "栈的基本操作仅在栈顶进行，因此后进先出。",
                        "knowledge_points": ["后进先出"],
                        "difficulty_layer": 1,
                    },
                    {
                        "question_type": "short_answer",
                        "question": "简述队列与栈的核心差异。",
                        "options": None,
                        "correct_answer": "队列先进先出，栈后进先出。",
                        "explanation": "队列在队尾入队、队头出队，栈仅在栈顶操作。",
                        "knowledge_points": ["队列", "栈"],
                        "difficulty_layer": 2,
                    },
                    {
                        "question_type": "mc",
                        "question": "顺序栈满时继续入栈会产生什么现象？",
                        "options": {"A": "上溢", "B": "下溢", "C": "死锁", "D": "内存碎片"},
                        "correct_answer": "A",
                        "explanation": "顺序栈容量固定，满栈入栈发生上溢。",
                        "knowledge_points": ["顺序栈"],
                        "difficulty_layer": 1,
                    },
                ],
                ensure_ascii=False,
            ), {}

    client = _RecordingClient()
    monkeypatch.setattr(quiz_parser, "get_llm_client", lambda *a, **kw: client)

    outcome = await quiz_parser.extract_questions(
        content="栈是一种后进先出（LIFO）的线性表，顺序栈满时入栈会发生上溢；队列先进先出。" * 5,
        title="栈与队列",
        course_id=uuid.uuid4(),
    )
    assert len(outcome.problems) == 3
    assert calls[0]["temperature"] == 0.0

    # 3. 兼容旧式仅实现 extract() 的测试替身
    class _LegacyExtractOnlyClient:
        def __init__(self):
            self.called = False

        async def extract(self, system_prompt: str, user_message: str):
            self.called = True
            return json.dumps(
                [
                    {
                        "question_type": "calculation",
                        "question": "求导数 f(x)=x^2 在 x=3 处的值。",
                        "options": None,
                        "correct_answer": "f'(x)=2x，代入 x=3 得 6",
                        "explanation": "幂函数求导得 2x，代入 3 得 6。",
                        "knowledge_points": ["导数"],
                        "difficulty_layer": 2,
                    }
                ],
                ensure_ascii=False,
            ), {}

    legacy = _LegacyExtractOnlyClient()
    created, _ = await quiz_parser.generate_concept_questions(
        concept_name="导数",
        concept_description="一元函数求导",
        context_excerpt="幂函数求导公式 (x^n)' = n*x^(n-1)",
        course_id=uuid.uuid4(),
        content_node_id=None,
        missing_by_difficulty={"2": 1},
        llm_client=legacy,
        target_question_type="calculation",
    )
    assert legacy.called is True
    assert len(created) == 1
    assert created[0].question_type == "short_answer"


@pytest.mark.asyncio
async def test_m7_save_generated_quiz_runs_course_content_tree_self_check(api):
    user_id, headers = await _register_owner(api.client)

    async with api.factory() as db:
        course = Course(user_id=user_id, name="数据结构")
        db.add(course)
        await db.flush()
        db.add(
            CourseContentTree(
                course_id=course.id,
                title="栈与队列",
                content="栈是后进先出（LIFO）的线性表，支持 push 入栈与 pop 出栈操作。",
                level=1,
                order_index=1,
            )
        )
        await db.commit()
        course_id = course.id

    # 1 道覆盖课程笔记 + 1 道明显超纲（量子纠缠），触发 course_content_self_check 告警
    raw_payload = json.dumps(
        [
            {
                "question_type": "tf",
                "question": "栈支持 push 入栈与 pop 出栈，遵循后进先出。",
                "options": None,
                "correct_answer": "True",
                "explanation": "栈的基本特性即后进先出 LIFO。",
                "knowledge_points": ["后进先出"],
                "difficulty_layer": 1,
            },
            {
                "question_type": "tf",
                "question": "量子纠缠态中测量一个粒子会瞬时坍缩另一个纠缠粒子的波函数。",
                "options": None,
                "correct_answer": "True",
                "explanation": "量子力学中纠缠态测量导致联合波函数坍缩。",
                "knowledge_points": ["量子纠缠"],
                "difficulty_layer": 3,
            },
        ],
        ensure_ascii=False,
    )

    resp = await api.client.post(
        "/api/quiz/save-generated",
        headers=headers,
        json={"course_id": str(course_id), "raw_content": raw_payload, "title": "栈与队列"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["saved"] == 2
    assert any("course_content_self_check" in w for w in data["warnings"])

    async with api.factory() as db:
        problems = (
            await db.execute(select(PracticeProblem).where(PracticeProblem.course_id == course_id))
        ).scalars().all()
        by_kp = {(p.knowledge_points or [""])[0]: p for p in problems}
        assert by_kp["后进先出"].problem_metadata["note_coverage"]["status"] == "covered"
        assert by_kp["量子纠缠"].problem_metadata["note_coverage"]["status"] == "uncovered"

    # 无知识节点课程不误报 course_content_self_check 告警
    async with api.factory() as db:
        empty_course = Course(user_id=user_id, name="空白课程")
        db.add(empty_course)
        await db.commit()
        empty_cid = empty_course.id

    resp_empty = await api.client.post(
        "/api/quiz/save-generated",
        headers=headers,
        json={"course_id": str(empty_cid), "raw_content": raw_payload, "title": "空课测试"},
    )
    assert resp_empty.status_code == 200, resp_empty.text
    assert not any("course_content_self_check" in w for w in resp_empty.json()["warnings"])
