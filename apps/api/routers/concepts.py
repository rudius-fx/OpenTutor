"""M1b 概念观测、离线增量抽取与 D7 概念管理路由（不受 enable_experimental_loom 限制）。"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from services.auth.dependency import get_current_user
from services.course_access import get_course_for_read_or_404, get_course_or_404
from services.knowledge.concept_extractor import extract_course_concepts_incremental
from services.knowledge.concept_manager import (
    delete_concept,
    list_course_concepts_with_metrics,
    merge_concepts,
    rename_concept,
)

router = APIRouter()


class ConceptExtractRequest(BaseModel):
    dry_run: bool = False
    force: bool = False
    max_nodes: int = Field(default=10, ge=1, le=50)
    max_concepts_per_node: int = Field(default=5, ge=1, le=15)
    max_concepts_per_run: int = Field(default=30, ge=1, le=100)


class ConceptRenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=500)


class ConceptMergeRequest(BaseModel):
    source_concept_ids: list[uuid.UUID] = Field(..., min_length=1)
    target_concept_id: uuid.UUID


@router.get("/{course_id}/concepts", summary="List course concepts with anchors and metrics")
async def list_concepts(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    course = await get_course_for_read_or_404(db, course_id, user=user)
    return await list_course_concepts_with_metrics(
        db, course_id=course_id, user_id=user.id, course_owner_id=course.user_id
    )


@router.post("/{course_id}/concepts/extract", summary="Run incremental concept extraction")
async def trigger_concept_extraction(
    course_id: uuid.UUID,
    body: ConceptExtractRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    result = await extract_course_concepts_incremental(
        db,
        course_id=course_id,
        dry_run=body.dry_run,
        force=body.force,
        max_nodes=body.max_nodes,
        max_concepts_per_node=body.max_concepts_per_node,
        max_concepts_per_run=body.max_concepts_per_run,
    )
    if not body.dry_run:
        await db.commit()
    return result


@router.post("/{course_id}/concepts/merge", summary="Merge source concepts into a target concept")
async def merge_course_concepts(
    course_id: uuid.UUID,
    body: ConceptMergeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    result = await merge_concepts(
        db,
        course_id=course_id,
        source_ids=body.source_concept_ids,
        target_id=body.target_concept_id,
    )
    await db.commit()
    return result


@router.patch("/{course_id}/concepts/{concept_id}", summary="Rename or edit a concept")
async def update_course_concept(
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
    body: ConceptRenameRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    result = await rename_concept(
        db,
        course_id=course_id,
        concept_id=concept_id,
        new_name=body.name,
        description=body.description,
    )
    await db.commit()
    return result


@router.delete("/{course_id}/concepts/{concept_id}", summary="Delete a concept")
async def delete_course_concept(
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    result = await delete_concept(db, course_id=course_id, concept_id=concept_id)
    await db.commit()
    return result


class ConceptSrsActionRequest(BaseModel):
    action: Literal["easy", "suspend", "resume", "reschedule"]
    due_date: Optional[date] = None
    offset_days: Optional[int] = Field(default=None, ge=0, le=365)


@router.post(
    "/{course_id}/concepts/{concept_id}/srs-action",
    summary="Apply concept-level SRS action (easy / suspend / resume / reschedule)",
)
async def concept_srs_action(
    course_id: uuid.UUID,
    concept_id: uuid.UUID,
    body: ConceptSrsActionRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services.loom_mastery import apply_concept_srs_action

    await get_course_for_read_or_404(db, course_id, user=user)
    result = await apply_concept_srs_action(
        db,
        user_id=user.id,
        course_id=course_id,
        concept_id=concept_id,
        action=body.action,
        due_date=body.due_date,
        offset_days=body.offset_days,
    )
    await db.commit()
    return result
