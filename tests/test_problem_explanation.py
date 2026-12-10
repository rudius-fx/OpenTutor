"""阶段 2A 后端测试：每题一次持久化解析（Cache-Once Explanation）与 Mock/异常降级防护。"""

from __future__ import annotations

import uuid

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
from models.course import Course
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from models.user import User
from routers import quiz as quiz_router
from services.auth.dependency import get_current_user
from services.llm.providers.mock_client import MockLLMClient


class _CountingFakeLLM:
    provider_name = "deepseek"

    def __init__(self, reply: str = "因为 0/0 型未定式满足洛必达法则前提条件，上下分别求导可得极限。") -> None:
        self.calls = 0
        self.reply = reply

    async def chat(self, _system: str, _user: str, images=None):
        self.calls += 1
        return self.reply, {"input_tokens": 10, "output_tokens": 20}


class _FailingFakeLLM:
    provider_name = "deepseek"

    async def chat(self, _system: str, _user: str, images=None):
        raise TimeoutError("simulated timeout")


@pytest_asyncio.fixture
async def explanation_env():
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
        user = User(id=uuid.uuid4(), name="Tester", email="tester@example.com")
        seed_db.add(user)
        course = Course(id=uuid.uuid4(), user_id=user.id, name="微积分")
        seed_db.add(course)
        prob_no_expl = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            question_type="mc",
            question="当 x→0 时，lim (sin x / x) 等于多少？",
            options={"A": "0", "B": "1", "C": "∞", "D": "-1"},
            correct_answer="B",
            explanation=None,
            source="imported",
            source_owner="user",
            locked=True,
        )
        prob_with_expl = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            question_type="tf",
            question="可导必连续。",
            correct_answer="True",
            explanation="这是自带的原题解析。",
            source="imported",
            source_owner="user",
            locked=True,
            problem_metadata={"explanation_source": "provided"},
        )
        seed_db.add_all([prob_no_expl, prob_with_expl])
        await seed_db.commit()

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    app.include_router(quiz_router.router, prefix="/api/quiz")

    async def _override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "factory": factory,
            "prob_no_expl": prob_no_expl,
            "prob_with_expl": prob_with_expl,
        }

    await engine.dispose()


@pytest.mark.asyncio
async def test_submit_generates_explanation_once_and_caches_forever(explanation_env, monkeypatch):
    client: AsyncClient = explanation_env["client"]
    factory = explanation_env["factory"]
    prob = explanation_env["prob_no_expl"]

    fake_llm = _CountingFakeLLM()
    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: fake_llm)
    async def _fake_classify_error(**_kwargs):
        return {"category": "conceptual", "detail": "mocked"}
    monkeypatch.setattr("services.diagnosis.classifier.classify_error", _fake_classify_error)

    # 第 1 次作答（答错）：自动生成一次解析并同步写回 PracticeProblem / PracticeResult / WrongAnswer
    r1 = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob.id), "user_answer": "A"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["is_correct"] is False
    assert d1["explanation"] == fake_llm.reply
    assert d1["explanation_cached"] is False
    assert fake_llm.calls == 1

    async with factory() as db:
        refreshed = await db.get(PracticeProblem, prob.id)
        assert refreshed.explanation == fake_llm.reply
        assert (refreshed.problem_metadata or {}).get("explanation_source") == "ai_cached"

        pr = (await db.execute(select(PracticeResult).where(PracticeResult.problem_id == prob.id))).scalar_one()
        assert pr.ai_explanation == fake_llm.reply
        wa = (await db.execute(select(WrongAnswer).where(WrongAnswer.problem_id == prob.id))).scalar_one()
        assert wa.explanation == fake_llm.reply

    # 第 2 次作答（答对）：直接复用持久化缓存，LLM 不再被调用
    r2 = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob.id), "user_answer": "B"},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["is_correct"] is True
    assert d2["explanation"] == fake_llm.reply
    assert d2["explanation_cached"] is True
    assert fake_llm.calls == 1

    # 按需端点（force=False）同样命中缓存不调 LLM
    r3 = await client.post(f"/api/quiz/problems/{prob.id}/explanation", json={"force": False})
    assert r3.status_code == 200
    assert r3.json()["cached"] is True
    assert r3.json()["source"] == "ai_cached"
    assert fake_llm.calls == 1


@pytest.mark.asyncio
async def test_mock_llm_never_pollutes_cached_explanation(explanation_env, monkeypatch):
    client: AsyncClient = explanation_env["client"]
    factory = explanation_env["factory"]
    prob_no = explanation_env["prob_no_expl"]
    prob_yes = explanation_env["prob_with_expl"]

    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: MockLLMClient())

    # 1. submit 遇到 MockLLMClient：正常返回判分结果，不写入废话解析，只记录 warning
    r_sub = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob_no.id), "user_answer": "B"},
    )
    assert r_sub.status_code == 200
    body = r_sub.json()
    assert body["is_correct"] is True
    assert body["explanation"] is None
    assert "explanation_generation_failed" in body["warnings"]

    async with factory() as db:
        refreshed = await db.get(PracticeProblem, prob_no.id)
        assert refreshed.explanation is None

    # 2. 按需端点在无缓存 + Mock 时返回 503
    r_gen = await client.post(f"/api/quiz/problems/{prob_no.id}/explanation", json={})
    assert r_gen.status_code == 503

    # 3. 已有缓存的题目即使 LLM 为 Mock 也能直接返回缓存（不强检 LLM）
    r_cached = await client.post(f"/api/quiz/problems/{prob_yes.id}/explanation", json={"force": False})
    assert r_cached.status_code == 200
    assert r_cached.json()["cached"] is True
    assert r_cached.json()["explanation"] == "这是自带的原题解析。"


@pytest.mark.asyncio
async def test_llm_timeout_does_not_block_submit_and_clearing_explanation_resets_source(explanation_env, monkeypatch):
    client: AsyncClient = explanation_env["client"]
    factory = explanation_env["factory"]
    prob_no = explanation_env["prob_no_expl"]
    prob_yes = explanation_env["prob_with_expl"]

    monkeypatch.setattr("services.practice.explanation_service.get_llm_client", lambda: _FailingFakeLLM())

    r_sub = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(prob_no.id), "user_answer": "B"},
    )
    assert r_sub.status_code == 200
    assert r_sub.json()["is_correct"] is True
    assert "explanation_generation_failed" in r_sub.json()["warnings"]

    # 编辑清空解析时必须移除 explanation_source，防止空解析仍标 provided
    r_patch = await client.patch(
        f"/api/quiz/problems/{prob_yes.id}",
        json={"explanation": "   "},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["has_explanation"] is False

    async with factory() as db:
        refreshed = await db.get(PracticeProblem, prob_yes.id)
        assert refreshed.explanation is None
        assert "explanation_source" not in (refreshed.problem_metadata or {})
