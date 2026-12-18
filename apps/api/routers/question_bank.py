"""独立题库路由（v0.15.0：D14 / D15 / D16 / D23）。"""

from __future__ import annotations

from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from services.auth.dependency import get_current_user
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.knowledge.problem_concept_aligner import align_course_problems_to_concepts
from services.practice.question_bank import (
    create_course_source_label,
    get_question_bank_summary,
    list_course_source_labels,
    list_question_bank,
    pull_problems_for_concept,
)

router = APIRouter()


class CreateSourceLabelRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)


class PullForConceptRequest(BaseModel):
    concept_id: uuid.UUID
    auto_generate_missing: bool = False
    start_round: bool = False
    replace_active_round: bool = False
    type_order: list[str] | None = Field(default=None, max_length=15)


@router.get(
    "/{course_id}/source-labels",
    summary="List course source labels with problem counts",
)
async def question_bank_source_labels(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    labels = await list_course_source_labels(db, course=course)
    return {"course_id": str(course.id), "labels": labels}


@router.post(
    "/{course_id}/source-labels",
    summary="Create or register a course source label",
)
async def question_bank_create_source_label(
    course_id: uuid.UUID,
    body: CreateSourceLabelRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    out = await create_course_source_label(db, course=course, label=body.label)
    if out["created"]:
        await db.commit()
    return out


@router.get(
    "/{course_id}/summary",
    summary="Get question bank summary and difficulty structure",
)
async def question_bank_summary(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    return await get_question_bank_summary(db, user_id=user.id, course=course)


@router.get(
    "/{course_id}",
    summary="List course question bank with combined filters and per-user stats",
)
async def question_bank_list(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    concept: str | None = Query(default=None, max_length=200),
    question_type: str | None = Query(default=None, max_length=30),
    difficulty_layer: int | None = Query(default=None, ge=1, le=3),
    source_priority: Literal[
        "all", "past_exam", "predicted", "mock", "exercise", "ai_generated"
    ] = Query(default="all"),
    source_label: str | None = Query(default=None, max_length=80),
    unclassified_only: bool = Query(default=False),
    missing_solution_only: bool = Query(default=False),
    include_staging: bool = Query(default=False),
    q: str | None = Query(default=None, max_length=200),
    sort_by: Literal["question_type", "priority", "difficulty", "accuracy", "created_at"] = Query(
        default="question_type"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    return await list_question_bank(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_id=content_node_id,
        include_descendants=include_descendants,
        concept=concept,
        question_type=question_type,
        difficulty_layer=difficulty_layer,
        source_priority=source_priority,
        source_label=source_label,
        unclassified_only=unclassified_only,
        missing_solution_only=missing_solution_only,
        include_staging=include_staging,
        q=q,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{course_id}/align-concepts",
    summary="Batch align unclassified problems to course concepts",
)
async def question_bank_align_concepts(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    # align_course_problems_to_concepts 内部已管理 commit/rollback
    return await align_course_problems_to_concepts(db, course_id=course_id, dry_run=False)


@router.post(
    "/{course_id}/pull-for-concept",
    summary="Pull unanswered problems for a concept by difficulty structure (D16)",
)
async def question_bank_pull_for_concept(
    course_id: uuid.UUID,
    body: PullForConceptRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    outcome = await pull_problems_for_concept(
        db,
        user_id=user.id,
        course=course,
        concept_id=body.concept_id,
        auto_generate_missing=body.auto_generate_missing,
        start_round=body.start_round,
        replace_active_round=body.replace_active_round,
        type_order=body.type_order,
    )
    if outcome["generated_count"] > 0 or outcome["round"] is not None:
        await db.commit()
    return outcome
