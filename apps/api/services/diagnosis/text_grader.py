"""填空题与简答题语义等价判分器（精确快速路径之后的 LLM 结构化/语义判别层）。

保留本地 ``get_llm_client()`` 调用路径以确保既有单测对
``services.diagnosis.text_grader.get_llm_client`` 的 monkeypatch 100% 兼容，
并将实际判分委托给 ``structured_grader.grade_structured_answer``（temperature=0 + 逐条打勾 + 旧格式平滑兼容）。
"""

from __future__ import annotations

from libs.exceptions import LLMUnavailableError
from services.diagnosis.structured_grader import (
    DEFAULT_STRUCTURED_GRADING_TIMEOUT_SECONDS,
    grade_structured_answer,
)
from services.llm.router import get_llm_client

DEFAULT_TEXT_GRADING_TIMEOUT_SECONDS = DEFAULT_STRUCTURED_GRADING_TIMEOUT_SECONDS


async def grade_text_answer_semantic(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
    question_type: str = "short_answer",
    timeout_seconds: float = DEFAULT_TEXT_GRADING_TIMEOUT_SECONDS,
) -> dict:
    """用真实 LLM 判断填空/简答作答是否与参考答案语义等价（支持逐条采分点结构化返回）。"""
    if not (user_answer or "").strip():
        return {
            "is_correct": False,
            "result_score": 0.0,
            "quality_score": 0.0,
            "judge_points": None,
            "judge_mode": "deterministic",
            "feedback": "Empty answer.",
        }

    try:
        client = get_llm_client()
    except Exception as exc:
        raise LLMUnavailableError("Semantic text grading requires a configured LLM provider.") from exc

    if getattr(client, "provider_name", None) == "mock":
        raise LLMUnavailableError("Semantic text grading requires a real LLM provider.")

    return await grade_structured_answer(
        question=question,
        reference_answer=reference_answer,
        user_answer=user_answer,
        question_type=question_type,
        timeout_seconds=timeout_seconds,
        client=client,
    )
