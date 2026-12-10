"""v0.8.3 测试：填空/简答语义等价判分（精确快速路径 + LLM 语义层 + Mock 降级）与文件分类防误判。"""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from libs.exceptions import AppError
from models.course import Course
from models.practice import PracticeProblem
from models.user import User
from routers import quiz as quiz_router
from services.auth.dependency import get_current_user
from services.ingestion.classification import classify_by_filename
from services.llm.providers.mock_client import MockLLMClient


class _CountingSemanticLLM:
    provider_name = "deepseek"

    def __init__(self, verdict: bool = True) -> None:
        self.calls = 0
        self.verdict = verdict

    async def chat(self, _sys: str, _user: str, images=None):
        self.calls += 1
        return json.dumps({"is_correct": self.verdict, "feedback": "语义等价"}), {
            "input_tokens": 20,
            "output_tokens": 10,
        }


@pytest_asyncio.fixture
async def grading_env():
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
        user = User(id=uuid.uuid4(), name="Student", email="s@example.com")
        seed_db.add(user)
        course = Course(id=uuid.uuid4(), user_id=user.id, name="C语言")
        seed_db.add(course)
        p_fill = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            question_type="fill_blank",
            question="用 while 语句构成循环时，只有在表达式为 _____ 时才结束循环。",
            correct_answer="假（或 0）",
            explanation="while 条件为假（即 0）时退出循环。",
            source="imported",
        )
        p_num = PracticeProblem(
            id=uuid.uuid4(),
            course_id=course.id,
            question_type="short_answer",
            question="计算 2 + 3 的值。",
            correct_answer="5",
            explanation="2 + 3 = 5。",
            problem_metadata={"answer_type": "number"},
        )
        seed_db.add_all([p_fill, p_num])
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
        yield {"client": client, "p_fill": p_fill, "p_num": p_num}

    await engine.dispose()


@pytest.mark.asyncio
async def test_fill_blank_exact_fast_path_and_semantic_llm_path(grading_env, monkeypatch):
    client: AsyncClient = grading_env["client"]
    p_fill = grading_env["p_fill"]
    p_num = grading_env["p_num"]

    stub = _CountingSemanticLLM(verdict=True)
    monkeypatch.setattr("services.diagnosis.text_grader.get_llm_client", lambda: stub)

    # 1. 精确匹配快速路径：0 次 LLM 调用直接判对
    r_exact = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p_fill.id), "user_answer": "假（或 0）"},
    )
    assert r_exact.status_code == 200
    assert r_exact.json()["is_correct"] is True
    assert stub.calls == 0

    # 2. 语义等价作答（填 "0"）：触发 1 次语义判分并判对
    r_sem = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p_fill.id), "user_answer": "0"},
    )
    assert r_sem.status_code == 200
    assert r_sem.json()["is_correct"] is True
    assert stub.calls == 1

    # 3. 纯数值题（answer_type="number"）：不走语义 LLM，严格数值比对
    async def _fake_classify(**_kwargs):
        return {"category": "computational", "detail": "mocked"}

    monkeypatch.setattr("services.diagnosis.classifier.classify_error", _fake_classify)
    r_num = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p_num.id), "user_answer": "6"},
    )
    assert r_num.status_code == 200
    assert r_num.json()["is_correct"] is False
    assert stub.calls == 1


@pytest.mark.asyncio
async def test_semantic_grader_degrades_gracefully_with_mock_llm(grading_env, monkeypatch):
    client: AsyncClient = grading_env["client"]
    p_fill = grading_env["p_fill"]

    monkeypatch.setattr("services.diagnosis.text_grader.get_llm_client", lambda: MockLLMClient())
    async def _fake_classify(**_kwargs):
        return {"category": "conceptual", "detail": "mocked"}
    monkeypatch.setattr("services.diagnosis.classifier.classify_error", _fake_classify)

    res = await client.post(
        "/api/quiz/submit",
        json={"problem_id": str(p_fill.id), "user_answer": "0"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["is_correct"] is False
    assert "semantic_grading_unavailable" in body["warnings"]


def test_classify_by_filename_does_not_misclassify_test_notes_as_exam_schedule():
    assert classify_by_filename("test_notes.md") == "notes"
    assert classify_by_filename("c_test.md") is None
    assert classify_by_filename("final_exam_2024.pdf") == "exam_schedule"
    assert classify_by_filename("midterm_review.pdf") == "exam_schedule"
