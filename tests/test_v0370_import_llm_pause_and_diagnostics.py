"""v0.37.0 导入中心 LLM 异常暂停续跑 + 解析问题诊断日志端到端测试。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from libs.exceptions import LLMUnavailableError
from models.agent_task import AgentTask
from models.course import Course
from models.generated_asset import GeneratedAsset
from models.user import User
from services.chunked_upload import ASSET_TYPE_UPLOADED_SOURCE
from services.import_center.chapter_alignment import HeadingClassification, HeadingDecision
from services.import_center.diagnostics import build_import_diagnostic_log
from services.import_center.pipeline import (
    _dedupe_warnings,
    create_unified_import_job,
    get_unified_import_job,
    resume_unified_import_job,
    wait_for_unified_import_job,
)
from services.import_center.qa_matcher import AnswerEntry
from services.llm.circuit_breaker import CircuitBreakerMixin
from services.llm.errors import classify_llm_error, describe_llm_error
from services.sqlite_migrations import upgrade_sqlite


class _DummyProvider(CircuitBreakerMixin):
    provider_name = "openai"
    model = "gpt-4o-mini"

    def __init__(self):
        super().__init__()


class _FakeStatusError(Exception):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def test_quota_exhausted_classification_and_circuit_breaker_status_code():
    for msg in [
        "Error code: 402 - Payment Required",
        "insufficient_quota: You exceeded your current quota",
        "insufficient balance in account",
        "账号余额不足，请充值",
    ]:
        assert classify_llm_error(msg) == "quota_exhausted"

    desc = describe_llm_error("402 Payment Required", provider="openai", model="gpt-4o-mini")
    assert "quota_exhausted" in desc

    client = _DummyProvider()
    err = _FakeStatusError("Payment Required", status_code=402)
    client.mark_unhealthy(err)
    assert client.last_error_category == "quota_exhausted"
    assert client.last_status_code == 402
    assert client.last_error_detail is not None

    # mark_healthy 保留 last_error_detail（向后兼容事后排查）
    client.mark_healthy()
    assert client.is_healthy is True
    assert client.last_error_detail is not None

    # reset_circuit_breaker 显式清空历史诊断
    client.reset_circuit_breaker()
    assert client.is_healthy is True
    assert client.last_error_detail is None
    assert client.last_error_category is None
    assert client.last_status_code is None


def test_dataclass_roundtrip_and_warning_dedupe():
    hc = HeadingClassification(
        exact_decisions={"## 第一节 函数": HeadingDecision(kind="chapter", chapter="第一节 函数")},
        cleaned_decisions={"第一节 函数": HeadingDecision(kind="chapter", chapter="第一节 函数")},
        chapter_by_norm_key={"函数": HeadingDecision(kind="chapter", chapter="第一节 函数")},
    )
    hc2 = HeadingClassification.from_dict(hc.to_dict())
    assert hc2 == hc

    ae = AnswerEntry(
        chapter_hint="第一节 函数",
        chapter_key="函数",
        question_no="1",
        answer="A",
        explanation="解析",
        section_type="mc",
        sub_group="basic",
    )
    ae2 = AnswerEntry.from_dict(ae.to_dict())
    assert ae2 == ae

    assert _dedupe_warnings(["a", "b", "a", "a", "c", "b"]) == ["a (x3)", "b (x2)", "c"]


def test_diagnostic_log_attributes_all_six_reason_codes():
    problems = [
        # 0: qa_verify_flagged
        {
            "question_no": "1",
            "chapter_hint": "第一节 函数",
            "sub_group": "basic",
            "question_type": "mc",
            "options": {"A": "1", "B": "2"},
            "question": "已匹配但被抽样核验标记错配",
            "correct_answer": "B",
        },
        # 1: missing_question_no (inferred)
        {
            "question_no": "2",
            "_question_no_inferred": True,
            "chapter_hint": "第一节 函数",
            "sub_group": "basic",
            "question_type": "mc",
            "options": {"A": "1", "B": "2"},
            "question": "无原题号题目",
            "correct_answer": None,
        },
        # 2: missing_sub_group (answers in same chapter have sub_group)
        {
            "question_no": "3",
            "chapter_hint": "第一节 函数",
            "sub_group": None,
            "question_type": "mc",
            "options": {"A": "1", "B": "2"},
            "question": "题册漏分组标题",
            "correct_answer": None,
        },
        # 3: answer_subgroup_missing (advanced calculation has 0 answers)
        {
            "question_no": "4",
            "chapter_hint": "第三节 隐函数",
            "sub_group": "advanced",
            "question_type": "calculation",
            "question": "答案册漏拔高分组",
            "correct_answer": None,
        },
        # 4: missing_answer_entry (same chapter + sub_group has answers, just missing #99)
        {
            "question_no": "99",
            "chapter_hint": "第一节 函数",
            "sub_group": "basic",
            "question_type": "mc",
            "options": {"A": "1", "B": "2"},
            "question": "答案池缺 #99",
            "correct_answer": None,
        },
        # 5: llm_degraded_to_rules
        {
            "question_no": "5",
            "chapter_hint": "第一节 函数",
            "sub_group": "basic",
            "question_type": "mc",
            "options": {"A": "1", "B": "2"},
            "question": "规则降级解析题",
            "correct_answer": "A",
            "_parsed_by_rule_fallback": True,
        },
    ]
    answers = [
        AnswerEntry("第一节 函数", "函数", "1", "A", None, "mc", "basic"),
        AnswerEntry("第一节 函数", "函数", "2", "B", None, "mc", "basic"),
        AnswerEntry("第一节 函数", "函数", "3", "C", None, "mc", "basic"),
    ]
    qa_ver = {
        "status": "warning",
        "flagged_samples": [
            {"problem_index": 0, "question_no": "1", "question": "已匹配", "matched_answer": "B", "reason": "选项不符"}
        ],
    }

    log = build_import_diagnostic_log(problems, answers, qa_ver)
    assert log["total_issues"] == 6
    by_idx = {it["index"]: it["reason_code"] for it in log["items"]}
    assert by_idx == {
        1: "qa_verify_flagged",
        2: "missing_question_no",
        3: "missing_sub_group",
        4: "answer_subgroup_missing",
        5: "missing_answer_entry",
        6: "llm_degraded_to_rules",
    }

    # 无答案池时应归因为 no_answer_extracted（而非误报 missing_answer_entry / missing_question_no）
    no_ans_log = build_import_diagnostic_log(problems[2:5], answers=[])
    assert no_ans_log["total_issues"] == 3
    assert {it["reason_code"] for it in no_ans_log["items"]} == {"no_answer_extracted"}


@pytest_asyncio.fixture
async def db_ctx(tmp_path, monkeypatch):
    monkeypatch.setattr("services.chunked_upload._upload_root", lambda: tmp_path.resolve())
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'v0370.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user = User(id=uuid.uuid4(), name="Tester", email="t@example.com")
    course = Course(id=uuid.uuid4(), user_id=user.id, name="Math")
    q_file = tmp_path / "questions.md"
    q_file.write_text(
        "## 第一节 函数\n\n1. 求 $f(x)=x^2$ 在 $x=2$ 处的值。\nA. 2\nB. 4\n\n"
        "## 第二节 极限\n\n1. 求 $\\lim_{x\\to 0} \\frac{\\sin x}{x}$。\nA. 0\nB. 1\n",
        encoding="utf-8",
    )
    src_asset = GeneratedAsset(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course.id,
        asset_type=ASSET_TYPE_UPLOADED_SOURCE,
        title="questions.md",
        content={
            "filename": "questions.md",
            "ext": ".md",
            "disk_path": str(q_file),
            "size_bytes": q_file.stat().st_size,
        },
    )
    async with factory() as session:
        session.add_all([user, course, src_asset])
        await session.commit()

    yield SimpleNamespace(factory=factory, user=user, course=course, src_asset=src_asset)
    await engine.dispose()


@pytest.mark.asyncio
async def test_pause_on_llm_unavailable_and_resume_retry_llm(db_ctx, monkeypatch):
    """第 2 个 span 触发 LLMUnavailableError 时暂停并保存第 1 个 span 断点，retry_llm 续跑后合并全部题目。"""
    from services.import_center import pipeline as pl

    async def _fake_classify(headings, **_kwargs):
        return HeadingClassification(
            exact_decisions={
                "## 第一节 函数": HeadingDecision(kind="chapter", chapter="第一节 函数"),
                "## 第二节 极限": HeadingDecision(kind="chapter", chapter="第二节 极限"),
            },
            cleaned_decisions={},
            chapter_by_norm_key={},
        )

    call_count = {"n": 0}
    should_fail_second = {"fail": True}

    async def _fake_import(db, **kwargs):
        call_count["n"] += 1
        raw_text = kwargs.get("raw_text") or ""
        if "\\lim" in raw_text and should_fail_second["fail"]:
            raise LLMUnavailableError("402 Payment Required")
        q_stem = "求极限" if "\\lim" in raw_text else "求函数值"
        return SimpleNamespace(
            preview_items=[
                {
                    "question": f"1. {q_stem}",
                    "question_type": "mc",
                    "options": {"A": "1", "B": "2"},
                    "correct_answer": None,
                }
            ],
            warnings=[],
            parser_used="llm" if kwargs.get("use_llm_parser") else "rules",
        )

    async def _async_rules(titles, **_kw):
        return pl.infer_chapter_hierarchy_by_rules(titles)

    reset_called = {"count": 0}
    monkeypatch.setattr(pl, "classify_headings_with_llm", _fake_classify)
    monkeypatch.setattr(pl, "clean_and_structure_chapters_with_llm", _async_rules)
    monkeypatch.setattr(pl, "import_practice_problems", _fake_import)
    monkeypatch.setattr(
        pl,
        "get_llm_failure_snapshot",
        lambda *_a, **_kw: {"category": "quota_exhausted", "status_code": 402, "detail": "Balance empty"},
    )
    monkeypatch.setattr(
        pl,
        "reset_llm_circuit_breakers",
        lambda: reset_called.__setitem__("count", reset_called["count"] + 1) or 1,
    )

    async with db_ctx.factory() as session:
        created = await create_unified_import_job(
            session,
            user_id=db_ctx.user.id,
            course_id=db_ctx.course.id,
            sources=[{"source_id": db_ctx.src_asset.id, "role": "questions"}],
            options={"use_llm_parser": True, "extract_outline": True, "extract_problems": True, "extract_answers": False},
            session_factory=db_ctx.factory,
        )
    job_id = uuid.UUID(created["job_id"])
    await wait_for_unified_import_job(job_id)

    async with db_ctx.factory() as session:
        paused_job = await get_unified_import_job(session, user_id=db_ctx.user.id, job_id=job_id)
        assert paused_job["status"] == "paused"
        assert paused_job["pause_info"]["category"] == "quota_exhausted"
        assert paused_job["pause_info"]["status_code"] == 402
        assert paused_job["pause_info"]["saved_problems_count"] == 1
        # 不对外暴露 checkpoint 或 resolved_sources
        assert "checkpoint" not in paused_job
        assert "resolved_sources" not in paused_job

        center_task = (
            await session.execute(select(AgentTask).where(AgentTask.id == uuid.UUID(paused_job["center_task_id"])))
        ).scalar_one()
        assert center_task.status == "pending_approval"

    # 模拟用户充值后选择 retry_llm 续跑
    should_fail_second["fail"] = False
    async with db_ctx.factory() as session:
        resumed = await resume_unified_import_job(
            session,
            user_id=db_ctx.user.id,
            job_id=job_id,
            mode="retry_llm",
            session_factory=db_ctx.factory,
        )
        assert resumed["status"] == "running"
        assert reset_called["count"] == 1

    await wait_for_unified_import_job(job_id)

    async with db_ctx.factory() as session:
        done_job = await get_unified_import_job(session, user_id=db_ctx.user.id, job_id=job_id)
        assert done_job["status"] == "ready_for_review"
        # 第 1 个 span 未重跑，总题数正好 2 题，且调用总数 = 3（span1 + span2失败 + span2续跑）
        assert done_job["problem_count"] == 2
        assert call_count["n"] == 3
        assert done_job["diagnostic_log"] is not None


@pytest.mark.asyncio
async def test_pause_and_resume_fallback_rules_tags_degraded_items(db_ctx, monkeypatch):
    """用户选择 fallback_rules 续跑时保留已解析 LLM 题，剩余 span 降级规则并带诊断标记。"""
    from services.import_center import pipeline as pl

    async def _fake_classify(headings, **_kwargs):
        return HeadingClassification(
            exact_decisions={
                "## 第一节 函数": HeadingDecision(kind="chapter", chapter="第一节 函数"),
                "## 第二节 极限": HeadingDecision(kind="chapter", chapter="第二节 极限"),
            },
            cleaned_decisions={},
            chapter_by_norm_key={},
        )

    async def _fake_import(db, **kwargs):
        raw_text = kwargs.get("raw_text") or ""
        if "\\lim" in raw_text and kwargs.get("use_llm_parser"):
            raise LLMUnavailableError("402 Payment Required")
        return SimpleNamespace(
            preview_items=[
                {
                    "question": "1. 求极限" if "\\lim" in raw_text else "1. 求函数值",
                    "question_type": "mc",
                    "options": {"A": "1", "B": "2"},
                    "correct_answer": "A",
                }
            ],
            warnings=[],
            parser_used="llm" if kwargs.get("use_llm_parser") else "rules",
        )

    monkeypatch.setattr(pl, "classify_headings_with_llm", _fake_classify)
    monkeypatch.setattr(pl, "import_practice_problems", _fake_import)
    monkeypatch.setattr(
        pl,
        "get_llm_failure_snapshot",
        lambda *_a, **_kw: {"category": "quota_exhausted", "status_code": 402, "detail": "No quota"},
    )

    async with db_ctx.factory() as session:
        created = await create_unified_import_job(
            session,
            user_id=db_ctx.user.id,
            course_id=db_ctx.course.id,
            sources=[{"source_id": db_ctx.src_asset.id, "role": "questions"}],
            options={"use_llm_parser": True, "extract_outline": True, "extract_problems": True, "extract_answers": False},
            session_factory=db_ctx.factory,
        )
    job_id = uuid.UUID(created["job_id"])
    await wait_for_unified_import_job(job_id)

    async with db_ctx.factory() as session:
        await resume_unified_import_job(
            session,
            user_id=db_ctx.user.id,
            job_id=job_id,
            mode="fallback_rules",
            session_factory=db_ctx.factory,
        )
    await wait_for_unified_import_job(job_id)

    async with db_ctx.factory() as session:
        done_job = await get_unified_import_job(session, user_id=db_ctx.user.id, job_id=job_id)
        assert done_job["status"] == "ready_for_review"
        assert done_job["problem_count"] == 2
        assert "user_selected_rule_fallback_after_pause" in done_job["warnings"]
        diag = done_job["diagnostic_log"]
        assert diag["total_issues"] == 1
        assert diag["items"][0]["reason_code"] == "llm_degraded_to_rules"
