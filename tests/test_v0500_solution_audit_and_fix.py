"""测试 v0.50.0 题目答案与解析 AI 独立核验与修复服务。"""

from __future__ import annotations

import json
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base
from libs.exceptions import LLMUnavailableError, PermissionDeniedError
from models.course import Course
from models.practice import PracticeProblem
from models.problem_set import CourseProblemSet, ProblemSet
from models.user import User
from services.practice.answer_audit_service import (
    SolutionFixItemRequest,
    apply_course_solution_fixes,
    apply_problem_set_solution_fixes,
    audit_course_problems,
    audit_problem_set_problems,
)


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test_v0500.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


class _FakeAuditLLMClient:
    provider_name = "openai"

    def __init__(self, responses: list[str] | Exception):
        self.responses = responses
        self.calls = 0

    async def chat(self, system_prompt: str, user_msg: str):
        self.calls += 1
        if isinstance(self.responses, Exception):
            raise self.responses
        idx = min(self.calls - 1, len(self.responses) - 1)
        return self.responses[idx], {"prompt_tokens": 100, "completion_tokens": 50}


def _make_user(name: str = "tester") -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{name}-{uuid.uuid4().hex[:8]}@test.local",
        name=name,
        hashed_password="x",
        role="user",
    )


@pytest.mark.asyncio
async def test_audit_three_statuses_and_invalid_mc_downgrades_to_uncertain(db_session):
    user = _make_user("owner")
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="计网核验集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)

    p_ok = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="mc",
        question="TCP 是面向连接的协议吗？",
        options={"A": "是", "B": "否"},
        correct_answer="A",
        explanation="TCP 提供面向连接的可靠传输服务。",
    )
    p_fix = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="mc",
        question="HTTP 默认端口号是？",
        options={"A": "21", "B": "80", "C": "443"},
        correct_answer="A",
        explanation="原解析错误写成了 21。",
    )
    p_invalid_suggestion = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="mc",
        question="UDP 头部长度是多少字节？",
        options={"A": "8", "B": "20"},
        correct_answer="B",
        explanation="错误写了 20 字节。",
    )
    p_uncertain = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="short_answer",
        question="如下图所示，求节点 A 到 B 的最短路径。",
        correct_answer="5",
        explanation="无图。",
    )
    db_session.add_all([p_ok, p_fix, p_invalid_suggestion, p_uncertain])
    await db_session.commit()

    fake_resp = json.dumps(
        [
            {
                "id": str(p_ok.id),
                "status": "ok",
                "issues": [],
                "suggested_correct_answer": None,
                "suggested_explanation": None,
            },
            {
                "id": str(p_fix.id),
                "status": "needs_fix",
                "issues": ["HTTP 默认端口应为 80（选项 B），原答案 A（21 为 FTP）有误"],
                "suggested_correct_answer": "B",
                "suggested_explanation": "HTTP 协议默认使用 TCP 80 端口，21 是 FTP 控制端口，443 是 HTTPS 默认端口。",
            },
            {
                "id": str(p_invalid_suggestion.id),
                "status": "needs_fix",
                "issues": ["原答案有误"],
                "suggested_correct_answer": "Z",
                "suggested_explanation": "UDP 头部固定 8 字节。",
            },
            {
                "id": str(p_uncertain.id),
                "status": "uncertain",
                "issues": ["题干引用配图缺失，无法核验"],
                "suggested_correct_answer": None,
                "suggested_explanation": None,
            },
        ],
        ensure_ascii=False,
    )
    fake_client = _FakeAuditLLMClient([fake_resp])

    with patch(
        "services.practice.answer_audit_service._resolve_real_llm_client",
        return_value=fake_client,
    ):
        res = await audit_problem_set_problems(
            db_session,
            ps.id,
            user,
            [p_ok.id, p_fix.id, p_invalid_suggestion.id, p_uncertain.id],
        )

    assert res.checked_count == 4
    assert res.ok_count == 1
    assert res.needs_fix_count == 1
    assert res.uncertain_count == 2
    assert res.llm_calls == 1

    by_id = {it.problem_id: it for it in res.items}
    assert by_id[str(p_ok.id)].status == "ok"
    assert by_id[str(p_fix.id)].status == "needs_fix"
    assert by_id[str(p_fix.id)].suggested_correct_answer == "B"
    assert by_id[str(p_fix.id)].answer_changed is True
    assert by_id[str(p_fix.id)].explanation_changed is True

    # 非法 mc 建议 "Z" 必须降级为 uncertain，绝不把非法答案推给前端
    bad_item = by_id[str(p_invalid_suggestion.id)]
    assert bad_item.status == "uncertain"
    assert bad_item.suggested_correct_answer is None
    assert bad_item.answer_changed is False


@pytest.mark.asyncio
async def test_audit_llm_unavailable_raises_503_not_silent_uncertain(db_session):
    user = _make_user("owner")
    db_session.add(user)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=user.id,
        title="不可用测试集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)
    p = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="tf",
        question="1+1=2",
        correct_answer="True",
    )
    db_session.add(p)
    await db_session.commit()

    fake_client = _FakeAuditLLMClient(LLMUnavailableError("provider down"))
    with patch(
        "services.practice.answer_audit_service._resolve_real_llm_client",
        return_value=fake_client,
    ):
        with pytest.raises(LLMUnavailableError):
            await audit_problem_set_problems(db_session, ps.id, user, [p.id])


@pytest.mark.asyncio
async def test_course_mode_skips_external_readonly_and_zero_llm_short_circuit(db_session):
    owner = _make_user("course_owner")
    other = _make_user("third_party")
    db_session.add_all([owner, other])

    course = Course(id=uuid.uuid4(), user_id=owner.id, name="计算机网络")
    db_session.add(course)

    external_ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=other.id,
        title="第三方公开题集",
        organization_mode="workbook",
        visibility="internal_public",
    )
    db_session.add(external_ps)
    db_session.add(
        CourseProblemSet(
            id=uuid.uuid4(),
            course_id=course.id,
            problem_set_id=external_ps.id,
        )
    )

    ext_problem = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=external_ps.id,
        question_type="tf",
        question="第三方只读题",
        correct_answer="True",
        explanation="原解析",
    )
    own_problem = PracticeProblem(
        id=uuid.uuid4(),
        course_id=course.id,
        question_type="tf",
        question="自有课程题",
        correct_answer="False",
        explanation="旧解析",
    )
    db_session.add_all([ext_problem, own_problem])
    await db_session.commit()

    fake_client = _FakeAuditLLMClient([])
    # 1. 全外部只读题：零 LLM 调用短路
    with patch(
        "services.practice.answer_audit_service._resolve_real_llm_client",
        return_value=fake_client,
    ):
        res_ext_only = await audit_course_problems(db_session, course.id, owner, [ext_problem.id])
    assert res_ext_only.checked_count == 0
    assert res_ext_only.skipped_external_count == 1
    assert res_ext_only.llm_calls == 0
    assert fake_client.calls == 0

    # 2. 尝试应用修复外部只读题：必须被跳过，原题零改动
    apply_res = await apply_course_solution_fixes(
        db_session,
        course.id,
        owner,
        [
            SolutionFixItemRequest(
                problem_id=ext_problem.id,
                apply_answer=True,
                correct_answer="False",
                apply_explanation=True,
                explanation="试图篡改",
            )
        ],
    )
    assert apply_res.updated_count == 0
    assert apply_res.skipped_count == 1
    assert ext_problem.correct_answer == "True"
    assert ext_problem.explanation == "原解析"


@pytest.mark.asyncio
async def test_non_owner_on_internal_public_problem_set_gets_403(db_session):
    owner = _make_user("ps_owner")
    intruder = _make_user("intruder")
    db_session.add_all([owner, intruder])

    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=owner.id,
        title="公开只读题集",
        organization_mode="workbook",
        visibility="internal_public",
    )
    db_session.add(ps)
    p = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="tf",
        question="测试越权",
        correct_answer="True",
    )
    db_session.add(p)
    await db_session.commit()

    with pytest.raises(PermissionDeniedError):
        await audit_problem_set_problems(db_session, ps.id, intruder, [p.id])

    with pytest.raises(PermissionDeniedError):
        await apply_problem_set_solution_fixes(
            db_session,
            ps.id,
            intruder,
            [
                SolutionFixItemRequest(
                    problem_id=p.id,
                    apply_answer=True,
                    correct_answer="False",
                )
            ],
        )


@pytest.mark.asyncio
async def test_apply_fixes_atomic_validation_no_partial_dirty_write_and_metadata(db_session):
    owner = _make_user("owner")
    db_session.add(owner)
    ps = ProblemSet(
        id=uuid.uuid4(),
        owner_id=owner.id,
        title="写回校验集",
        organization_mode="workbook",
        visibility="private",
    )
    db_session.add(ps)

    p_bad = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="mc",
        question="单选题",
        options={"A": "一", "B": "二"},
        correct_answer="A",
        explanation="原始解析不可被脏写",
    )
    p_select_all = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="select_all",
        question="多选题（仅写一个正确键时也不应改题型）",
        options={"A": "一", "B": "二", "C": "三"},
        correct_answer="A,B",
        explanation="旧解析",
        source_owner="ai",
    )
    p_coding = PracticeProblem(
        id=uuid.uuid4(),
        problem_set_id=ps.id,
        question_type="coding",
        question="写一个空函数",
        correct_answer="```python\npass\n```",
        explanation="旧解析",
        problem_metadata={"answer_source": "provided"},
    )
    db_session.add_all([p_bad, p_select_all, p_coding])
    await db_session.commit()

    orig_bad_id = p_bad.id
    orig_sa_id = p_select_all.id

    res = await apply_problem_set_solution_fixes(
        db_session,
        ps.id,
        owner,
        [
            # 1. 答案非法 ("Z") 但同时勾选了合法解析：整题拒绝，explanation 必须零污染
            SolutionFixItemRequest(
                problem_id=p_bad.id,
                apply_answer=True,
                correct_answer="Z",
                apply_explanation=True,
                explanation="不应被提交的新解析",
            ),
            # 2. select_all 仅选 1 项 + 标记 answer_edited=True, explanation_edited=False
            SolutionFixItemRequest(
                problem_id=p_select_all.id,
                apply_answer=True,
                correct_answer="C",
                answer_edited=True,
                apply_explanation=True,
                explanation="AI 修正后的多选解析",
                explanation_edited=False,
            ),
            # 3. coding 允许清空答案并移除 answer_source
            SolutionFixItemRequest(
                problem_id=p_coding.id,
                apply_answer=True,
                correct_answer="   ",
                apply_explanation=False,
            ),
        ],
    )
    await db_session.commit()

    assert res.updated_count == 2
    assert len(res.errors) == 1
    assert str(p_bad.id) in res.errors[0]

    # 重新从 DB 读回验证零脏写与完整落库
    db_bad = (await db_session.execute(select(PracticeProblem).where(PracticeProblem.id == orig_bad_id))).scalar_one()
    assert db_bad.correct_answer == "A"
    assert db_bad.explanation == "原始解析不可被脏写"

    db_sa = (await db_session.execute(select(PracticeProblem).where(PracticeProblem.id == orig_sa_id))).scalar_one()
    assert db_sa.id == orig_sa_id
    assert db_sa.question_type == "select_all"  # 绝不隐式改成 mc
    assert db_sa.correct_answer == "C"
    assert db_sa.explanation == "AI 修正后的多选解析"
    assert db_sa.problem_metadata["answer_source"] == "provided"
    assert db_sa.problem_metadata["explanation_source"] == "ai_cached"
    assert db_sa.source_owner == "ai+user_edited"

    db_coding = (
        await db_session.execute(select(PracticeProblem).where(PracticeProblem.id == p_coding.id))
    ).scalar_one()
    assert db_coding.correct_answer is None
    assert "answer_source" not in (db_coding.problem_metadata or {})
