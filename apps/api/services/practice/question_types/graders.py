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
        return GradeOutcome(
            is_correct=False,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="deterministic",
        )
    is_correct = grade_text_answer(user_answer, reference_answer, numeric=False)
    score = 1.0 if is_correct else 0.0
    return GradeOutcome(
        is_correct=is_correct,
        result_score=score,
        quality_score=score,
        judge_mode="deterministic",
    )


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
    score = 1.0 if is_correct else 0.0
    return GradeOutcome(
        is_correct=is_correct,
        result_score=score,
        quality_score=score,
        judge_mode="deterministic",
    )


async def grade_text_with_optional_semantic(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """填空/简答判分：数值快速路径 + 精确匹配 + 可选轻量 LLM 结构化/语义等价判分。"""
    warnings: list[str] = []
    if not reference_answer:
        return GradeOutcome(
            is_correct=False,
            warnings=warnings,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="deterministic",
        )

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
            verdict_ok = bool(semantic_verdict["is_correct"])
            res_score = semantic_verdict.get("result_score")
            if res_score is None:
                res_score = 1.0 if verdict_ok else 0.0
            qual_score = semantic_verdict.get("quality_score")
            if qual_score is None:
                qual_score = res_score
            points = semantic_verdict.get("judge_points")
            j_mode = semantic_verdict.get("judge_mode") or (
                "rubric_llm" if points else "semantic_llm"
            )
            return GradeOutcome(
                is_correct=verdict_ok,
                warnings=warnings,
                feedback=semantic_verdict.get("feedback") or semantic_verdict.get("reason"),
                result_score=float(res_score),
                quality_score=float(qual_score),
                judge_points=points,
                judge_mode=str(j_mode),
            )
        except LLMUnavailableError:
            warnings.append("semantic_grading_unavailable")
        except Exception:
            logger.warning("Semantic text grading failed (fallback to exact match)", exc_info=True)
            warnings.append("semantic_grading_unavailable")

    score = 1.0 if is_correct else 0.0
    return GradeOutcome(
        is_correct=is_correct,
        warnings=warnings,
        result_score=score,
        quality_score=score,
        judge_mode="deterministic",
    )


async def grade_written_response(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """解答题统一 4 档分级判分器（合并原简答/计算/free_response）。

    1. 无参考答案 -> manual 自评（不误判错、不空跑 LLM）；
    2. 空作答 -> deterministic 0 分；
    3. 数值或精确文本快速命中 -> deterministic 满分（零 LLM 消耗）；
       **例外**：题目有解析（公式 + 步骤）时，「完整性」优先——只报最终数值不算完，
       跳过 exact 快路径，改由解析当 Reference solution 的 rubric 判分；
    4. allow_llm=False 或 LLM 不可用 -> manual 降级对照参考答案；
       allow_llm=True -> temperature=0 结构化采分点打勾判分（rubric_llm），
       有解析时要求每个采分点都命中（公式/步骤缺一不可）。
    """
    warnings: list[str] = []
    if not (reference_answer or "").strip():
        warnings.append("no_reference_answer")
        return GradeOutcome(
            is_correct=False,
            warnings=warnings,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="manual",
        )

    if not (user_answer or "").strip():
        return GradeOutcome(
            is_correct=False,
            warnings=warnings,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="deterministic",
        )

    is_numeric_text = (
        isinstance(problem.problem_metadata, dict)
        and problem.problem_metadata.get("answer_type") == "number"
    )
    if is_numeric_text:
        is_num_ok = grade_text_answer(user_answer, reference_answer, numeric=True)
        score = 1.0 if is_num_ok else 0.0
        return GradeOutcome(
            is_correct=is_num_ok,
            warnings=warnings,
            result_score=score,
            quality_score=score,
            judge_mode="deterministic",
        )

    # 解答题看中「完整性」：有解析（公式 + 步骤）时，不能只因为学生报出的最终
    # 数值与 correct_answer 字面相等就给满分——那等于把解答题当填空题判。
    # 这类题跳过 exact 快路径，统一交给 rubric 判分（解析作为 Reference solution）。
    explanation_text = (getattr(problem, "explanation", None) or "").strip()

    if not explanation_text and grade_text_answer(user_answer, reference_answer, numeric=False):
        return GradeOutcome(
            is_correct=True,
            warnings=warnings,
            result_score=1.0,
            quality_score=1.0,
            judge_mode="deterministic",
        )

    if not allow_llm:
        warnings.append("llm_grading_disabled")
        return GradeOutcome(
            is_correct=False,
            warnings=warnings,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="manual",
        )

    try:
        from services.diagnosis.structured_grader import grade_structured_answer

        verdict = await grade_structured_answer(
            question=problem.question,
            reference_answer=reference_answer,
            user_answer=user_answer,
            question_type=str(getattr(problem, "question_type", None) or "short_answer"),
            reference_explanation=explanation_text or None,
        )
        verdict_ok = bool(verdict["is_correct"])
        res_score = float(verdict.get("result_score", 1.0 if verdict_ok else 0.0))
        qual_score = float(verdict.get("quality_score", res_score))
        return GradeOutcome(
            is_correct=verdict_ok,
            warnings=warnings,
            feedback=verdict.get("feedback"),
            result_score=res_score,
            quality_score=qual_score,
            judge_points=verdict.get("judge_points"),
            judge_mode=str(verdict.get("judge_mode") or "rubric_llm"),
        )
    except LLMUnavailableError:
        warnings.append("structured_grading_unavailable")
    except Exception:
        logger.warning("Structured written-response grading failed (fallback to manual)", exc_info=True)
        warnings.append("structured_grading_unavailable")

    return GradeOutcome(
        is_correct=False,
        warnings=warnings,
        result_score=0.0,
        quality_score=0.0,
        judge_mode="manual",
    )


async def grade_calculation(
    problem: PracticeProblem,
    user_answer: str,
    *,
    reference_answer: str,
    allow_llm: bool,
) -> GradeOutcome:
    """历史兼容别名：转发至统一解答题分级判分器。"""
    return await grade_written_response(
        problem,
        user_answer,
        reference_answer=reference_answer,
        allow_llm=allow_llm,
    )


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
        return GradeOutcome(
            is_correct=False,
            warnings=warnings,
            result_score=0.0,
            quality_score=0.0,
            judge_mode="deterministic",
        )

    # 延迟导入保持与既有单测 patch("services.diagnosis.coding_grader.grade_coding_answer") 100% 兼容
    from services.diagnosis.coding_grader import grade_coding_answer

    grading_result = await grade_coding_answer(
        question=problem.question,
        reference_answer=reference_answer,
        user_code=user_answer,
    )
    is_correct = bool(grading_result["is_correct"])
    score = 1.0 if is_correct else 0.0
    return GradeOutcome(
        is_correct=is_correct,
        warnings=warnings,
        feedback=grading_result.get("feedback"),
        result_score=score,
        quality_score=score,
        judge_mode="coding_llm",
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
    return GradeOutcome(
        is_correct=False,
        result_score=0.0,
        quality_score=0.0,
        judge_mode="manual",
    )
