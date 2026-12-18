"""各题型判分器实现（保持 LLM 判分函数延迟导入，确保既有单测 monkeypatch 100% 兼容）。"""

from __future__ import annotations

import logging

from libs.exceptions import LLMUnavailableError
from models.practice import PracticeProblem
from services.practice.answers import grade_select_all_answer, grade_text_answer
from services.practice.annotation import normalize_question_options
from services.practice.question_types.base import GradeOutcome

logger = logging.getLogger(__name__)


async def grade_deterministic_text(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """确定性文本/选项判分（mc / tf / matching / ordering 及未知题型兜底）。"""
    _ = (problem, allow_llm)
    if not reference_answer:
        return GradeOutcome(is_correct=False)
    is_correct = grade_text_answer(user_answer, reference_answer, numeric=False)
    return GradeOutcome(is_correct=is_correct)


async def grade_select_all(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """顺序无关多选判分（select_all）。"""
    _ = allow_llm
    is_correct = grade_select_all_answer(
        user_answer,
        reference_answer,
        normalize_question_options(problem.options),
    )
    return GradeOutcome(is_correct=is_correct)


async def grade_text_with_optional_semantic(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """填空/简答判分：数值快速路径 + 精确匹配 + 可选轻量 LLM 语义等价判分。"""
    warnings: list[str] = []
    if not reference_answer:
        return GradeOutcome(is_correct=False, warnings=warnings)

    is_numeric_text = (
        isinstance(problem.problem_metadata, dict)
        and problem.problem_metadata.get("answer_type") == "number"
    )
    is_correct = grade_text_answer(
        user_answer,
        reference_answer,
        numeric=is_numeric_text,
    )

    if allow_llm and not is_correct and not is_numeric_text and user_answer.strip():
        try:
            # 延迟导入保持与既有单测 patch("services.diagnosis.text_grader.grade_text_answer_semantic") 兼容
            from services.diagnosis.text_grader import grade_text_answer_semantic

            semantic_verdict = await grade_text_answer_semantic(
                question=problem.question,
                reference_answer=reference_answer,
                user_answer=user_answer,
                question_type=problem.question_type,
            )
            return GradeOutcome(
                is_correct=bool(semantic_verdict["is_correct"]),
                warnings=warnings,
                feedback=semantic_verdict.get("feedback") or semantic_verdict.get("reason"),
            )
        except LLMUnavailableError:
            warnings.append("semantic_grading_unavailable")
        except Exception:
            logger.warning("Semantic text grading failed (fallback to exact match)", exc_info=True)
            warnings.append("semantic_grading_unavailable")

    return GradeOutcome(is_correct=is_correct, warnings=warnings)


async def grade_coding(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """编程题判分（访客/零 LLM 模式下拒绝调用模型并返回告警）。"""
    warnings: list[str] = []
    if not allow_llm:
        warnings.append("llm_grading_disabled")
        return GradeOutcome(is_correct=False, warnings=warnings)

    # 延迟导入保持与既有单测 patch("services.diagnosis.coding_grader.grade_coding_answer") 100% 兼容
    from services.diagnosis.coding_grader import grade_coding_answer

    grading_result = await grade_coding_answer(
        question=problem.question,
        reference_answer=reference_answer,
        user_code=user_answer,
    )
    return GradeOutcome(
        is_correct=bool(grading_result["is_correct"]),
        warnings=warnings,
        feedback=grading_result.get("feedback"),
    )


async def grade_ungradable(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """主观解答题兜底（默认由人工/自评分，不走自动判分）。"""
    _ = (problem, user_answer, reference_answer, allow_llm)
    return GradeOutcome(is_correct=False)
