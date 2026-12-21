"""v0.38.5 回归：导入去重增加「相似度兜底」（同题型 + 选项一致 + 答案相似 + 题干相似）。

阈值来自实测（见 services/practice/question_similarity.py 的模块注释）：
- 21 条「同一份文件重解析时 LLM 措辞漂移」的副本，归一化后相似度 0.979–1.0
- 全库 2,440 道在用题里最像的「不同题」（选项、答案都相同）是 0.9583
  （"一台计算机…" vs "两台计算机…"）
- 阈值取空档中点：0.97（0.9583 与 0.979 的中点）
"""

from __future__ import annotations

import pytest

from services.practice import question_similarity as qs


def _cand(question, *, qtype="mc", options=None, answer="B"):
    return qs.DedupeCandidate.build(
        question_type=qtype,
        question=question,
        options=options
        if options is not None
        else {"A": "String str=abcd;", "B": 'String str="hello";', "C": "String str=1234;", "D": "String str='good';"},
        correct_answer=answer,
    )


def test_threshold_is_the_measured_midpoint():
    assert qs.SIMILARITY_THRESHOLD == 0.97
    assert qs.ANSWER_SIMILARITY_THRESHOLD == 0.90


def test_normalize_strips_boilerplate_fences_and_score_marker():
    a = "题目\n在这里给出一组输入。例如：\n5\n在这里给出相应的输出。例如：\n7\n```java\nint x;\n```"
    b = "题目 5 7 int x;  2分"
    assert qs.normalize_similarity_text(a) == qs.normalize_similarity_text(b)


def test_options_signature_accepts_dict_and_json_string():
    d = {"A": "甲", "B": "乙"}
    assert qs.options_signature(d) == qs.options_signature('{"B": "乙", "A": "甲"}')


def test_real_drifted_duplicate_pair_is_detected():
    """旧 #45 与重解析后的 #228：只多了个「2分」，其余（选项、答案）完全一样。"""
    old = qs.DedupeCandidate.build(
        question_type="mc",
        question="下列选项中，可以正确实现String初始化的是（    ）。",
        options={"A": "String str=abcd;", "B": 'String str="hello";', "C": "String str=1234;", "D": "String str='good';"},
        correct_answer="B",
    )
    new = qs.DedupeCandidate.build(
        question_type="mc",
        question="下列选项中，可以正确实现String初始化的是（    ）2分。",
        options={"A": "String str=abcd;", "B": 'String str="hello";', "C": "String str=1234;", "D": "String str='good';"},
        correct_answer="B",
    )
    assert qs.is_probable_duplicate(new, old) is True


def test_real_distinct_but_almost_identical_pair_is_not_merged():
    """「一台计算机…」vs「两台计算机…」：选项与答案都相同，但题干不同（实测 0.9583）。"""
    options = {"A": "调制解调器", "B": "网卡", "C": "中继器", "D": "集线器"}
    one = qs.DedupeCandidate.build(
        question_type="mc",
        question="一台计算机利用电话线路传输数据信号时需要的设备是（　）。",
        options=options,
        correct_answer="A",
    )
    two = qs.DedupeCandidate.build(
        question_type="mc",
        question="两台计算机利用电话线路传输数据信号时需要的设备是（ ）",
        options=options,
        correct_answer="A",
    )
    # 句式几乎一样，但问的不是一回事
    from difflib import SequenceMatcher

    score = SequenceMatcher(None, one.question, two.question).ratio()
    assert 0.94 < score < qs.SIMILARITY_THRESHOLD
    assert qs.is_probable_duplicate(one, two) is False


def test_same_question_but_different_answer_is_not_duplicate():
    a = _cand("下列选项中，可以正确实现String初始化的是（ ）。", answer="B")
    b = _cand("下列选项中，可以正确实现String初始化的是（ ）。", answer="A")
    assert qs.is_probable_duplicate(a, b) is False


def test_same_question_but_different_options_is_not_duplicate():
    a = _cand("下列选项中，可以正确实现String初始化的是（ ）。", answer="B")
    b = _cand(
        "下列选项中，可以正确实现String初始化的是（ ）。",
        answer="B",
        options={"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
    )
    assert qs.is_probable_duplicate(a, b) is False


def test_missing_answer_fails_closed():
    a = _cand("同一道短答题", qtype="short_answer", options=None, answer="")
    b = _cand("同一道短答题", qtype="short_answer", options=None, answer="")
    assert qs.is_probable_duplicate(a, b) is False


def test_different_question_type_is_not_duplicate():
    a = _cand("同一段题干", qtype="mc", answer="B")
    b = _cand("同一段题干", qtype="select_all", answer="B")
    assert qs.is_probable_duplicate(a, b) is False


@pytest.mark.asyncio
async def test_import_skips_drifted_duplicate_by_similarity(tmp_path):
    """端到端：先导入旧题，再导入「2分」漂移版 → 应被相似度去重命中，不新增。"""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlalchemy import func, select

    from models.course import Course
    from models.practice import PracticeProblem
    from models.user import User
    from services.practice import importer
    from services.sqlite_migrations import upgrade_sqlite

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0385.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    base = {
        "question_type": "mc",
        "options": {"A": "String str=abcd;", "B": 'String str="hello";', "C": "String str=1234;", "D": "String str='good';"},
        "correct_answer": "B",
        "explanation": "字符串字面量要双引号",
        "knowledge_points": ["String"],
        "difficulty_layer": 1,
    }
    try:
        async with factory() as db:
            user = User(name="sim", email="sim@example.com")
            db.add(user)
            await db.flush()
            course = Course(user_id=user.id, name="java-sim")
            db.add(course)
            await db.flush()

            res1 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "下列选项中，可以正确实现String初始化的是（    ）。"}],
                input_format="items",
                skip_duplicates=True,
                check_coverage=False,
                use_llm_parser=False,
                auto_complete_solutions=False,
            )
            assert res1.created_count == 1
            await db.commit()

            res2 = await importer.import_practice_problems(
                db,
                course_id=course.id,
                items=[{**base, "question": "下列选项中，可以正确实现String初始化的是（    ）2分。"}],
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
    finally:
        await engine.dispose()
