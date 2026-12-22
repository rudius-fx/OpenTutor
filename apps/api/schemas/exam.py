"""D20 模拟考试请求与响应 Schema。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from services.practice.source_policy import SourcePriority


class ExamFilterRequest(BaseModel):
    """模拟考试组卷筛选条件（用于预览与开考）。"""

    content_node_ids: list[uuid.UUID] | None = None
    concept_ids: list[uuid.UUID] | None = None
    question_types: list[str] | None = None
    difficulty_layers: list[int] | None = None
    source_priorities: list[SourcePriority] | None = None
    source_labels: list[str] | None = None
    unanswered_only: bool = False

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


class ExamPreviewResponse(BaseModel):
    """组卷预览分布。"""

    course_id: uuid.UUID
    available_count: int
    by_source_priority: dict[str, int]
    by_difficulty: dict[str, int]
    by_question_type: dict[str, int]


class ExamStartRequest(ExamFilterRequest):
    """发起模拟考试请求。"""

    total_count: int = Field(default=20, ge=1, le=100)
    difficulty_quotas: dict[str, int] | None = None
    duration_minutes: int | None = Field(default=60, ge=5, le=360)
    replace_active_exam: bool = False

    @field_validator("difficulty_quotas")
    @classmethod
    def validate_difficulty_quotas(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        if value is None:
            return None
        cleaned: dict[str, int] = {}
        for k, v in value.items():
            sk = str(k)
            if sk not in {"1", "2", "3"}:
                raise ValueError("difficulty_quotas keys must be '1', '2', or '3'.")
            if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 100:
                raise ValueError("difficulty_quotas values must be integers between 0 and 100.")
            cleaned[sk] = v
        return cleaned


class ExamQuestionItem(BaseModel):
    """进行中模拟考试的单题视图（严格不含 correct_answer 与 explanation）。"""

    problem_id: uuid.UUID
    order_index: int
    question_type: str
    question: str
    options: dict[str, str] | None = None
    difficulty_layer: int | None = None
    source_priority: SourcePriority
    source_label: str | None = None
    knowledge_points: list[str] = Field(default_factory=list)
    content_node_id: uuid.UUID | None = None
    chapter_title: str | None = None
    section_id: str | None = None
    section_title: str | None = None
    max_points: float | None = None


class ExamActiveSection(BaseModel):
    """进行中考场的大题分组。"""

    id: str
    title: str
    question_type: str
    points_per_question: float
    problem_ids: list[uuid.UUID] = Field(default_factory=list)


class ExamRoundActiveResponse(BaseModel):
    """进行中模拟考试响应。"""

    id: uuid.UUID
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    kind: Literal["exam"] = "exam"
    status: Literal["in_progress"] = "in_progress"
    paper_id: uuid.UUID | None = None
    paper_title: str | None = None
    total_points: float | None = None
    sections: list[ExamActiveSection] = Field(default_factory=list)
    created_at: datetime
    expires_at: datetime | None = None
    time_limit_minutes: int | None = None
    remaining_seconds: int | None = None
    is_overtime: bool = False
    total_count: int
    items: list[ExamQuestionItem] = Field(default_factory=list)


class ExamAnswerItem(BaseModel):
    """交卷单题作答。"""

    problem_id: uuid.UUID
    user_answer: str = ""


class ExamSubmitRequest(BaseModel):
    """整卷交卷请求。"""

    answers: list[ExamAnswerItem] = Field(default_factory=list)


class GuestExamGradeRequest(BaseModel):
    """访客无状态整卷判分请求（服务端零写入）。"""

    round_id: uuid.UUID | None = None
    started_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=600)
    answers: list[ExamAnswerItem] = Field(default_factory=list)


class ExamReportBreakdownItem(BaseModel):
    """成绩单分项统计。"""

    key: str
    total: int
    correct: int
    accuracy: float


class ExamSectionScoreBreakdown(BaseModel):
    """成绩单大题得分汇总。"""

    section_id: str
    title: str
    question_type: str
    total_questions: int
    max_points: float
    earned_points: float


class ExamReportItem(BaseModel):
    """交卷/复盘逐题明细（仅在已交卷后解锁标准答案与解析）。"""

    problem_id: uuid.UUID
    order_index: int
    question_type: str
    question: str
    options: dict[str, str] | None = None
    difficulty_layer: int | None = None
    source_priority: SourcePriority
    source_label: str | None = None
    knowledge_points: list[str] = Field(default_factory=list)
    section_id: str | None = None
    section_title: str | None = None
    max_points: float = 1.0
    earned_points: float = 0.0
    is_score_overridden: bool = False
    needs_manual_grading: bool = False
    user_answer: str | None = None
    is_correct: bool | None = None
    answered_at: datetime | None = None
    correct_answer: str | None = None
    explanation: str | None = None


class ExamReportResponse(BaseModel):
    """完整模拟考试成绩单。"""

    id: uuid.UUID
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    kind: Literal["exam"] = "exam"
    status: Literal["completed", "abandoned"]
    paper_title: str | None = None
    total_points: float | None = None
    earned_points: float | None = None
    by_section: list[ExamSectionScoreBreakdown] = Field(default_factory=list)
    created_at: datetime
    completed_at: datetime | None = None
    expires_at: datetime | None = None
    time_limit_minutes: int | None = None
    elapsed_seconds: int | None = None
    timed_out: bool = False
    total_count: int
    answered_count: int
    correct_count: int
    accuracy: float
    by_question_type: list[ExamReportBreakdownItem] = Field(default_factory=list)
    by_difficulty: list[ExamReportBreakdownItem] = Field(default_factory=list)
    by_source_priority: list[ExamReportBreakdownItem] = Field(default_factory=list)
    by_concept: list[ExamReportBreakdownItem] = Field(default_factory=list)
    items: list[ExamReportItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExamHistoryItem(BaseModel):
    """历史模拟考试摘要。"""

    id: uuid.UUID
    course_id: uuid.UUID | None = None
    problem_set_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    status: Literal["completed", "abandoned"]
    paper_title: str | None = None
    total_points: float | None = None
    earned_points: float | None = None
    created_at: datetime
    completed_at: datetime | None = None
    time_limit_minutes: int | None = None
    elapsed_seconds: int | None = None
    total_count: int
    answered_count: int
    correct_count: int
    accuracy: float


class ExamAbandonResponse(BaseModel):
    """放弃模拟考试响应。"""

    id: uuid.UUID
    status: str
