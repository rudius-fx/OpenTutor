"""练习题与错题重做统一判分入口（委托至 P3 题型注册表 ``services.practice.question_types``）。

保留 ``GradeOutcome`` 与 ``grade_problem_answer`` 导出路径，确保与既有调用方及单测 100% 兼容。
"""

from __future__ import annotations

from models.practice import PracticeProblem
from services.practice.question_types import GradeOutcome, get_question_type_spec


async def grade_problem_answer(
    problem: PracticeProblem,
    user_answer: str,
    *,
    fallback_reference_answer: str | None = None,
    allow_llm: bool = True,
) -> GradeOutcome:
    """按题型注册表统一判分（不修改数据库状态，适合在开启写事务前调用）。"""
    reference_answer = (problem.correct_answer or "").strip() or (fallback_reference_answer or "").strip()
    spec = get_question_type_spec(problem.question_type)
    return await spec.grader(
        problem,
        user_answer,
        reference_answer=reference_answer,
        allow_llm=allow_llm,
    )


__all__ = ["GradeOutcome", "grade_problem_answer"]
