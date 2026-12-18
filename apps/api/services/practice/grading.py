"""练习题与错题重做统一判分器。

供 ``routers/quiz_submission.py`` 与 ``routers/wrong_answers.py`` 共用，统一处理：
- coding（LLM 读代码判分，延迟导入以兼容单测 monkeypatch）
- select_all（顺序无关多选判分）
- mc / tf / matching / 数值型填空与简答（确定性快速判分）
- 非数值型 fill_blank / short_answer（精确快速路径 + 轻量 LLM 语义等价判分，异常优雅降级）
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging

from libs.exceptions import LLMUnavailableError
from models.practice import PracticeProblem
from services.practice.answers import grade_select_all_answer, grade_text_answer
from services.practice.annotation import normalize_question_options

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GradeOutcome:
    is_correct: bool
    warnings: list[str] = field(default_factory=list)
    feedback: str | None = None


async def grade_problem_answer(
    problem: PracticeProblem,
    user_answer: str,
    *,
    fallback_reference_answer: str | None = None,
    allow_llm: bool = True,
) -> GradeOutcome:
    """按题型统一判分（不修改数据库状态，适合在开启写事务前调用）。"""
    warnings: list[str] = []
    reference_answer = (problem.correct_answer or "").strip() or (fallback_reference_answer or "").strip()

    if problem.question_type == "coding":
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

    if problem.question_type == "select_all":
        is_correct = grade_select_all_answer(
            user_answer,
            reference_answer,
            normalize_question_options(problem.options),
        )
        return GradeOutcome(is_correct=is_correct, warnings=warnings)

    if not reference_answer:
        return GradeOutcome(is_correct=False, warnings=warnings)

    is_numeric_text = (
        problem.question_type in {"short_answer", "fill_blank"}
        and isinstance(problem.problem_metadata, dict)
        and problem.problem_metadata.get("answer_type") == "number"
    )
    is_correct = grade_text_answer(
        user_answer,
        reference_answer,
        numeric=is_numeric_text,
    )

    # 填空/简答非数值题：精确匹配未命中时调用轻量 LLM 做语义等价判别（访客模式 allow_llm=False 禁用）
    if (
        allow_llm
        and not is_correct
        and not is_numeric_text
        and problem.question_type in {"short_answer", "fill_blank"}
        and user_answer.strip()
    ):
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
