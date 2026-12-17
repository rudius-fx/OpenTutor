"""题目 → 规范概念名对齐服务与出题 prompt 注入测试。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import models  # noqa: F401
from database import Base
from models.content import CourseContentTree
from models.course import Course
from models.ingestion import WrongAnswer
from models.knowledge_graph import KnowledgeNode
from models.practice import PracticeProblem
from models.user import User
from services.knowledge.problem_concept_aligner import (
    align_course_problems_to_concepts,
    format_known_concepts_prompt_hint,
)
from services.parser.quiz import extract_questions


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_align_problems_whitelist_idempotency_and_wrong_answer_sync(factory):
    async with factory() as db:
        user = User(name="Learner")
        db.add(user)
        await db.flush()
        course = Course(user_id=user.id, name="C 语言")
        db.add(course)
        await db.flush()
        cnode = CourseContentTree(course_id=course.id, title="结构体", content="struct 声明与指针", identity_key="node_s1")
        db.add(cnode)
        await db.flush()

        kn1 = KnowledgeNode(course_id=course.id, name="结构体声明", canonical_name="结构体声明", content_node_id=cnode.id)
        kn2 = KnowledgeNode(course_id=course.id, name="匿名结构", canonical_name="匿名结构", content_node_id=cnode.id)
        db.add_all([kn1, kn2])
        await db.flush()

        p_aligned = PracticeProblem(
            course_id=course.id, content_node_id=cnode.id, question_type="mc",
            question="已对齐题", knowledge_points=["匿名结构"],
        )
        p_drift = PracticeProblem(
            course_id=course.id, content_node_id=cnode.id, question_type="mc",
            question="结构的声明语法", knowledge_points=["结构的声明"],
        )
        db.add_all([p_aligned, p_drift])
        await db.flush()

        wa = WrongAnswer(
            user_id=user.id, course_id=course.id, problem_id=p_drift.id,
            user_answer="B", correct_answer="A", knowledge_points=["结构的声明"],
        )
        db.add(wa)
        await db.commit()

        course_id = course.id
        p_drift_id = p_drift.id
        wa_id = wa.id

        mock_resp = json.dumps(
            [
                {
                    "problem_id": str(p_drift_id),
                    "concepts": ["结构体声明", "编造的不存在概念"],
                }
            ],
            ensure_ascii=False,
        )

        with patch("services.knowledge.problem_concept_aligner.get_llm_client") as mock_llm:
            mock_llm.return_value.chat = AsyncMock(return_value=(mock_resp, None))
            # dry-run 不落盘
            dry = await align_course_problems_to_concepts(db, course_id=course_id, dry_run=True)
            assert dry["already_aligned"] == 1
            assert dry["aligned"] == 1
            assert dry["changes"][0]["new_knowledge_points"] == ["结构体声明"]

            # 正式应用：过滤幻觉名、更新题目与 WrongAnswer
            applied = await align_course_problems_to_concepts(db, course_id=course_id, dry_run=False)
            assert applied["already_aligned"] == 1
            assert applied["aligned"] == 1
            assert applied["wrong_answers_updated"] == 1

            # 再次运行 100% 幂等（不再调 LLM）
            mock_llm.return_value.chat.reset_mock()
            rerun = await align_course_problems_to_concepts(db, course_id=course_id, dry_run=False)
            assert rerun["already_aligned"] == 2
            assert rerun["aligned"] == 0
            mock_llm.return_value.chat.assert_not_awaited()

        p_after = await db.get(PracticeProblem, p_drift_id)
        wa_after = await db.get(WrongAnswer, wa_id)
        assert p_after.knowledge_points == ["结构体声明"]
        assert wa_after.knowledge_points == ["结构体声明"]


@pytest.mark.asyncio
async def test_extract_questions_injects_known_concepts_hint():
    hint = format_known_concepts_prompt_hint(["结构体声明", "匿名结构"])
    assert "结构体声明" in hint
    assert "匿名结构" in hint

    captured = {}

    async def fake_chat(system_prompt, user_msg, **kwargs):
        captured["user_msg"] = user_msg
        return "[]", None

    with patch("services.parser.quiz.get_llm_client") as mock_llm:
        mock_llm.return_value.chat = AsyncMock(side_effect=fake_chat)
        await extract_questions(
            "struct 声明语法内容",
            "结构体",
            course_id=models.course.uuid.uuid4() if hasattr(models.course, "uuid") else __import__("uuid").uuid4(),
            known_concepts=["结构体声明", "匿名结构"],
        )

    assert "CANONICAL COURSE CONCEPTS" in captured["user_msg"]
    assert "结构体声明" in captured["user_msg"]
