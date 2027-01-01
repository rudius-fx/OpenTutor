"""v0.28.0 架构收敛（P1-1 / P1-2 / P2-1 / P2-2）回归测试。"""

from __future__ import annotations

import io
import uuid
import zipfile
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from database import get_db
from libs.exceptions import ValidationError
from main import app
from models.course import Course
from models.ingestion import WrongAnswer
from models.practice import PracticeProblem, PracticeResult
from models.user import User
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.auth.jwt import create_access_token
from services.practice.attempt_effects import apply_problem_attempt_effects
from services.sqlite_migrations import upgrade_sqlite
from services.upload_utils import (
    extract_docx_text_from_bytes,
    extract_pdf_text_from_bytes,
    read_upload_bounded,
)

SECRET = "opentutor-v0280-arch-consolidation-32b"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0280_arch.db'}",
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
        deployment_mode="multi_user",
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


@pytest.mark.asyncio
async def test_read_upload_bounded_enforces_limit_and_custom_message():
    small = UploadFile(filename="ok.txt", file=io.BytesIO(b"hello world"))
    assert await read_upload_bounded(small, max_bytes=32) == b"hello world"

    large = UploadFile(filename="big.bin", file=io.BytesIO(b"x" * 100))
    with pytest.raises(ValidationError, match="File too large"):
        await read_upload_bounded(large, max_bytes=32, chunk_bytes=16, too_large_message="File too large")


def test_upload_utils_pdf_and_docx_safety_checks():
    with pytest.raises(ValidationError, match="Invalid .pdf"):
        extract_pdf_text_from_bytes(b"not a pdf")

    with pytest.raises(ValidationError, match="Invalid .docx"):
        extract_docx_text_from_bytes(b"not a zip")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("other/file.txt", "hello")
    with pytest.raises(ValidationError, match="missing word/"):
        extract_docx_text_from_bytes(buf.getvalue())


@pytest.mark.asyncio
async def test_progress_knowledge_and_export_calendar_enforce_course_ownership(api):
    async with api.factory() as db:
        owner = User(email="arch_owner@example.com", name="Owner", is_active=True)
        other = User(email="arch_other@example.com", name="Other", is_active=True)
        db.add_all([owner, other])
        await db.flush()
        course = Course(user_id=owner.id, name="Secret Course")
        db.add(course)
        await db.commit()
        course_id = course.id
        owner_headers = {"Authorization": f"Bearer {create_access_token(str(owner.id))}"}
        other_headers = {"Authorization": f"Bearer {create_access_token(str(other.id))}"}

    # 另一用户访问全部受保护端点必须返回 404（含 export/calendar 不得泄露课程名）
    protected_gets = [
        f"/api/progress/courses/{course_id}/forgetting-forecast",
        f"/api/progress/courses/{course_id}/learning-path",
        f"/api/progress/courses/{course_id}/misconceptions",
        f"/api/progress/courses/{course_id}/loom",
        f"/api/progress/courses/{course_id}/velocity",
        f"/api/progress/courses/{course_id}/forecast",
        f"/api/export/calendar?course_id={course_id}",
    ]
    for url in protected_gets:
        res_other = await api.client.get(url, headers=other_headers)
        assert res_other.status_code == 404, f"Expected 404 for {url}, got {res_other.status_code}: {res_other.text}"

    # 主用户访问 export/calendar 正常返回 200 且包含课程名
    res_cal = await api.client.get(f"/api/export/calendar?course_id={course_id}", headers=owner_headers)
    assert res_cal.status_code == 200
    assert "Secret Course" in res_cal.text


@pytest.mark.asyncio
async def test_apply_problem_attempt_effects_orders_evidence_check_before_add(api, monkeypatch):
    call_order: list[str] = []

    async def _spy_classify(db, *, user_id, problem, course_id=None):
        # 此时 PracticeResult 尚未加入 session.new，防止 autoflush 污染
        pending_pr = [obj for obj in db.new if isinstance(obj, PracticeResult)]
        assert pending_pr == [], "PracticeResult must not be added to session before classify_problem_evidence_mode"
        call_order.append("classify")
        return "fresh"

    monkeypatch.setattr("services.practice.attempt_effects.classify_problem_evidence_mode", _spy_classify)

    async with api.factory() as db:
        owner = User(email="effects_owner@example.com", name="Owner", is_active=True)
        db.add(owner)
        await db.flush()
        course = Course(user_id=owner.id, name="Algorithms")
        db.add(course)
        await db.flush()
        prob = PracticeProblem(
            course_id=course.id,
            question_type="mc",
            question="1+1=?",
            options={"A": "2", "B": "3"},
            correct_answer="A",
            order_index=1,
            source="generated",
            knowledge_points=["Addition"],
        )
        db.add(prob)
        await db.commit()
        await db.refresh(prob)

        pr = PracticeResult(
            problem_id=prob.id,
            user_id=owner.id,
            user_answer="B",
            is_correct=False,
        )
        wa, warnings = await apply_problem_attempt_effects(
            db,
            user_id=owner.id,
            problem=prob,
            user_answer="B",
            is_correct=False,
            practice_result=pr,
            agent_name="exam_service",
        )
        await db.commit()

        assert call_order == ["classify"]
        assert wa is not None
        assert warnings == []
        saved_wa = (
            await db.execute(select(WrongAnswer).where(WrongAnswer.problem_id == prob.id))
        ).scalar_one_or_none()
        assert saved_wa is not None
