"""D7 高风险同步待审卡片与右侧抽屉的 Pydantic 模型。"""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class SyncReviewSectionItem(BaseModel):
    old_node_id: str
    title: str
    reason: str
    confidence: float | None = None
    problems: int = 0
    knowledge: int = 0
    progress: int = 0
    cards: int = 0
    old_source_file: str | None = None
    remaining_children: list[str] = Field(default_factory=list)


class SyncReviewProblemItem(BaseModel):
    id: str
    question: str
    question_type: str
    chapter_title: str | None = None
    action: Literal["relink", "unassign_reconcile"] = "unassign_reconcile"


class SyncReviewConceptItem(BaseModel):
    id: str
    name: str
    chapter_title: str | None = None
    source_anchor: str | None = None


class PendingSyncRunSummary(BaseModel):
    id: str
    course_id: str
    source_file: str
    status: str
    started_at: str | None = None
    old_count: int = 0
    new_count: int = 0
    matched_count: int = 0
    min_confidence: float | None = None
    blocker_count: int = 0
    affected_problems: int = 0
    affected_concepts: int = 0
    affected_cards: int = 0
    has_pending_payload: bool = False


class PendingSyncRunDetail(PendingSyncRunSummary):
    sections: list[SyncReviewSectionItem] = Field(default_factory=list)
    problems: list[SyncReviewProblemItem] = Field(default_factory=list)
    concepts: list[SyncReviewConceptItem] = Field(default_factory=list)


class PendingSyncRunListResponse(BaseModel):
    course_id: str
    items: list[PendingSyncRunSummary] = Field(default_factory=list)
    total: int = 0


class ApplySyncRunResponse(BaseModel):
    status: Literal["approved"] = "approved"
    run_id: str
    applied_run_id: str | None = None
    course_id: str
    source_file: str
    job_id: str
    nodes_created: int = 0
    nodes_inserted: int = 0
    nodes_updated: int = 0
    nodes_retired: int = 0
    archived_problems: int = 0


class DismissSyncRunResponse(BaseModel):
    status: Literal["dismissed"] = "dismissed"
    run_id: str
    course_id: str
    source_file: str
