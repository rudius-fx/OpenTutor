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
from services.auth.guest import is_guest_user
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.knowledge.problem_concept_aligner import align_course_problems_to_concepts
from services.practice.problem_repo import batch_update_problems
from services.practice.question_bank import (
    build_question_bank_practice_set,
    create_course_source_label,
    get_question_bank_summary,
    list_course_source_labels,
    list_question_bank,
    pull_problems_for_concept,
)
from services.practice.source_policy import SourcePriority

router = APIRouter()


class CreateSourceLabelRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)


class BatchUpdateBankProblemsRequest(BaseModel):
    problem_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=200)
    content_node_id: uuid.UUID | None = None
    source_priority: SourcePriority | None = None
    source_label: str | None = Field(default=None, max_length=80)


class PullForConceptRequest(BaseModel):
    concept_id: uuid.UUID
    auto_generate_missing: bool = False
    start_round: bool = False
    replace_active_round: bool = False
    type_order: list[str] | None = Field(default=None, max_length=15)


class BankPracticeSetRequest(BaseModel):
    content_node_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    include_descendants: bool = True
    concepts: list[str] | None = Field(default=None, max_length=200)
    question_types: list[str] | None = Field(default=None, max_length=20)
    difficulty_layers: list[Literal[1, 2, 3]] | None = Field(default=None, max_length=3)
    source_priorities: list[SourcePriority] | None = Field(default=None, max_length=10)
    source_labels: list[str] | None = Field(default=None, max_length=100)
    problem_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    attempt_status: Literal["all", "unanswered", "wrong_ever", "low_accuracy", "attempted"] = "all"
    accuracy_threshold: float = Field(default=0.6, gt=0.0, le=1.0)
    include_staging: bool = False
    exclude_ungradable: bool = True
    q: str | None = Field(default=None, max_length=200)
    order: Literal["default", "random", "lowest_accuracy", "difficulty_asc", "difficulty_desc"] = "default"
    limit: int = Field(default=20, ge=1, le=1000)
    preview_only: bool = False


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
    return await get_question_bank_summary(
        db, user_id=user.id, course=course, is_guest=is_guest_user(user)
    )


@router.get(
    "/{course_id}",
    summary="List course question bank with combined filters and per-user stats",
)
async def question_bank_list(
    course_id: uuid.UUID,
    content_node_id: uuid.UUID | None = Query(default=None),
    include_descendants: bool = Query(default=True),
    unassigned_chapter_only: bool = Query(default=False),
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
        unassigned_chapter_only=unassigned_chapter_only,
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
        is_guest=is_guest_user(user),
    )


@router.post(
    "/{course_id}/batch-update",
    summary="Batch update chapter, source priority, or source label for selected problems",
)
async def question_bank_batch_update(
    course_id: uuid.UUID,
    body: BatchUpdateBankProblemsRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_or_404(db, course_id, user_id=user.id)
    outcome = await batch_update_problems(
        db,
        course=course,
        problem_ids=body.problem_ids,
        fields_set=body.model_fields_set,
        content_node_id=body.content_node_id,
        source_priority=body.source_priority,
        source_label=body.source_label,
    )
    if outcome["updated_count"] > 0:
        await db.commit()
    return outcome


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


@router.post(
    "/{course_id}/practice-set",
    summary="Build a combined-filter practice set from the question bank",
)
async def question_bank_practice_set(
    course_id: uuid.UUID,
    body: BankPracticeSetRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    return await build_question_bank_practice_set(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_ids=body.content_node_ids,
        include_descendants=body.include_descendants,
        concepts=body.concepts,
        question_types=body.question_types,
        difficulty_layers=body.difficulty_layers,
        source_priorities=body.source_priorities,
        source_labels=body.source_labels,
        problem_ids=body.problem_ids,
        attempt_status=body.attempt_status,
        accuracy_threshold=body.accuracy_threshold,
        include_staging=body.include_staging,
        exclude_ungradable=body.exclude_ungradable,
        q=body.q,
        order=body.order,
        limit=body.limit,
        preview_only=body.preview_only,
        is_guest=is_guest_user(user),
    )
