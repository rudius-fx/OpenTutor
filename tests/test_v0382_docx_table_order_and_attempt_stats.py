"""v0.38.3：docx 表格按文档原序提取、题库「已答/曾答错」统计口径（manual 计入已答、不计入对错）。"""

from __future__ import annotations

import io
import uuid

import pytest
import pytest_asyncio
from database import Base
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from services.upload_utils import extract_docx_text_from_bytes


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _build_docx_with_tables() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("14.在Java中，下列赋值语句哪些是正确的：")
    for key, code in (("A.", "byte b=340;"), ("B.", "Boolean b=1;")):
        doc.add_paragraph(key)
        table = doc.add_table(rows=1, cols=1)
        table.rows[0].cells[0].text = code
    doc.add_paragraph("【答案】CD")
    doc.add_paragraph("15.下一题")
    # 合并单元格 + 嵌套表格
    outer = doc.add_table(rows=1, cols=2)
    merged = outer.rows[0].cells[0].merge(outer.rows[0].cells[1])
    merged.text = "合并单元格内容"
    inner = merged.add_table(rows=1, cols=1)
    inner.rows[0].cells[0].text = "嵌套表格内容"
    doc.add_paragraph("文末段落")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_tables_are_extracted_in_document_order():
    text = extract_docx_text_from_bytes(_build_docx_with_tables())
    lines = text.split("\n")
    # 表格内容必须紧跟对应选项标号，而不是被甩到文末
    assert lines[:6] == [
        "14.在Java中，下列赋值语句哪些是正确的：",
        "A.",
        "byte b=340;",
        "B.",
        "Boolean b=1;",
        "【答案】CD",
    ]
    assert lines.index("15.下一题") < lines.index("合并单元格内容") < lines.index("文末段落")
    # 合并单元格只出现一次，嵌套表格被递归展开
    assert text.count("合并单元格内容") == 1
    assert "嵌套表格内容" in text


@pytest.mark.asyncio
async def test_bank_stats_count_manual_as_answered_but_not_wrong(db_session):
    from models.course import Course
    from models.practice import PracticeProblem, PracticeResult
    from models.user import User
    from services.practice.question_bank import _load_user_problem_stats

    user = User(id=uuid.uuid4(), name="stats")
    db_session.add(user)
    await db_session.flush()
    course = Course(id=uuid.uuid4(), user_id=user.id, name="c")
    db_session.add(course)
    await db_session.flush()
    p = PracticeProblem(
        id=uuid.uuid4(), course_id=course.id, question_type="short_answer",
        question="解答题", correct_answer="x", order_index=1,
    )
    db_session.add(p)
    await db_session.flush()
    for correct, mode in ((False, "manual"), (False, "manual"), (True, "rubric_llm"), (False, "rubric_llm")):
        db_session.add(
            PracticeResult(
                problem_id=p.id, user_id=user.id, user_answer="a",
                is_correct=correct, judge_mode=mode,
            )
        )
    await db_session.commit()

    stats = await _load_user_problem_stats(db_session, user_id=user.id, problem_ids=[p.id])
    total, correct, graded = stats[p.id]
    assert total == 4  # manual 自评也计入「已答」
    assert correct == 1
    assert graded == 2  # 正确率/曾答错仅基于已自动判分的作答
