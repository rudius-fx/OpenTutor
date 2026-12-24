"""题目集（ProblemSet）工坊请求与响应 Pydantic Schema（v0.44.0）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

OrganizationModeLiteral = Literal["flat", "workbook", "past_papers"]
SectionTypeLiteral = Literal["chapter", "paper"]
VisibilityLiteral = Literal["private", "internal_public", "guest_public"]
PaperKindLiteral = Literal["past_exam", "mock", "practice"]
ShieldOverrideLiteral = Literal["lock", "unlock"]
SourcePriorityLiteral = Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"]
AttemptStatusLiteral = Literal[
    "all",
    "unanswered",
    "answered",
    "attempted",
    "wrong",
    "wrong_ever",
    "low_accuracy",
    "mastered",
]


class ProblemSetPaperSectionConfig(BaseModel):
    """套卷大题配置。"""

    id: str | None = None
    title: str = Field(..., min_length=1, max_length=200)
    question_type: str = Field(default="mc", max_length=30)
    points_per_question: float = Field(default=1.0, gt=0, le=200)
    target_count: int | None = Field(default=None, ge=1, le=200)
    problem_ids: list[uuid.UUID] = Field(default_factory=list)


class ProblemSetPaperConfig(BaseModel):
    """section_type='paper' 的套卷元数据配置。"""

    duration_minutes: int | None = Field(default=None, ge=5, le=600)
    total_points: float | None = Field(default=None, ge=0, le=10000)
    year: int | None = Field(default=None, ge=1900, le=2100)
    source_label: str | None = Field(default=None, max_length=120)
    origin: str | None = Field(default="manual", max_length=30)
    legacy_asset_id: str | None = None
    paper_kind: PaperKindLiteral | None = None
    exam_shield: bool | None = None
    sections: list[ProblemSetPaperSectionConfig] = Field(default_factory=list)


class ProblemSetCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    organization_mode: OrganizationModeLiteral = "flat"
    visibility: VisibilityLiteral = "private"
    tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("title")
    @classmethod
    def strip_title(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Title cannot be empty.")
        return cleaned


class SectionReorderItem(BaseModel):
    id: uuid.UUID
    parent_id: uuid.UUID | None = None
    order_index: int = Field(..., ge=0, le=100000)


class SectionReorderRequest(BaseModel):
    items: list[SectionReorderItem] = Field(..., min_length=1, max_length=500)


class SectionBatchActionRequest(BaseModel):
    """题目集章节批量管理请求（delete / reparent / merge，仅限 chapter 类型）。"""

    action: Literal["delete", "reparent", "merge"]
    section_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)
    target_parent_id: uuid.UUID | None = None
    target_section_id: uuid.UUID | None = None

    @field_validator("section_ids")
    @classmethod
    def dedupe_section_ids(cls, v: list[uuid.UUID]) -> list[uuid.UUID]:
        out: list[uuid.UUID] = []
        seen: set[uuid.UUID] = set()
        for sid in v:
            if sid not in seen:
                seen.add(sid)
                out.append(sid)
        if not out:
            raise ValueError("section_ids cannot be empty.")
        return out

    @model_validator(mode="after")
    def validate_action_fields(self) -> "SectionBatchActionRequest":
        if self.action == "merge" and self.target_section_id is None:
            raise ValueError("target_section_id is required when action is 'merge'.")
        return self


class SectionBatchActionResponse(BaseModel):
    action: str
    affected_sections: int = 0
    reassigned_problems: int = 0
    target_section_id: uuid.UUID | None = None


class PullUpstreamRequest(BaseModel):
    pull_new_sections: bool = True
    pull_new_problems: bool = True
    apply_safe_errata: bool = True


class ProblemSetUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    organization_mode: OrganizationModeLiteral | None = None
    visibility: VisibilityLiteral | None = None
    is_featured: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class ProblemSetSectionCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    section_type: SectionTypeLiteral = "chapter"
    parent_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=2000)
    order_index: int | None = None
    paper_config: ProblemSetPaperConfig | None = None


class ProblemSetSectionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None
    clear_parent: bool = False
    description: str | None = Field(default=None, max_length=2000)
    order_index: int | None = None
    paper_config: ProblemSetPaperConfig | None = None


class ProblemSetSectionResponse(BaseModel):
    id: uuid.UUID
    problem_set_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    section_type: str
    title: str
    description: str | None = None
    order_index: int = 0
    problem_count: int = 0
    paper_config: dict[str, Any] | None = None
    paper_shield: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class ProblemSetSummaryResponse(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_name: str | None = None
    title: str
    description: str | None = None
    organization_mode: str
    visibility: str
    is_featured: bool = False
    is_course_default: bool = False
    tags: list[str] = Field(default_factory=list)
    problem_count: int = 0
    chapter_count: int = 0
    paper_count: int = 0
    mounted_course_count: int = 0
    total_mount_count: int = 0
    include_in_today_queue: bool = False
    user_answered_count: int = 0
    user_wrong_count: int = 0
    forked_from_id: uuid.UUID | None = None
    forked_from_title: str | None = None
    has_upstream_lineage: bool = False
    last_synced_at: datetime | None = None
    can_edit: bool = False
    can_moderate: bool = False
    created_at: datetime
    updated_at: datetime


class ProblemSetListResponse(BaseModel):
    total: int
    items: list[ProblemSetSummaryResponse] = Field(default_factory=list)


class ProblemSetDetailResponse(ProblemSetSummaryResponse):
    can_publish_guest: bool = False
    sections: list[ProblemSetSectionResponse] = Field(default_factory=list)
    by_question_type: dict[str, int] = Field(default_factory=dict)
    by_difficulty: dict[str, int] = Field(default_factory=dict)
    knowledge_points: list[str] = Field(default_factory=list)


class ProblemSetProblemCreateRequest(BaseModel):
    question_type: str = Field(..., min_length=1, max_length=30)
    question: str = Field(..., min_length=1, max_length=10000)
    options: dict[str, str] | None = None
    correct_answer: str | None = Field(default=None, max_length=5000)
    explanation: str | None = Field(default=None, max_length=10000)
    difficulty_layer: int | None = Field(default=None, ge=1, le=3)
    knowledge_points: list[str] = Field(default_factory=list)
    section_id: uuid.UUID | None = None
    source_priority: SourcePriorityLiteral | None = None
    source_label: str | None = Field(default=None, max_length=120)


class ProblemSetProblemUpdateRequest(BaseModel):
    question_type: str | None = Field(default=None, min_length=1, max_length=30)
    question: str | None = Field(default=None, min_length=1, max_length=10000)
    options: dict[str, str] | None = None
    correct_answer: str | None = Field(default=None, max_length=5000)
    explanation: str | None = Field(default=None, max_length=10000)
    difficulty_layer: int | None = Field(default=None, ge=1, le=3)
    knowledge_points: list[str] | None = None
    section_id: uuid.UUID | None = None
    clear_section: bool = False
    source_priority: SourcePriorityLiteral | None = None
    source_label: str | None = Field(default=None, max_length=120)


class ProblemSetPracticeRequest(BaseModel):
    section_id: uuid.UUID | None = None
    question_types: list[str] | None = None
    difficulty_layers: list[int] | None = None
    knowledge_point: str | None = None
    status: AttemptStatusLiteral = "all"
    attempt_status: AttemptStatusLiteral | None = None
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)
    source_priorities: list[str] | None = None
    source_labels: list[str] | None = None
    q: str | None = Field(default=None, max_length=200)
    order: Literal["default", "random", "order_index", "lowest_accuracy", "difficulty_asc", "difficulty_desc"] | None = None
    include_exam_protected: bool = False
    unlocked_paper_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    locked_paper_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    preview_only: bool = False
    limit: int = Field(default=20, ge=1, le=1000)
    shuffle: bool = True


class ProblemSetPreferenceRequest(BaseModel):
    include_in_today_queue: bool


class ProblemSetPreferenceResponse(BaseModel):
    problem_set_id: uuid.UUID
    include_in_today_queue: bool


class ProblemSetExamStartRequest(BaseModel):
    force_restart: bool = False
    time_limit_minutes: int | None = Field(default=None, ge=5, le=600)


class WrongAnswerMasterRequest(BaseModel):
    mastered: bool = True


class CourseProblemSetMountRequest(BaseModel):
    problem_set_id: uuid.UUID


class CourseProblemSetReorderRequest(BaseModel):
    problem_set_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)


class ProblemSetForkRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    mount_course_id: uuid.UUID | None = None
    replace_mount: bool = False
    focus_problem_id: uuid.UUID | None = None


class CourseProblemSetForkRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    replace_mount: bool = True
    focus_problem_id: uuid.UUID | None = None


class SectionChapterMappingItem(BaseModel):
    section_id: uuid.UUID
    content_node_id: uuid.UUID | None = None


class CourseSectionMappingRequest(BaseModel):
    mappings: list[SectionChapterMappingItem] = Field(..., min_length=1, max_length=500)
    overwrite_existing: bool = True


class ProblemSetPaperProblemPreview(BaseModel):
    """真题集套卷结构中的单题预览（D23 零答案解析，主键统一为 problem_id）。"""

    problem_id: uuid.UUID
    question_type: str
    question: str
    options: dict[str, str] | None = None
    difficulty_layer: int | None = None
    source_priority: str = "exercise"
    source_label: str | None = None
    knowledge_points: list[str] = Field(default_factory=list)
    points: float
    problem_set_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    is_archived: bool = False


class ProblemSetPaperSectionPreview(BaseModel):
    """真题集套卷大题预览（保留空大题与 target_count 供工作台编辑）。"""

    id: str
    title: str
    question_type: str
    points_per_question: float
    target_count: int | None = None
    problem_ids: list[uuid.UUID] = Field(default_factory=list)
    problems: list[ProblemSetPaperProblemPreview] = Field(default_factory=list)


class ProblemSetPaperDetailResponse(BaseModel):
    """真题集套卷结构详情响应（D23 零答案解析）。"""

    section_id: uuid.UUID
    problem_set_id: uuid.UUID
    title: str
    description: str | None = None
    duration_minutes: int | None = None
    year: int | None = None
    source_label: str | None = None
    origin: str | None = None
    total_questions: int = 0
    total_points: float = 0.0
    sections: list[ProblemSetPaperSectionPreview] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ProblemSetPaperImportRequest(BaseModel):
    """向真题集整卷导入（文本/JSON/CSV/Markdown）请求。"""

    title: str = Field(..., min_length=1, max_length=200)
    raw_text: str = Field(..., min_length=5, max_length=2000000)
    input_format: Literal["auto", "json", "csv", "text"] = "auto"
    duration_minutes: int | None = Field(default=120, ge=5, le=600)
    year: int | None = Field(default=None, ge=1990, le=2100)
    source_priority: Literal["past_exam", "predicted", "mock", "exercise", "ai_generated"] = "past_exam"
    source_label: str | None = Field(default=None, max_length=120)
    section_points_by_type: dict[str, float] | None = None
    use_llm_parser: bool = True
    auto_complete_solutions: bool = True
    paper_kind: PaperKindLiteral | None = None
    exam_shield: bool | None = None


class ProblemSetPaperImportFailure(BaseModel):
    """整卷导入解析失败项。"""

    index: int
    reason: str
    snippet: str = ""


class ProblemSetPaperImportResponse(BaseModel):
    """向真题集整卷导入响应。"""

    section: ProblemSetSectionResponse
    parsed_count: int = 0
    created_count: int = 0
    skipped_duplicates: int = 0
    total_questions: int = 0
    total_points: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    failed_items: list[ProblemSetPaperImportFailure] = Field(default_factory=list)


class ProblemSetPaperExportResponse(BaseModel):
    """真题集套卷 Markdown 导出响应。"""

    section_id: uuid.UUID
    problem_set_id: uuid.UUID
    filename: str
    include_answers: bool
    markdown: str


# ── v0.47.0：模考保护、删卷预览、批量管理与跨集互通 ──


class PaperShieldPreferenceRequest(BaseModel):
    """个人模考保护覆盖：lock / unlock，null 表示清除个人覆盖。"""

    shield_override: ShieldOverrideLiteral | None = None


class PaperShieldStateResponse(BaseModel):
    target_type: str
    target_id: uuid.UUID
    paper_kind: str
    default_shield: bool
    effective_shield: bool
    reason: str
    user_override: str | None = None
    completed_at: datetime | None = None


class SectionDeletePreviewResponse(BaseModel):
    section_id: uuid.UUID
    section_type: str
    total_referenced_count: int = 0
    exclusive_problem_count: int = 0


class SetProblemBatchUpdateRequest(BaseModel):
    problem_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=1000)
    section_id: uuid.UUID | None = None
    clear_section: bool = False
    difficulty_layer: int | None = Field(default=None, ge=1, le=3)
    source_priority: SourcePriorityLiteral | None = None
    source_label: str | None = Field(default=None, max_length=120)
    clear_source_label: bool = False
    add_knowledge_points: list[str] = Field(default_factory=list, max_length=20)


class SetProblemBatchIdsRequest(BaseModel):
    problem_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=1000)


class SetProblemBatchResult(BaseModel):
    updated: int = 0
    skipped: int = 0
    problem_ids: list[str] = Field(default_factory=list)


class ProblemTransferRequest(BaseModel):
    mode: Literal["copy", "move"]
    problem_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=500)
    target_problem_set_id: uuid.UUID | None = None
    new_set_title: str | None = Field(default=None, min_length=1, max_length=200)
    target_section_id: uuid.UUID | None = None
    source_course_id: uuid.UUID | None = None
    mount_target_to_course: bool = False
    confirm_detach_papers: bool = False


class ProblemTransferResponse(BaseModel):
    mode: str
    target_problem_set_id: uuid.UUID
    target_problem_set_title: str
    transferred_count: int = 0
    skipped_duplicate_count: int = 0
    new_problem_ids: list[str] = Field(default_factory=list)
    detached_paper_count: int = 0
    mounted_to_course: bool = False


class ProblemSetReconcileChaptersRequest(BaseModel):
    """根据题目集题目 AI 生成/补充章节目录并批量归章请求。"""

    allow_create_sections: bool = True
    mode: Literal["unassigned_only", "all"] = "unassigned_only"
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)
    use_llm: bool = True


class CreatedChapterBrief(BaseModel):
    id: str
    title: str
    parent_id: str | None = None


class ProblemSetReconcileChaptersResponse(BaseModel):
    sections_created: int = 0
    problems_assigned: int = 0
    problems_unchanged: int = 0
    problems_still_unassigned: int = 0
    used_llm: bool = False
    created_sections: list[CreatedChapterBrief] = Field(default_factory=list)
