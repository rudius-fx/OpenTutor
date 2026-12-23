"""v0.17.0 试卷模板、试卷库、整卷导入与主观题调分 Schema。"""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from services.practice.question_types import get_default_type_order, normalize_question_type
from services.practice.source_policy import SourcePriority

ConceptMode = Literal["any", "pool", "quotas"]
ShortageStrategy = Literal["mark_gap", "ai_fill", "allow_reuse"]
PaperOrigin = Literal["template_generated", "imported", "manual"]

ALLOWED_EXAM_QUESTION_TYPES = frozenset(get_default_type_order())


class ConceptQuotaSpec(BaseModel):
    """大题内单个必考知识点的子配额。"""

    concept_id: uuid.UUID
    count: int = Field(..., ge=1, le=50)


class ExamTemplateSectionSpec(BaseModel):
    """试卷模板单个大题定义（两层灵活结构）。"""

    id: str | None = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=120)
    question_type: str = Field(..., min_length=1, max_length=32)
    count: int = Field(..., ge=1, le=100)
    points_per_question: float = Field(default=2.0, ge=0.5, le=100.0)
    source_priorities: list[SourcePriority] | None = None
    source_labels: list[str] | None = None
    difficulty_layers: list[int] | None = None
    concept_mode: ConceptMode = "any"
    concept_ids: list[uuid.UUID] = Field(default_factory=list)
    concept_quotas: list[ConceptQuotaSpec] = Field(default_factory=list)

    @field_validator("question_type")
    @classmethod
    def validate_question_type(cls, value: str) -> str:
        cleaned = normalize_question_type(value)
        if cleaned not in ALLOWED_EXAM_QUESTION_TYPES:
            raise ValueError(f"Unsupported question_type '{value.strip()}'.")
        return cleaned

    @field_validator("difficulty_layers")
    @classmethod
    def validate_difficulty_layers(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        cleaned: list[int] = []
        for item in value:
            if item not in (1, 2, 3):
                raise ValueError("difficulty_layers entries must be 1, 2, or 3.")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @model_validator(mode="after")
    def validate_concept_quotas(self) -> "ExamTemplateSectionSpec":
        if self.concept_mode == "quotas":
            total_quota = sum(q.count for q in self.concept_quotas)
            if total_quota > self.count:
                raise ValueError(
                    f"Sum of concept_quotas ({total_quota}) exceeds section count ({self.count})."
                )
        return self


class ExamTemplateCreateRequest(BaseModel):
    """创建试卷模板请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    duration_minutes: int | None = Field(default=120, ge=5, le=360)
    sections: list[ExamTemplateSectionSpec] = Field(..., min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_total_questions(self) -> "ExamTemplateCreateRequest":
        total = sum(s.count for s in self.sections)
        if total < 1 or total > 150:
            raise ValueError("Total template questions must be between 1 and 150.")
        return self


class ExamTemplateUpdateRequest(BaseModel):
    """更新试卷模板请求。"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    duration_minutes: int | None = Field(default=None, ge=5, le=360)
    sections: list[ExamTemplateSectionSpec] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_total_questions(self) -> "ExamTemplateUpdateRequest":
        if self.sections is not None:
            total = sum(s.count for s in self.sections)
            if total < 1 or total > 150:
                raise ValueError("Total template questions must be between 1 and 150.")
        return self


class ExamTemplateResponse(BaseModel):
    """试卷模板响应。"""

    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    description: str | None = None
    duration_minutes: int | None = None
    total_questions: int
    total_points: float
    sections: list[ExamTemplateSectionSpec]
    created_at: datetime
    updated_at: datetime


class ExamPaperSectionInput(BaseModel):
    """手动拼卷或微调试卷的大题输入。"""

    id: str | None = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=120)
    question_type: str = Field(default="mc", min_length=1, max_length=32)
    points_per_question: float = Field(default=2.0, ge=0.5, le=100.0)
    target_count: int | None = Field(default=None, ge=1, le=100)
    concept_ids: list[uuid.UUID] = Field(default_factory=list)
    problem_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("question_type")
    @classmethod
    def validate_qtype(cls, value: str) -> str:
        cleaned = normalize_question_type(value)
        if cleaned not in ALLOWED_EXAM_QUESTION_TYPES:
            raise ValueError(f"Unsupported question_type '{value.strip()}'.")
        return cleaned


class ExamPaperCreateRequest(BaseModel):
    """手动从题库拼卷请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    duration_minutes: int | None = Field(default=120, ge=5, le=360)
    source_label: str | None = Field(default=None, max_length=80)
    source_priority: SourcePriority | None = None
    paper_kind: Literal["past_exam", "mock", "practice"] | None = None
    exam_shield: bool | None = None
    sections: list[ExamPaperSectionInput] = Field(..., min_length=1, max_length=20)


class ExamPaperUpdateRequest(BaseModel):
    """微调试卷（标题/限时/大题/分值/换题）请求。"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    duration_minutes: int | None = Field(default=None, ge=5, le=360)
    source_label: str | None = Field(default=None, max_length=80)
    paper_kind: Literal["past_exam", "mock", "practice"] | None = None
    exam_shield: bool | None = None
    sections: list[ExamPaperSectionInput] | None = Field(default=None, min_length=1, max_length=20)


class ExamPaperGenerateRequest(BaseModel):
    """按模板批量生成 1-10 套平行卷请求。"""

    template_id: uuid.UUID
    count: int = Field(default=1, ge=1, le=10)
    title_prefix: str | None = Field(default=None, max_length=150)
    shortage_strategy: ShortageStrategy = "mark_gap"
    unanswered_only: bool = False


class ExamPaperImportRequest(BaseModel):
    """整卷导入入试卷库（JSON / Markdown / 纯文本）请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    raw_text: str = Field(..., min_length=5, max_length=2000000)
    input_format: Literal["auto", "json", "csv", "text"] = "auto"
    duration_minutes: int | None = Field(default=120, ge=5, le=360)
    source_priority: SourcePriority = "past_exam"
    source_label: str | None = Field(default=None, max_length=80)
    section_points_by_type: dict[str, float] | None = None
    use_llm_parser: bool = True
    auto_complete_solutions: bool = True
    paper_kind: Literal["past_exam", "mock", "practice"] | None = None
    exam_shield: bool | None = None


class ExamPaperProblemPreview(BaseModel):
    """试卷详情中的单题摘要（默认隐藏答案解析）。"""

    problem_id: uuid.UUID
    question_type: str
    question: str
    difficulty_layer: int | None = None
    source_priority: SourcePriority
    source_label: str | None = None
    knowledge_points: list[str] = Field(default_factory=list)
    points: float
    is_archived: bool = False


class ExamPaperSectionView(BaseModel):
    """试卷大题视图。"""

    id: str
    title: str
    question_type: str
    points_per_question: float
    target_count: int
    gap_count: int
    concept_ids: list[uuid.UUID] = Field(default_factory=list)
    problem_ids: list[uuid.UUID] = Field(default_factory=list)
    problems: list[ExamPaperProblemPreview] = Field(default_factory=list)


class ExamPaperSummaryResponse(BaseModel):
    """试卷库列表项。"""

    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    origin: PaperOrigin
    template_id: uuid.UUID | None = None
    source_label: str | None = None
    source_priority: SourcePriority | None = None
    duration_minutes: int | None = None
    total_questions: int
    total_points: float
    gap_total: int = 0
    section_count: int = 0
    paper_kind: str | None = None
    exam_shield: bool | None = None
    paper_shield: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class ExamPaperDetailResponse(ExamPaperSummaryResponse):
    """试卷详情响应。"""

    sections: list[ExamPaperSectionView] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExamPaperGenerateResponse(BaseModel):
    """批量生成平行卷响应。"""

    papers: list[ExamPaperSummaryResponse]
    generated_ai_problems: int = 0
    warnings: list[str] = Field(default_factory=list)


class ExamStartFromPaperRequest(BaseModel):
    """基于试卷库试卷开考请求。"""

    replace_active_exam: bool = False
    duration_minutes: int | None = Field(default=None, ge=5, le=600)


class ExamScoreOverrideItem(BaseModel):
    """单题手动调分项。"""

    problem_id: uuid.UUID
    earned_points: float = Field(..., ge=0.0, le=1000.0)

    @field_validator("earned_points")
    @classmethod
    def validate_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("earned_points must be a finite number.")
        return round(float(value), 2)


class ExamScoreOverrideRequest(BaseModel):
    """交卷后主观题手动调分请求。"""

    overrides: list[ExamScoreOverrideItem] = Field(..., min_length=1, max_length=150)


class ExamPaperExportResponse(BaseModel):
    """试卷 Markdown 导出响应。"""

    paper_id: uuid.UUID
    filename: str
    include_answers: bool
    markdown: str


class WorkbenchAutofillSectionInput(BaseModel):
    """组卷工作台单个大题智能补齐输入。"""

    id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(default="Section", min_length=1, max_length=120)
    question_type: str = Field(default="mc", min_length=1, max_length=32)
    points_per_question: float = Field(default=2.0, gt=0.0, le=200.0)
    target_count: int = Field(..., ge=1, le=200)
    existing_problem_ids: list[uuid.UUID] = Field(default_factory=list)
    source_priorities: list[SourcePriority] | None = None
    source_labels: list[str] | None = None
    difficulty_layers: list[int] | None = None
    concept_mode: ConceptMode | None = None
    concept_ids: list[uuid.UUID] | None = None
    concept_quotas: list[ConceptQuotaSpec] | None = None

    @field_validator("question_type")
    @classmethod
    def validate_qtype(cls, value: str) -> str:
        cleaned = normalize_question_type(value)
        if cleaned not in ALLOWED_EXAM_QUESTION_TYPES:
            raise ValueError(f"Unsupported question_type '{value.strip()}'.")
        return cleaned

    @field_validator("points_per_question")
    @classmethod
    def validate_finite_points(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("points_per_question must be a finite number.")
        return round(float(value), 2)

    @field_validator("difficulty_layers")
    @classmethod
    def validate_diff_layers(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        cleaned: list[int] = []
        for item in value:
            if item not in (1, 2, 3):
                raise ValueError("difficulty_layers entries must be 1, 2, or 3.")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned


class WorkbenchAutofillRequest(BaseModel):
    """组卷工作台智能按缺口补题请求（只读零落库）。"""

    template_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None
    content_node_ids: list[uuid.UUID] | None = None
    unanswered_only: bool = False
    sections: list[WorkbenchAutofillSectionInput] = Field(..., min_length=1, max_length=20)


class WorkbenchAutofillSectionResult(BaseModel):
    """工作台单个大题补齐结果（D23 零答案解析）。"""

    section_id: str
    added_problems: list[ExamPaperProblemPreview] = Field(default_factory=list)
    remaining_gap: int = 0


class WorkbenchAutofillResponse(BaseModel):
    """工作台智能补齐响应。"""

    sections: list[WorkbenchAutofillSectionResult] = Field(default_factory=list)
    filled_count: int = 0
    remaining_gap_total: int = 0
    warnings: list[str] = Field(default_factory=list)


class PublishPaperToSetRequest(BaseModel):
    """将已保存课程试卷发布/另存到真题集（past_papers）请求。"""

    target_problem_set_id: uuid.UUID | None = None
    new_set_title: str | None = Field(default=None, min_length=1, max_length=200)
    new_set_description: str | None = Field(default=None, max_length=4000)
    new_set_visibility: Literal["private", "internal_public", "guest_public"] = "private"
    mount_to_course: bool = True
    paper_title: str | None = Field(default=None, min_length=1, max_length=200)
    year: int | None = Field(default=None, ge=1990, le=2100)
    duration_minutes: int | None = Field(default=None, ge=5, le=600)
    source_label: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def validate_target_choice(self) -> "PublishPaperToSetRequest":
        has_existing = self.target_problem_set_id is not None
        has_new = bool((self.new_set_title or "").strip())
        if has_existing == has_new:
            raise ValueError(
                "Must specify exactly one of target_problem_set_id or new_set_title."
            )
        if has_new and self.new_set_title is not None:
            self.new_set_title = self.new_set_title.strip()
        return self


class PublishDraftPaperToSetRequest(PublishPaperToSetRequest):
    """将工作台未保存草稿直接发布为真题集套卷请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    sections: list[ExamPaperSectionInput] = Field(..., min_length=1, max_length=20)


class PublishPaperToSetResponse(BaseModel):
    """发布课程试卷到真题集的响应。"""

    problem_set_id: uuid.UUID
    problem_set_title: str
    section_id: uuid.UUID
    paper_title: str
    cloned_count: int = 0
    reused_count: int = 0
    total_questions: int = 0
    total_points: float = 0.0
    mounted_to_course: bool = False
