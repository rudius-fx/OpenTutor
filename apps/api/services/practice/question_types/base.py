"""题型注册表基础契约：GradeOutcome、GraderFn 与 QuestionTypeSpec。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from models.practice import PracticeProblem


@dataclass(frozen=True)
class GradeOutcome:
    is_correct: bool
    warnings: list[str] = field(default_factory=list)
    feedback: str | None = None
    result_score: float | None = None
    quality_score: float | None = None
    judge_points: list[dict[str, Any]] | None = None
    judge_mode: str | None = None


class GraderFn(Protocol):
    async def __call__(
        self,
        problem: PracticeProblem,
        user_answer: str,
        *,
        reference_answer: str,
        allow_llm: bool,
    ) -> GradeOutcome: ...


@dataclass(frozen=True)
class QuestionTypeSpec:
    """单一真相题型规格定义，供判分、题库排序、轮次/考试准入、耗时估算与防泄题共用。"""

    canonical: str
    aliases: tuple[str, ...]
    supports_auto_grading: bool
    requires_reference_answer: bool
    requires_llm_grading: bool
    exam_paper_eligible: bool
    default_order_rank: int
    default_points: float
    default_section_title: str
    est_seconds: int
    grader: GraderFn
