"""Pydantic schemas for course-related endpoints."""

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class CourseWorkspaceFeatures(BaseModel):
    notes: bool = True
    practice: bool = True
    wrong_answer: bool = True
    study_plan: bool = True
    free_qa: bool = True


class CourseAutoScrapeSettings(BaseModel):
    enabled: bool = False
    interval_hours: int = 24


class CourseMetadata(BaseModel):
    workspace_features: CourseWorkspaceFeatures | None = None
    auto_scrape: CourseAutoScrapeSettings | None = None
    # Block layout persisted by frontend (/courses/{id}/layout endpoint)
    spaceLayout: dict[str, Any] | None = None
    # Optional explicit learning mode marker for dashboard fallback
    learning_mode: str | None = None
    # D16: 单知识点难度结构配置（默认 {"1": 5, "2": 3, "3": 2}，每级 0..20）
    difficulty_structure: dict[str, int] | None = None
    # D3 / P4: 冲刺覆盖层配置（exam_date: YYYY-MM-DD, sprint_window_days: 0..365, sprint: 强制开关）
    exam_date: str | None = None
    sprint_window_days: int | None = None
    sprint: bool | None = None
    # D17: 每知识点默认配卡数（默认 2，允许 1..5）
    flashcards_per_concept: int | None = None
    # v0.20.0: 是否对访客账号开放（只读浏览 + 零 LLM 做卷，默认关闭）
    guest_accessible: bool | None = None

    @field_validator("exam_date")
    @classmethod
    def validate_exam_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        try:
            date.fromisoformat(cleaned[:10])
        except ValueError as exc:
            raise ValueError("exam_date must be a valid ISO date (YYYY-MM-DD).") from exc
        return cleaned[:10]

    @field_validator("sprint_window_days")
    @classmethod
    def validate_sprint_window_days(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 365:
            raise ValueError("sprint_window_days must be an integer between 0 and 365.")
        return value

    @field_validator("flashcards_per_concept", mode="before")
    @classmethod
    def validate_flashcards_per_concept(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 5:
            raise ValueError("flashcards_per_concept must be an integer between 1 and 5.")
        return value

    @field_validator("guest_accessible", mode="before")
    @classmethod
    def validate_guest_accessible(cls, value: Any) -> bool | None:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError("guest_accessible must be a boolean.")
        return value

    @field_validator("difficulty_structure")
    @classmethod
    def validate_difficulty_structure(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        if value is None:
            return None
        allowed_keys = {"1", "2", "3"}
        cleaned: dict[str, int] = {}
        for k, v in value.items():
            sk = str(k)
            if sk not in allowed_keys:
                raise ValueError(f"Unsupported difficulty level key '{k}'; expected '1', '2', or '3'.")
            if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 20:
                raise ValueError(f"Difficulty quota for level '{sk}' must be an integer between 0 and 20.")
            cleaned[sk] = v
        return cleaned

    # Preserve unknown metadata keys so frontend experiments don't get dropped.
    model_config = {"extra": "allow"}


CourseVisibility = Literal["private", "internal_public", "guest_public"]


class CourseCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    visibility: CourseVisibility | None = None
    metadata: CourseMetadata | None = None


class CourseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    visibility: CourseVisibility | None = None
    metadata: CourseMetadata | None = None


class CourseResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    visibility: CourseVisibility = "private"
    is_owner: bool = True
    owner_name: str | None = None
    metadata: CourseMetadata | None = Field(
        default=None,
        validation_alias="metadata_",
        serialization_alias="metadata",
    )
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True, "populate_by_name": True}


class CourseOverviewCard(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    visibility: CourseVisibility = "private"
    is_owner: bool = True
    owner_name: str | None = None
    metadata: CourseMetadata | None = None
    created_at: datetime
    updated_at: datetime | None
    file_count: int
    content_node_count: int
    active_goal_count: int
    pending_task_count: int
    pending_approval_count: int
    last_agent_activity_at: datetime | None
    last_scene_id: str | None


class ContentNodeResponse(BaseModel):
    id: uuid.UUID
    title: str
    content: str | None
    level: int
    order_index: int
    source_type: str
    content_category: str | None = None
    children: list["ContentNodeResponse"] = []

    model_config = {"from_attributes": True}


class PostExamResetRequest(BaseModel):
    """P4 冲刺考后一键重排请求。"""

    mode: Literal["smooth_spread", "clear_sprint_only"] = "smooth_spread"
    spread_days: int = Field(default=7, ge=3, le=30)


class PostExamResetResponse(BaseModel):
    """P4 冲刺考后一键重排响应。"""

    course_id: uuid.UUID
    mode: Literal["smooth_spread", "clear_sprint_only"]
    spread_days: int
    cleared_exam_date: str | None = None
    cleared_forced_sprint: bool = False
    rescheduled_problems: int = 0
    rescheduled_concepts: int = 0
    reset_at: datetime
