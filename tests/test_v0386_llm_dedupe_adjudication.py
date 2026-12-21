"""v0.38.6：相似度没命中的「未匹配」项 → 目标 + 最相似对比项交 LLM 裁决是否同一道题。"""

from __future__ import annotations

import json

import pytest

from services.practice import importer
from services.practice import question_similarity as qs


BASE_OPTIONS = {"A": "throw", "B": "throws", "C": "try", "D": "catch"}


def _cand(question: str) -> qs.DedupeCandidate:
    return qs.DedupeCandidate.build(
        question_type="mc", question=question, options=BASE_OPTIONS, correct_answer="A"
    )


class _FakeLLM:
    provider_name = "deepseek"

    def __init__(self, payload: str):
        self.payload = payload
        self.calls: list[tuple[str, str]] = []

    async def chat(self, system_prompt: str, user_message: str, **_kwargs):
        self.calls.append((system_prompt, user_message))
        return self.payload, {}


def test_top_similar_candidates_only_returns_same_type_above_floor():
    target = _cand("在Java中，下列哪个关键字用于抛出异常？")
    near = _cand("在Java语言里，下面哪一个关键字是用来抛出异常的？")  # sim ≈ 0.74
    far = _cand("完全无关的另一道题：Python 的列表推导式怎么写？")

    ranked = qs.top_similar_candidates(target, [far, near], limit=3, floor=qs.LLM_ADJUDICATION_FLOOR)

    assert [i for i, _ in ranked] == [1]
    assert 0.5 <= ranked[0][1] < qs.SIMILARITY_THRESHOLD
    # 相似度确认是重复的（is_probable_duplicate）不应进入 LLM 对比池——它已经被更早的规则拦掉了
    assert qs.is_probable_duplicate(target, near) is False


@pytest.mark.asyncio
async def test_llm_adjudicate_duplicate_returns_candidate_index(monkeypatch):
    fake = _FakeLLM('{"duplicate": true, "match_index": 1, "reason": "同一道题，只是换了措辞"}')
    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake)
    idx = await importer._llm_adjudicate_duplicate(
        item_question_type="mc",
        item_question="在Java语言里，下面哪一个关键字是用来抛出异常的？",
        item_options=BASE_OPTIONS,
        item_correct_answer="A",
        candidates=[
            {
                "question_type": "mc",
                "question": "在Java中，下列哪个关键字用于抛出异常？",
                "options": BASE_OPTIONS,
                "correct_answer": "A",
            }
        ],
    )
    assert idx == 0
    assert "【待导入题目】" in fake.calls[0][1]
    assert "【已有题目 1】" in fake.calls[0][1]


@pytest.mark.asyncio
async def test_llm_adjudicate_duplicate_false_returns_none(monkeypatch):
    fake = _FakeLLM('{"duplicate": false, "match_index": null, "reason": "不是一道题"}')
    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake)
    idx = await importer._llm_adjudicate_duplicate(
        item_question_type="mc",
        item_question="题",
        item_options=None,
        item_correct_answer="A",
        candidates=[{"question_type": "mc", "question": "另一题", "options": None, "correct_answer": "B"}],
    )
    assert idx is None


@pytest.mark.asyncio
async def test_llm_adjudicate_duplicate_garbage_returns_none(monkeypatch):
    fake = _FakeLLM("not json at all")
    monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake)
    idx = await importer._llm_adjudicate_duplicate(
        item_question_type="mc",
        item_question="题",
        item_options=None,
        item_correct_answer="A",
        candidates=[{"question_type": "mc", "question": "另一题", "options": None, "correct_answer": "B"}],
    )
    assert idx is None


@pytest.mark.asyncio
async def test_import_llm_adjudicates_unmatched_paraphrase_as_duplicate(tmp_path, monkeypatch):
    """端到端：改写幅度大（相似度 ~0.74，低于 0.97）→ 未匹配 → LLM 判同题 → 不新增。"""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlalchemy import func, select

    from models.course import Course
    from models.practice import PracticeProblem
    from models.user import User
    from services.sqlite_migrations import upgrade_sqlite

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0386.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    base = {
        "question_type": "mc",
        "options": BASE_OPTIONS,
        "correct_answer": "A",
        "explanation": "throw 用来抛出异常",
        "knowledge_points": ["异常"],
        "difficulty_layer": 1,
    }
    try:
        async with factory() as db:
            user = User(name="llm-dedupe", email="llm-dedupe@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="java-adjudicate")
            db.add(course)
            await db.flush()

            res1 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "在Java中，下列哪个关键字用于抛出异常？"}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res1.created_count == 1
            await db.commit()

            fake = _FakeLLM('{"duplicate": true, "match_index": 1, "reason": "同一道题"}')
            monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake)

            res2 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "在Java语言里，下面哪一个关键字是用来抛出异常的？"}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res2.skipped_duplicates == 1
            assert res2.created_count == 0
            await db.commit()

            total = (
                await db.execute(
                    select(func.count()).select_from(PracticeProblem).where(PracticeProblem.course_id == course.id)
                )
            ).scalar()
            assert total == 1
            assert len(fake.calls) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_import_llm_adjudicates_unmatched_as_new_when_llm_says_no(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlalchemy import func, select

    from models.course import Course
    from models.practice import PracticeProblem
    from models.user import User
    from services.sqlite_migrations import upgrade_sqlite

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0386b.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    base = {
        "question_type": "mc",
        "options": BASE_OPTIONS,
        "correct_answer": "A",
        "explanation": "throw 用来抛出异常",
        "knowledge_points": ["异常"],
        "difficulty_layer": 1,
    }
    try:
        async with factory() as db:
            user = User(name="llm-dedupe2", email="llm-dedupe2@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="java-adjudicate-2")
            db.add(course)
            await db.flush()
            res1 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "在Java中，下列哪个关键字用于抛出异常？"}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res1.created_count == 1
            await db.commit()

            fake = _FakeLLM('{"duplicate": false, "match_index": null, "reason": "不是同一题"}')
            monkeypatch.setattr(importer, "get_llm_client", lambda *a, **kw: fake)

            res2 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "在Java语言里，下面哪一个关键字是用来抛出异常的？"}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res2.created_count == 1
            assert res2.skipped_duplicates == 0
            await db.commit()

            total = (
                await db.execute(
                    select(func.count()).select_from(PracticeProblem).where(PracticeProblem.course_id == course.id)
                )
            ).scalar()
            assert total == 2
    finally:
        await engine.dispose()
