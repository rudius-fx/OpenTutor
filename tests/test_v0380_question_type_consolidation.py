"""v0.38.0 题型收敛（6 题型 + 解答题分级判分 + manual 防污染）与导入诊断日志回归测试。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from schemas.exam_paper import ExamPaperSectionInput, ExamTemplateSectionSpec
from services.import_center.diagnostics import build_import_diagnostic_log
from services.import_center.qa_matcher import AnswerEntry, match_questions_with_answers
from services.practice.annotation import normalize_problem_annotation
from services.practice.grading import grade_problem_answer
from services.practice.question_types import (
    expand_question_type_aliases,
    expand_question_types_aliases,
    get_default_type_order,
    normalize_question_type,
)


def _fake_problem(
    qtype: str,
    *,
    question: str = "计算链路传播时延",
    correct_answer: str | None = "10ms",
    metadata: dict | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        question_type=qtype,
        question=question,
        options=None,
        correct_answer=correct_answer,
        is_archived=False,
        problem_metadata=metadata or {},
    )


def test_six_canonical_question_types_and_alias_expansion():
    assert get_default_type_order() == (
        "tf",
        "mc",
        "select_all",
        "fill_blank",
        "short_answer",
        "coding",
    )
    assert normalize_question_type("calculation") == "short_answer"
    assert normalize_question_type("calc") == "short_answer"
    assert normalize_question_type("free_response") == "short_answer"
    assert normalize_question_type("matching") == "fill_blank"
    assert normalize_question_type("ordering") == "fill_blank"

    assert expand_question_type_aliases("short_answer") == {
        "short_answer",
        "calculation",
        "calc",
        "free_response",
    }
    assert expand_question_type_aliases("calculation") == {
        "short_answer",
        "calculation",
        "calc",
        "free_response",
    }
    assert expand_question_type_aliases("fill_blank") == {
        "fill_blank",
        "matching",
        "ordering",
    }
    assert set(expand_question_types_aliases(["short_answer", "mc"])) == {
        "short_answer",
        "calculation",
        "calc",
        "free_response",
        "mc",
    }


def test_legacy_exam_template_and_paper_section_schemas_do_not_500():
    sec1 = ExamTemplateSectionSpec(title="计算题", question_type="calculation", count=3)
    assert sec1.question_type == "short_answer"
    sec2 = ExamTemplateSectionSpec(title="解答题", question_type="free_response", count=2)
    assert sec2.question_type == "short_answer"
    sec3 = ExamPaperSectionInput(title="配对题", question_type="matching")
    assert sec3.question_type == "fill_blank"

    norm = normalize_problem_annotation(
        {"question_type": "calculation", "question": "求极限", "correct_answer": "1"},
        title="高数",
    )
    assert norm["question_type"] == "short_answer"


@pytest.mark.asyncio
async def test_written_response_four_tier_grading_matrix(monkeypatch):
    # 1. 无参考答案 -> manual（不误判 deterministic 错题）
    out_no_ref = await grade_problem_answer(
        _fake_problem("short_answer", correct_answer=None),
        "我的推导步骤",
        allow_llm=True,
    )
    assert out_no_ref.judge_mode == "manual"
    assert out_no_ref.is_correct is False
    assert "no_reference_answer" in out_no_ref.warnings

    # 2. 空作答 -> deterministic 0 分
    out_empty = await grade_problem_answer(
        _fake_problem("calculation", correct_answer="10ms"),
        "   ",
        allow_llm=True,
    )
    assert out_empty.judge_mode == "deterministic"
    assert out_empty.is_correct is False

    # 3. 精确文本快路径 -> 零 LLM 直接满分
    called = False

    async def _boom(**_kwargs):
        nonlocal called
        called = True
        raise AssertionError("LLM should not be called")

    monkeypatch.setattr("services.diagnosis.structured_grader.grade_structured_answer", _boom)
    out_exact = await grade_problem_answer(
        _fake_problem("calculation", correct_answer="255.255.248.0"),
        "255.255.248.0",
        allow_llm=True,
    )
    assert out_exact.judge_mode == "deterministic"
    assert out_exact.is_correct is True
    assert called is False

    # 4. 访客 / allow_llm=False -> 严格短路返回 manual，绝不调用 LLM
    out_guest = await grade_problem_answer(
        _fake_problem("short_answer", correct_answer="O(n log n)"),
        "平均时间复杂度是 n log n",
        allow_llm=False,
    )
    assert out_guest.judge_mode == "manual"
    assert "llm_grading_disabled" in out_guest.warnings
    assert called is False

    # 5. allow_llm=True 正常采分点判分
    monkeypatch.setattr(
        "services.diagnosis.structured_grader.grade_structured_answer",
        AsyncMock(
            return_value={
                "is_correct": True,
                "result_score": 1.0,
                "quality_score": 0.9,
                "feedback": "步骤完整",
                "judge_points": [{"id": "p1", "label": "公式", "hit": True, "note": "正确"}],
                "judge_mode": "rubric_llm",
            }
        ),
    )
    out_llm = await grade_problem_answer(
        _fake_problem("calculation", correct_answer="T = L/R + d/v = 10ms"),
        "发送时延加传播时延等于 10ms",
        allow_llm=True,
    )
    assert out_llm.judge_mode == "rubric_llm"
    assert out_llm.is_correct is True
    assert out_llm.result_score == 1.0

    # 6. LLM 异常降级 -> manual（不硬判错）
    monkeypatch.setattr(
        "services.diagnosis.structured_grader.grade_structured_answer",
        AsyncMock(side_effect=RuntimeError("timeout")),
    )
    out_fallback = await grade_problem_answer(
        _fake_problem("short_answer", correct_answer="TCP 三次握手"),
        "SYN -> SYN-ACK -> ACK",
        allow_llm=True,
    )
    assert out_fallback.judge_mode == "manual"
    assert "structured_grading_unavailable" in out_fallback.warnings


def test_qa_matcher_cross_bucket_short_answer_and_calculation():
    problems = [
        {
            "question_no": "1",
            "chapter_hint": "第一章 物理层",
            "sub_group": "basic",
            "section_type": "short_answer",
            "question_type": "short_answer",
            "question": "计算信道极限速率。",
            "correct_answer": None,
        },
        {
            "question_no": "2",
            "chapter_hint": "第二章 数据链路层",
            "sub_group": None,
            "section_type": "short_answer",
            "question_type": "short_answer",
            "question": "求最小帧长。",
            "correct_answer": None,
        },
    ]
    answers = [
        AnswerEntry("第一章 物理层", "物理层", "1", "C = 20Mbps", "香农公式", "calculation", "basic"),
        AnswerEntry("第二章 数据链路层", "数据链路层", "2", "64B", "CSMA/CD", "calculation", None),
    ]
    matched, report, _ = match_questions_with_answers(problems, answers)
    assert report["matched_count"] == 2
    assert matched[0]["correct_answer"] == "C = 20Mbps"
    assert matched[1]["correct_answer"] == "64B"


def test_diagnostics_missing_options_and_no_answer_extracted_without_pool():
    problems = [
        {
            "question_no": "1",
            "_question_no_inferred": True,
            "question_type": "mc",
            "options": {},
            "question": "缺选项单选",
            "correct_answer": "A",
        },
        {
            "question_no": "2",
            "_question_no_inferred": True,
            "question_type": "short_answer",
            "question": "无答案且无原题号的计算题",
            "correct_answer": None,
        },
        {
            "question_no": "3",
            "question_type": "short_answer",
            "question": "完整解答题",
            "correct_answer": "10ms",
        },
    ]
    log = build_import_diagnostic_log(problems, answers=[])
    assert log["total_issues"] == 2
    by_idx = {it["index"]: it["reason_code"] for it in log["items"]}
    # 无答案池时第 2 题应归因为 no_answer_extracted，绝不误报 missing_question_no
    assert by_idx == {1: "missing_options", 2: "no_answer_extracted"}


def test_split_json_for_llm_chunks_preserves_complete_objects():
    import json as _json
    from services.practice.importer import _split_json_for_llm_chunks

    payload = {
        "name": "第三方题库",
        "questions": [
            {
                "id": f"q{i}",
                "number": str(i),
                "type": "single",
                "question": f"第 {i} 题题干内容" + ("x" * 60),
                "options": {"A": "选项A", "B": "选项B"},
                "answer": ["B"],
                "analysis": "选 B。",
            }
            for i in range(1, 7)
        ],
    }
    chunks = _split_json_for_llm_chunks(_json.dumps(payload, ensure_ascii=False), max_chars=450)
    assert len(chunks) >= 2
    reconstructed = []
    for ch in chunks:
        parsed = _json.loads(ch)
        assert isinstance(parsed, list)
        reconstructed.extend(parsed)
    assert [it["id"] for it in reconstructed] == [f"q{i}" for i in range(1, 7)]


@pytest.mark.asyncio
async def test_detect_auto_role_uses_llm_on_content_not_filename(monkeypatch):
    from services.import_center.pipeline import _detect_auto_role, _detect_auto_role_with_llm

    md_content = (
        "# 计算机网络（作业9）100题整理与解析\n\n"
        "## 一、答案速查表\n| 1 | 2 |\n| B | A |\n\n"
        "## 二、题目与解析\n"
        "1. 以下关于网络体系结构描述错误的是？\n"
        "A. 层次模型\nB. 必须遵循 OSI\nC. 抽象\nD. 精确定义\n"
        "答案：B\n解析：TCP/IP 也是体系结构。\n"
    )
    # 1. LLM 路径按内容判定为 questions
    fake_client = SimpleNamespace(
        provider_name="openai",
        chat=AsyncMock(return_value=('{"role": "questions", "reason": "contains full stems and options"}', {})),
    )
    monkeypatch.setattr("services.llm.router.get_llm_client", lambda: fake_client)
    role_llm = await _detect_auto_role_with_llm("计网作业9_100题整理与解析.md", md_content, use_llm_parser=True)
    assert role_llm == "questions"
    fake_client.chat.assert_awaited_once()

    # 2. 即使规则降级，含选项的“解析”文档也不再被文件名误杀为纯答案册
    assert _detect_auto_role("计网作业9_100题整理与解析.md", md_content) == "questions"


