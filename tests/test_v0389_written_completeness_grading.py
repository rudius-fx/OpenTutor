"""v0.38.9：解答题「看中完整性」——有解析（公式、步骤）时不能只凭最终答案拿满分。

- grade_written_response：有 explanation 时跳过 exact 文本快路径，
  把 explanation 当作 Reference solution 传给结构化 rubric 判分；
- 有 Reference solution 时，每个采分点都要命中才算对（hit_count == len(points)）；
- 没解析的题保持原来的 fast path / 0.8 阈值不变。
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.diagnosis.structured_grader import grade_structured_answer
from services.practice.grading import grade_problem_answer


class _RecordingLLMClient:
    def __init__(self, payload: str):
        self.payload = payload
        self.calls: list[dict] = []

    async def chat(self, system_prompt: str, user_message: str, *, temperature: float | None = None):
        self.calls.append(
            {"system_prompt": system_prompt, "user_message": user_message, "temperature": temperature}
        )
        return self.payload, {}


def _problem(qtype: str = "calculation", *, explanation: str | None = None, correct_answer: str | None = "358.5 m"):
    ns = SimpleNamespace(
        id=uuid.uuid4(),
        question_type=qtype,
        question="若 Hub 再生比特流过程中会产生 1.535μs 延时，信号传播速度为 200m/μs，求最远距离。",
        options=None,
        correct_answer=correct_answer,
        is_archived=False,
        problem_metadata={},
    )
    if explanation is not None:
        ns.explanation = explanation
    return ns


HUB_EXPLANATION = (
    "公式：设 Hub 再生时延 t_hub、两站距离 D、传播速度 v，则 t_min=L_min/R=2D/v+t_hub，"
    "故 D=(t_min-t_hub)·v/2。解答：t_min=(64×8)/(100×10^6)=5.12 μs，"
    "D=((5.12-1.535)×200)/2=358.5 m。"
)


def _payload(hits: list[bool]) -> str:
    labels = ["公式 t_min=L_min/R=2D/v+t_hub", "代入 t_min=5.12μs、t_hub=1.535μs 的过程", "最终结果 358.5 m"]
    points = [
        {"id": f"p{i + 1}", "label": labels[i] if i < len(labels) else f"point {i + 1}", "hit": hit, "note": ""}
        for i, hit in enumerate(hits)
    ]
    return json.dumps(
        {"points": points, "quality_score": 0.8, "feedback": "判分反馈"},
        ensure_ascii=False,
    )


@pytest.mark.asyncio
async def test_structured_grader_requires_all_points_when_reference_solution_present():
    # 2/3 命中（0.667）——有 Reference solution 时判 incomplete
    client = _RecordingLLMClient(_payload([True, True, False]))
    verdict = await grade_structured_answer(
        question="求 Hub 最远距离",
        reference_answer="358.5 m",
        user_answer="358.5 m",
        question_type="calculation",
        reference_explanation=HUB_EXPLANATION,
        client=client,
    )
    assert verdict["result_score"] == pytest.approx(0.6667, abs=1e-4)
    assert verdict["is_correct"] is False

    # 同样的 2/3，没有 Reference solution（旧语义）仍然过 0.8 线？
    # 2/3=0.667<0.8 本来就不算对，所以这里用 4/5 对比更有意义（见下一条）
    client2 = _RecordingLLMClient(_payload([True, True, True]))
    verdict2 = await grade_structured_answer(
        question="求 Hub 最远距离",
        reference_answer="358.5 m",
        user_answer="公式……代入……得 358.5 m",
        question_type="calculation",
        reference_explanation=HUB_EXPLANATION,
        client=client2,
    )
    assert verdict2["is_correct"] is True


@pytest.mark.asyncio
async def test_structured_grader_five_points_four_hits_old_pass_new_all_required():
    hits5 = [True, True, True, True, False]
    payload = json.dumps(
        {
            "points": [{"id": f"p{i + 1}", "label": f"点{i + 1}", "hit": h, "note": ""} for i, h in enumerate(hits5)],
            "quality_score": 0.8,
        },
        ensure_ascii=False,
    )
    with_solution = await grade_structured_answer(
        question="计算题",
        reference_answer="x",
        user_answer="x",
        question_type="calculation",
        reference_explanation="参考解析……",
        client=_RecordingLLMClient(payload),
    )
    assert with_solution["result_score"] == pytest.approx(0.8)
    assert with_solution["is_correct"] is False  # 完整性：缺一个点不算过

    legacy = await grade_structured_answer(
        question="计算题", reference_answer="x", user_answer="x", question_type="calculation",
        client=_RecordingLLMClient(payload),
    )
    assert legacy["result_score"] == pytest.approx(0.8)
    assert legacy["is_correct"] is True  # 旧阈值语义不动


@pytest.mark.asyncio
async def test_structured_grader_prompt_contains_reference_solution():
    client = _RecordingLLMClient(_payload([True, True, True]))
    await grade_structured_answer(
        question="求 Hub 最远距离",
        reference_answer="358.5 m",
        user_answer="答",
        question_type="calculation",
        reference_explanation=HUB_EXPLANATION,
        client=client,
    )
    call = client.calls[0]
    assert "Reference solution" in call["user_message"]
    assert HUB_EXPLANATION in call["user_message"]
    assert "COMPLETENESS" in call["system_prompt"]
    assert "formula" in call["system_prompt"].lower()


@pytest.mark.asyncio
async def test_written_response_with_explanation_skips_exact_fast_path(monkeypatch):
    fake = AsyncMock(
        return_value={
            "is_correct": False,
            "result_score": 0.3333,
            "quality_score": 0.4,
            "feedback": "只有最终答案，没有公式和步骤",
            "judge_points": [
                {"id": "p1", "label": "公式", "hit": False, "note": "没写公式"},
                {"id": "p2", "label": "代入步骤", "hit": False, "note": "没写步骤"},
                {"id": "p3", "label": "最终结果 358.5 m", "hit": True, "note": "数值正确"},
            ],
            "judge_mode": "rubric_llm",
        }
    )
    monkeypatch.setattr("services.diagnosis.structured_grader.grade_structured_answer", fake)

    problem = _problem("calculation", explanation=HUB_EXPLANATION, correct_answer="358.5 m")
    # 学生的作答正好等于 correct_answer 的文本——旧逻辑会 deterministic 满分
    out = await grade_problem_answer(problem, "358.5 m", allow_llm=True)

    assert fake.await_count == 1
    kwargs = fake.await_args.kwargs
    assert kwargs["reference_explanation"] == HUB_EXPLANATION
    assert kwargs["question_type"] == "calculation"
    assert out.judge_mode == "rubric_llm"
    assert out.is_correct is False
    assert out.result_score == pytest.approx(0.3333)


@pytest.mark.asyncio
async def test_written_response_with_explanation_full_solution_passes(monkeypatch):
    fake = AsyncMock(
        return_value={
            "is_correct": True,
            "result_score": 1.0,
            "quality_score": 0.9,
            "feedback": "公式、步骤、结果齐全",
            "judge_points": [
                {"id": "p1", "label": "公式", "hit": True, "note": ""},
                {"id": "p2", "label": "代入步骤", "hit": True, "note": ""},
                {"id": "p3", "label": "最终结果", "hit": True, "note": ""},
            ],
            "judge_mode": "rubric_llm",
        }
    )
    monkeypatch.setattr("services.diagnosis.structured_grader.grade_structured_answer", fake)
    problem = _problem("calculation", explanation=HUB_EXPLANATION, correct_answer="358.5 m")
    out = await grade_problem_answer(
        problem,
        "公式 t_min=L_min/R=2D/v+t_hub，代入得 t_min=5.12μs，D=((5.12-1.535)×200)/2=358.5 m",
        allow_llm=True,
    )
    assert out.is_correct is True
    assert out.judge_mode == "rubric_llm"


@pytest.mark.asyncio
async def test_written_response_without_explanation_keeps_exact_match_fast_path(monkeypatch):
    async def _boom(**_kwargs):
        raise AssertionError("LLM should not be called for exact match without explanation")

    monkeypatch.setattr("services.diagnosis.structured_grader.grade_structured_answer", _boom)
    out = await grade_problem_answer(
        _problem("calculation", correct_answer="255.255.248.0"), "255.255.248.0", allow_llm=True
    )
    assert out.judge_mode == "deterministic"
    assert out.is_correct is True
