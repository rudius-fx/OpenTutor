"""v0.23.0 P2 评分模型、结构化 Rubric 判分、计算题与 SQLite 升级回归测试。"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import Base, get_db
from libs.exceptions import LLMUnavailableError
from main import app
from models.course import Course
from models.practice import PracticeProblem, PracticeResult
from routers import auth as auth_routes
from schemas.exam_paper import ALLOWED_EXAM_QUESTION_TYPES
from services.auth import dependency, jwt as token_service
from services.diagnosis.structured_grader import (
    STRUCTURED_PASS_THRESHOLD,
    grade_structured_answer,
)
from services.migrations import inspect_database_migrations
from services.practice.annotation import VALID_QUESTION_TYPES
from services.practice.grading import grade_problem_answer
from services.practice.importer import _QUESTION_TYPE_ALIASES
from services.practice.question_types import (
    get_question_type_spec,
    is_auto_gradable_problem,
)
from services.sqlite_migrations import REVISION, current_revision, upgrade_sqlite

SECRET = "opentutor-structured-grading-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "p2_owner@example.com"
OWNER_PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'structured_grading.db'}",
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


def _fake_problem(
    question_type: str,
    *,
    question: str = "求函数导数",
    correct_answer: str | None = "42",
    explanation: str | None = "代入公式可得 42",
    options: dict[str, str] | None = None,
    is_archived: bool = False,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        question_type=question_type,
        question=question,
        correct_answer=correct_answer,
        explanation=explanation,
        options=options,
        problem_metadata=None,
        is_archived=is_archived,
    )


class _RecordingLLMClient:
    """记录温度参数并返回 (text, usage) 元组的测试客户端。"""

    def __init__(self, payload: str | Exception):
        self.payload = payload
        self.calls: list[dict] = []

    async def chat(
        self, system_prompt: str, user_message: str, *, temperature: float | None = None
    ) -> tuple[str, dict]:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_message": user_message,
                "temperature": temperature,
            }
        )
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload, {"input_tokens": 10, "output_tokens": 20}


class _LegacyNoTempClient:
    """不接收 temperature 参数的旧式测试替身。"""

    def __init__(self, payload: str):
        self.payload = payload
        self.called = False

    async def chat(self, system_prompt: str, user_message: str) -> tuple[str, dict]:
        self.called = True
        return self.payload, {}


def test_calculation_type_registration_and_importer_mapping():
    # calculation / calc 已合并注册为 short_answer 别名，仍保留全链路导入映射与自动/自评判分能力
    spec = get_question_type_spec("calc")
    assert spec.canonical == "short_answer"
    assert spec.supports_auto_grading is True
    assert "short_answer" in ALLOWED_EXAM_QUESTION_TYPES
    assert "short_answer" in VALID_QUESTION_TYPES

    assert _QUESTION_TYPE_ALIASES["calculation"] == "short_answer"
    assert _QUESTION_TYPE_ALIASES["calc"] == "short_answer"
    assert _QUESTION_TYPE_ALIASES["计算"] == "short_answer"
    assert _QUESTION_TYPE_ALIASES["计算题"] == "short_answer"

    prob = _fake_problem("calculation", correct_answer="12.5")
    assert is_auto_gradable_problem(prob, allow_llm=True) is True
    assert is_auto_gradable_problem(prob, allow_llm=False) is True


@pytest.mark.asyncio
async def test_calculation_numeric_fast_path_skips_llm():
    prob = _fake_problem("calculation", question="计算 2.5 * 4", correct_answer="10")
    prob.problem_metadata = {"answer_type": "number"}
    out_hit = await grade_problem_answer(prob, "10.00", allow_llm=False)
    assert out_hit.is_correct is True
    assert out_hit.result_score == 1.0
    assert out_hit.quality_score == 1.0
    assert out_hit.judge_mode == "deterministic"
    assert out_hit.judge_points is None


@pytest.mark.asyncio
async def test_structured_grader_temperature_zero_and_hit_ratio_convergence():
    # 4/5 命中（0.8 >= 0.8），即使 LLM 错写 is_correct=False，也应由 hit_ratio 确定性收敛为 True
    payload = json.dumps(
        {
            "is_correct": False,
            "points": [
                {"id": "p1", "label": "公式正确", "hit": True, "note": "写出了主公式"},
                {"id": "p2", "label": "边界条件", "hit": True, "note": ""},
                {"id": "p3", "label": "代入步骤", "hit": True, "note": ""},
                {"id": "p4", "label": "单位换算", "hit": True, "note": ""},
                {"id": "p5", "label": "结果化简", "hit": False, "note": "未约分"},
            ],
            "quality_score": 0.85,
            "feedback": "主要步骤正确，最后一步未化简。",
        },
        ensure_ascii=False,
    )
    client = _RecordingLLMClient(payload)
    verdict = await grade_structured_answer(
        question="求解某计算题",
        reference_answer="1/2",
        user_answer="2/4",
        question_type="calculation",
        client=client,
    )
    assert len(client.calls) == 1
    assert client.calls[0]["temperature"] == 0.0
    assert verdict["result_score"] == pytest.approx(0.8)
    assert verdict["result_score"] >= STRUCTURED_PASS_THRESHOLD
    assert verdict["is_correct"] is True
    assert verdict["quality_score"] == pytest.approx(0.85)
    assert verdict["judge_mode"] == "rubric_llm"
    assert verdict["judge_points"] is not None
    assert len(verdict["judge_points"]) == 5
    assert verdict["judge_points"][4]["hit"] is False


@pytest.mark.asyncio
async def test_structured_grader_below_threshold_fails_even_if_llm_says_true():
    # 3/5 命中（0.6 < 0.8），即使 LLM 错写 is_correct=True，也必须收敛为 False
    payload = json.dumps(
        {
            "is_correct": True,
            "points": [
                {"id": "p1", "label": "要点1", "hit": True},
                {"id": "p2", "label": "要点2", "hit": True},
                {"id": "p3", "label": "要点3", "hit": True},
                {"id": "p4", "label": "要点4", "hit": False},
                {"id": "p5", "label": "要点5", "hit": False},
            ],
            "quality_score": 0.6,
            "feedback": "漏掉两个关键步骤。",
        },
        ensure_ascii=False,
    )
    client = _RecordingLLMClient(payload)
    verdict = await grade_structured_answer(
        question="简述 TCP 三次握手",
        reference_answer="SYN, SYN-ACK, ACK...",
        user_answer="发了 SYN 和 ACK",
        question_type="short_answer",
        client=client,
    )
    assert verdict["result_score"] == pytest.approx(0.6)
    assert verdict["is_correct"] is False
    assert verdict["judge_mode"] == "rubric_llm"


@pytest.mark.asyncio
async def test_structured_grader_legacy_json_and_unavailable_fallback(monkeypatch):
    legacy_client = _LegacyNoTempClient('{"is_correct": true, "feedback": "语义等价"}')
    verdict = await grade_structured_answer(
        question="什么是栈？",
        reference_answer="后进先出",
        user_answer="LIFO 结构",
        question_type="short_answer",
        client=legacy_client,
    )
    assert legacy_client.called is True
    assert verdict["is_correct"] is True
    assert verdict["result_score"] == 1.0
    assert verdict["judge_mode"] == "semantic_llm"
    assert verdict["judge_points"] is None

    # 当 LLM 不可用时，解答题通过统一判分器优雅降级至 manual 自评并附带 structured_grading_unavailable 警告
    unavailable_client = _RecordingLLMClient(LLMUnavailableError("offline"))
    monkeypatch.setattr(
        "services.diagnosis.structured_grader.get_llm_client",
        lambda: unavailable_client,
    )
    prob = _fake_problem("short_answer", question="什么是栈？", correct_answer="后进先出")
    fallback = await grade_problem_answer(prob, "一种数据结构", allow_llm=True)
    assert fallback.is_correct is False
    assert fallback.result_score == 0.0
    assert fallback.judge_mode == "manual"
    assert "structured_grading_unavailable" in fallback.warnings


@pytest.mark.asyncio
async def test_quiz_submit_persists_scoring_columns_and_returns_judge_points(api, monkeypatch):
    # 注册登录获取鉴权头
    reg = await api.client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD, "name": "P2 Owner"},
    )
    assert reg.status_code == 201, reg.text
    login = await api.client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = await api.client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    user_id = uuid.UUID(me.json()["id"])

    async with api.factory() as db:
        course = Course(user_id=user_id, name="微积分")
        db.add(course)
        await db.flush()

        problem = PracticeProblem(
            course_id=course.id,
            question_type="calculation",
            question="求 x^2 在 x=3 处的导数，并写出过程。",
            correct_answer="f'(x)=2x，代入 x=3 得 6",
            explanation="由幂函数求导法则得 f'(x)=2x，故 f'(3)=6。",
            order_index=1,
            difficulty_layer=2,
        )
        db.add(problem)
        await db.commit()
        problem_id = problem.id

    payload = json.dumps(
        {
            "is_correct": True,
            "points": [
                {"id": "p1", "label": "求导公式正确", "hit": True, "note": "f'(x)=2x"},
                {"id": "p2", "label": "代入求值正确", "hit": True, "note": "6"},
            ],
            "quality_score": 0.95,
            "feedback": "过程清晰且结果正确。",
        },
        ensure_ascii=False,
    )
    fake_client = _RecordingLLMClient(payload)
    monkeypatch.setattr(
        "services.diagnosis.structured_grader.get_llm_client",
        lambda: fake_client,
    )

    resp = await api.client.post(
        "/api/quiz/submit",
        headers=headers,
        json={
            "problem_id": str(problem_id),
            "user_answer": "先求导得 f'(x)=2x，再代入 x=3 得 6",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_correct"] is True
    assert data["result_score"] == pytest.approx(1.0)
    assert data["quality_score"] == pytest.approx(0.95)
    assert data["judge_mode"] == "rubric_llm"
    assert len(data["judge_points"]) == 2
    assert data["judge_points"][0]["id"] == "p1"
    assert data["judge_points"][0]["hit"] is True

    async with api.factory() as db:
        saved = (
            await db.execute(
                select(PracticeResult).where(PracticeResult.problem_id == problem_id)
            )
        ).scalar_one()
        assert saved.result_score == pytest.approx(1.0)
        assert saved.quality_score == pytest.approx(0.95)
        assert saved.judge_mode == "rubric_llm"
        assert isinstance(saved.judge_points, list)
        assert len(saved.judge_points) == 2


@pytest.mark.asyncio
async def test_sqlite_upgrade_from_20261217_02_adds_scoring_columns_and_preserves_rows(tmp_path):
    db_path = tmp_path / "pre_v0230.db"
    sync_engine = sa.create_engine(f"sqlite:///{db_path}")
    user_id = str(uuid.uuid4())
    course_id = str(uuid.uuid4())
    problem_id = str(uuid.uuid4())
    result_id = str(uuid.uuid4())

    with sync_engine.begin() as conn:
        Base.metadata.create_all(conn)
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"
        )
        conn.exec_driver_sql("DELETE FROM alembic_version")
        conn.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) VALUES ('sqlite_20261217_02')"
        )
        conn.exec_driver_sql("ALTER TABLE practice_results DROP COLUMN result_score")
        conn.exec_driver_sql("ALTER TABLE practice_results DROP COLUMN quality_score")
        conn.exec_driver_sql("ALTER TABLE practice_results DROP COLUMN judge_points")
        conn.exec_driver_sql("ALTER TABLE practice_results DROP COLUMN judge_mode")
        conn.execute(
            Base.metadata.tables["users"].insert().values(id=user_id, name="Legacy User")
        )
        conn.execute(
            Base.metadata.tables["courses"].insert().values(
                id=course_id, user_id=user_id, name="Legacy Course"
            )
        )
        conn.execute(
            Base.metadata.tables["practice_problems"].insert().values(
                id=problem_id,
                course_id=course_id,
                question_type="mc",
                question="1+1=?",
                correct_answer="A",
                order_index=1,
            )
        )
        conn.exec_driver_sql(
            "INSERT INTO practice_results (id, problem_id, user_id, user_answer, is_correct) "
            "VALUES (:id, :pid, :uid, 'A', 1)",
            {"id": result_id, "pid": problem_id, "uid": user_id},
        )
    sync_engine.dispose()

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with async_engine.connect() as conn:
            before = await conn.run_sync(inspect_database_migrations)
            assert before.migration_required is True

        await upgrade_sqlite(async_engine)

        async with async_engine.connect() as conn:
            after = await conn.run_sync(inspect_database_migrations)
            assert after.schema_ready is True
            assert await conn.run_sync(current_revision) == REVISION
            cols = {
                row[1]
                for row in (await conn.exec_driver_sql("PRAGMA table_info(practice_results)")).all()
            }
            assert {"result_score", "quality_score", "judge_points", "judge_mode"}.issubset(cols)
            row = (
                await conn.exec_driver_sql(
                    "SELECT user_answer, is_correct, result_score, quality_score, judge_points, judge_mode "
                    "FROM practice_results WHERE id = :id",
                    {"id": result_id},
                )
            ).one()
            assert row[0] == "A"
            assert row[1] == 1
            assert row[2] is None
            assert row[3] is None
            assert row[4] is None
            assert row[5] is None
    finally:
        await async_engine.dispose()
