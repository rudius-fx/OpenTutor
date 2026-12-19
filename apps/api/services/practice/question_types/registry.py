"""P3 后端统一题型注册表（Single Source of Truth）。"""

from __future__ import annotations

from models.practice import PracticeProblem
from services.practice.question_types.base import QuestionTypeSpec
from services.practice.question_types.graders import (
    grade_calculation,
    grade_coding,
    grade_deterministic_text,
    grade_select_all,
    grade_text_with_optional_semantic,
    grade_ungradable,
)

DEFAULT_EST_SECONDS = 60

_SPECS: tuple[QuestionTypeSpec, ...] = (
    QuestionTypeSpec(
        canonical="tf",
        aliases=("true_false",),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=0,
        default_points=1.0,
        default_section_title="判断题",
        est_seconds=20,
        grader=grade_deterministic_text,
    ),
    QuestionTypeSpec(
        canonical="mc",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=1,
        default_points=2.0,
        default_section_title="单选题",
        est_seconds=45,
        grader=grade_deterministic_text,
    ),
    QuestionTypeSpec(
        canonical="select_all",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=2,
        default_points=3.0,
        default_section_title="多选题",
        est_seconds=60,
        grader=grade_select_all,
    ),
    QuestionTypeSpec(
        canonical="fill_blank",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=3,
        default_points=2.0,
        default_section_title="填空题",
        est_seconds=60,
        grader=grade_text_with_optional_semantic,
    ),
    QuestionTypeSpec(
        canonical="matching",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=4,
        default_points=4.0,
        default_section_title="配对题",
        est_seconds=90,
        grader=grade_deterministic_text,
    ),
    QuestionTypeSpec(
        canonical="ordering",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=5,
        default_points=4.0,
        default_section_title="排序题",
        est_seconds=90,
        grader=grade_deterministic_text,
    ),
    QuestionTypeSpec(
        canonical="short_answer",
        aliases=(),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=6,
        default_points=6.0,
        default_section_title="简答题",
        est_seconds=120,
        grader=grade_text_with_optional_semantic,
    ),
    QuestionTypeSpec(
        canonical="calculation",
        aliases=("calc",),
        supports_auto_grading=True,
        requires_reference_answer=True,
        requires_llm_grading=True,
        exam_paper_eligible=True,
        default_order_rank=7,
        default_points=8.0,
        default_section_title="计算题",
        est_seconds=180,
        grader=grade_calculation,
    ),
    QuestionTypeSpec(
        canonical="coding",
        aliases=("code_external",),
        supports_auto_grading=True,
        requires_reference_answer=False,
        requires_llm_grading=True,
        exam_paper_eligible=True,
        default_order_rank=8,
        default_points=10.0,
        default_section_title="编程题",
        est_seconds=300,
        grader=grade_coding,
    ),
    QuestionTypeSpec(
        canonical="free_response",
        aliases=(),
        supports_auto_grading=False,
        requires_reference_answer=False,
        requires_llm_grading=False,
        exam_paper_eligible=True,
        default_order_rank=9,
        default_points=10.0,
        default_section_title="解答/计算题",
        est_seconds=180,
        grader=grade_ungradable,
    ),
)

_UNKNOWN_SPEC = QuestionTypeSpec(
    canonical="unknown",
    aliases=(),
    supports_auto_grading=True,
    requires_reference_answer=True,
    requires_llm_grading=False,
    exam_paper_eligible=True,
    default_order_rank=len(_SPECS),
    default_points=2.0,
    default_section_title="其他题",
    est_seconds=DEFAULT_EST_SECONDS,
    grader=grade_deterministic_text,
)

_BY_CANONICAL: dict[str, QuestionTypeSpec] = {s.canonical: s for s in _SPECS}
_ALIAS_TO_CANONICAL: dict[str, str] = {}
for _spec in _SPECS:
    _ALIAS_TO_CANONICAL[_spec.canonical] = _spec.canonical
    for _alias in _spec.aliases:
        _ALIAS_TO_CANONICAL[_alias] = _spec.canonical


def normalize_question_type(raw: str | None) -> str:
    """将题型标识或历史别名规范化为标准 canonical 名称；未知类型保留小写原值。"""
    key = (raw or "").strip().lower()
    if not key:
        return "unknown"
    return _ALIAS_TO_CANONICAL.get(key, key)


def get_question_type_spec(raw: str | None) -> QuestionTypeSpec:
    """按题型名或别名查找注册表规格，未知题型安全回落至确定性文本兜底规格。"""
    canonical = normalize_question_type(raw)
    return _BY_CANONICAL.get(canonical, _UNKNOWN_SPEC)


def list_question_type_specs() -> tuple[QuestionTypeSpec, ...]:
    """按默认展示/排序顺序返回全部已注册题型规格。"""
    return _SPECS


def get_default_type_order() -> tuple[str, ...]:
    """返回默认题型排序序列（供题库与组卷共用）。"""
    return tuple(s.canonical for s in _SPECS)


def get_est_seconds(raw: str | None) -> int:
    """返回单题预计作答秒数（自动兼容历史别名如 code_external -> coding）。"""
    return get_question_type_spec(raw).est_seconds


def is_auto_gradable_problem(
    problem: PracticeProblem,
    *,
    allow_llm: bool = True,
) -> bool:
    """统一判断题目在给定 LLM 许可下是否可进入自动判分流程。"""
    if problem.is_archived:
        return False
    spec = get_question_type_spec(problem.question_type)
    if not spec.supports_auto_grading:
        return False
    if not allow_llm and spec.requires_llm_grading:
        return False
    if spec.requires_reference_answer and not (problem.correct_answer or "").strip():
        return False
    return True
