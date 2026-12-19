"""闪卡接口请求与响应 Pydantic 模型。"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class GenerateRequest(BaseModel):
    course_id: uuid.UUID
    content_node_id: uuid.UUID | None = None
    count: int = Field(default=5, ge=1, le=20)
    mode: str | None = None  # learning mode: course_following, self_paced, exam_prep, maintenance


class ReviewRequest(BaseModel):
    card: dict
    rating: int = Field(ge=1, le=4)  # 1=Again, 2=Hard, 3=Good, 4=Easy
    batch_id: uuid.UUID | None = None
    card_index: int | None = Field(default=None, ge=0)


class SaveGeneratedFlashcardsRequest(BaseModel):
    course_id: uuid.UUID
    cards: list[dict]
    title: str | None = None
    replace_batch_id: uuid.UUID | None = None
    content_node_id: uuid.UUID | None = None
    assignment_mode: Literal["auto", "fixed"] = "auto"


class UpdateFlashcardRequest(BaseModel):
    front: str | None = Field(default=None, max_length=5000)
    back: str | None = Field(default=None, max_length=5000)
    difficulty: Literal["easy", "medium", "hard"] | None = None
    content_node_id: uuid.UUID | None = None


class CardRef(BaseModel):
    batch_id: uuid.UUID
    card_index: int = Field(ge=0)


class BatchArchiveCardsRequest(BaseModel):
    items: list[CardRef] = Field(min_length=1, max_length=200)


class FlashcardArchiveResponse(BaseModel):
    archived: bool
    batch_id: str
    card_index: int


class BatchArchiveCardItem(BaseModel):
    batch_id: str
    card_index: int


class BatchArchiveCardsResponse(BaseModel):
    archived_count: int
    items: list[BatchArchiveCardItem]


class FlashcardMutationResponse(BaseModel):
    """单卡编辑返回值：允许透传卡片原有扩展字段（如 knowledge_points/concepts）。"""

    model_config = ConfigDict(extra="allow")

    id: str | None = None
    front: str
    back: str
    difficulty: str | None = None
    fsrs: dict[str, Any] | None = None
    course_id: str | None = None
    content_node_id: str | None = None
    batch_id: str
    card_index: int


class ConceptFlashcardCoverageItem(BaseModel):
    concept_id: str
    name: str
    content_node_id: str | None = None
    existing_count: int = 0


class ConceptFlashcardCoverageResponse(BaseModel):
    course_id: str
    cards_per_concept: int
    course_total_concepts: int
    total_concepts: int
    covered_concepts: int
    missing_concepts: int
    missing_items: list[ConceptFlashcardCoverageItem] = Field(default_factory=list)


class SyncFlashcardsByConceptsRequest(BaseModel):
    course_id: uuid.UUID
    concept_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=30)
    content_node_id: uuid.UUID | None = None
    include_descendants: bool = True
    cards_per_concept: int | None = Field(default=None, ge=1, le=5)
    max_concepts: int = Field(default=10, ge=1, le=30)
    mode: str | None = None


class SyncFlashcardsByConceptsResponse(BaseModel):
    status: Literal["generated", "up_to_date", "no_concepts", "partial"]
    course_id: str
    batch_id: str | None = None
    cards: list[dict[str, Any]] = Field(default_factory=list)
    created_count: int = 0
    cards_per_concept: int
    generated_concepts: list[str] = Field(default_factory=list)
    skipped_concepts: list[str] = Field(default_factory=list)
    failed_concepts: list[str] = Field(default_factory=list)
    remaining_missing_concepts: int = 0


class ImportApkgFlashcardsResponse(BaseModel):
    batch_id: str
    saved: int
    title: str
    warnings: list[str] = Field(default_factory=list)
