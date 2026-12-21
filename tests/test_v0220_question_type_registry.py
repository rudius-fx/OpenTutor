"""v0.22.0 P3 后端题型注册表单元测试与判分派发兼容验证。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from services.practice.grading import GradeOutcome, grade_problem_answer
from services.practice.question_types import (
    DEFAULT_EST_SECONDS,
    get_default_type_order,
    get_est_seconds,
    get_question_type_spec,
    is_auto_gradable_problem,
    list_question_type_specs,
    normalize_question_type,
)


def _fake_problem(
    question_type: str,
    *,
    correct_answer: str | None = "A",
    options: dict[str, str] | None = None,
    is_archived: bool = False,
    problem_metadata: dict | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        question_type=question_type,
        question="Sample question",
        options=options,
        correct_answer=correct_answer,
        is_archived=is_archived,
        problem_metadata=problem_metadata or {},
    )


def test_alias_normalization_and_unknown_fallback():
    assert normalize_question_type("true_false") == "tf"
    assert normalize_question_type("TRUE_FALSE") == "tf"
    assert normalize_question_type("code_external") == "coding"
    assert normalize_question_type("mc") == "mc"
    assert normalize_question_type("  ") == "unknown"
    assert normalize_question_type("future_type") == "future_type"

    tf_spec = get_question_type_spec("true_false")
    assert tf_spec.canonical == "tf"
    assert tf_spec.est_seconds == 20

    code_spec = get_question_type_spec("code_external")
    assert code_spec.canonical == "coding"
    assert code_spec.est_seconds == 300
    assert code_spec.requires_llm_grading is True
    assert code_spec.requires_reference_answer is False

    unknown_spec = get_question_type_spec("future_type")
    assert unknown_spec.canonical == "unknown"
    assert unknown_spec.est_seconds == DEFAULT_EST_SECONDS
    assert unknown_spec.supports_auto_grading is True


def test_est_seconds_and_order_baseline():
    assert get_est_seconds("tf") == 20
    assert get_est_seconds("true_false") == 20
    assert get_est_seconds("mc") == 45
    assert get_est_seconds("select_all") == 60
    assert get_est_seconds("fill_blank") == 60
    assert get_est_seconds("matching") == 60
    assert get_est_seconds("ordering") == 60
    assert get_est_seconds("short_answer") == 150
    assert get_est_seconds("calculation") == 150
    assert get_est_seconds("calc") == 150
    assert get_est_seconds("coding") == 300
    assert get_est_seconds("code_external") == 300
    assert get_est_seconds("free_response") == 150
    assert get_est_seconds("nonexistent") == 60

    order = get_default_type_order()
    assert order == (
        "tf",
        "mc",
        "select_all",
        "fill_blank",
        "short_answer",
        "coding",
    )
    assert len(list_question_type_specs()) == 6


def test_is_auto_gradable_problem_matrix():
    assert is_auto_gradable_problem(_fake_problem("mc", correct_answer="A")) is True
    assert is_auto_gradable_problem(_fake_problem("mc", correct_answer="")) is False
    assert is_auto_gradable_problem(_fake_problem("mc", is_archived=True)) is False
    # v0.38.0：free_response / calculation 已归并至 short_answer（「解答题」），允许进入分级判分/自评
    assert is_auto_gradable_problem(_fake_problem("free_response", correct_answer="rubric")) is True
    assert is_auto_gradable_problem(_fake_problem("short_answer", correct_answer="")) is True

    # coding / code_external：允许 LLM 时可无参考答案；零 LLM（访客）时禁止
    assert is_auto_gradable_problem(_fake_problem("coding", correct_answer=""), allow_llm=True) is True
    assert is_auto_gradable_problem(_fake_problem("code_external", correct_answer=""), allow_llm=True) is True
    assert is_auto_gradable_problem(_fake_problem("coding", correct_answer="ans"), allow_llm=False) is False
    assert is_auto_gradable_problem(_fake_problem("code_external", correct_answer="ans"), allow_llm=False) is False


@pytest.mark.asyncio
async def test_grade_problem_answer_dispatches_via_registry_and_preserves_monkeypatch(monkeypatch):
    # 1. mc / true_false 确定性判分
    out_mc = await grade_problem_answer(_fake_problem("mc", correct_answer="A"), "a")
    assert isinstance(out_mc, GradeOutcome)
    assert out_mc.is_correct is True

    out_tf = await grade_problem_answer(_fake_problem("true_false", correct_answer="True"), "true")
    assert out_tf.is_correct is True

    # 2. select_all 顺序无关
    out_sa = await grade_problem_answer(
        _fake_problem("select_all", correct_answer="A,C", options={"A": "1", "B": "2", "C": "3"}),
        "C,A",
    )
    assert out_sa.is_correct is True

    # 3. coding 保持 monkeypatch 兼容与 allow_llm=False 拦截
    called = {"coding": 0, "text": 0}

    async def _fake_coding_grader(**kwargs):
        called["coding"] += 1
        return {"is_correct": True, "feedback": "LGTM"}

    async def _fake_text_grader(**kwargs):
        called["text"] += 1
        return {"is_correct": True, "feedback": "Semantically equal"}

    monkeypatch.setattr("services.diagnosis.coding_grader.grade_coding_answer", _fake_coding_grader)
    monkeypatch.setattr("services.diagnosis.text_grader.grade_text_answer_semantic", _fake_text_grader)

    out_code_off = await grade_problem_answer(_fake_problem("code_external"), "int main(){}", allow_llm=False)
    assert out_code_off.is_correct is False
    assert "llm_grading_disabled" in out_code_off.warnings
    assert called["coding"] == 0

    out_code_on = await grade_problem_answer(_fake_problem("code_external"), "int main(){}", allow_llm=True)
    assert out_code_on.is_correct is True
    assert out_code_on.feedback == "LGTM"
    assert called["coding"] == 1

    # 4. fill_blank 语义判分仅在 allow_llm=True 触发
    out_fill_off = await grade_problem_answer(
        _fake_problem("fill_blank", correct_answer="struct"),
        "structure keyword",
        allow_llm=False,
    )
    assert out_fill_off.is_correct is False
    assert called["text"] == 0

    out_fill_on = await grade_problem_answer(
        _fake_problem("fill_blank", correct_answer="struct"),
        "structure keyword",
        allow_llm=True,
    )
    assert out_fill_on.is_correct is True
    assert called["text"] == 1
