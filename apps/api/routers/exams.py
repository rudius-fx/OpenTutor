"""D20 模拟考试路由（挂载于 /api/exams）。

注意：静态前缀路径 ``/rounds/{round_id}*`` 必须注册在动态路径 ``/{course_id}*`` 之前，
避免 FastAPI 路由表被 ``course_id`` 提前匹配。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from schemas.exam import (
    ExamAbandonResponse,
    ExamFilterRequest,
    ExamHistoryItem,
    ExamPreviewResponse,
    ExamReportResponse,
    ExamRoundActiveResponse,
    ExamStartRequest,
    ExamSubmitRequest,
)
from services.auth.dependency import get_current_user
from services.course_access import get_course_or_404
from services.practice.exam_service import (
    abandon_exam_round,
    get_active_exam_round,
    get_exam_report,
    list_exam_history,
    preview_exam_pool,
    start_exam_round,
    submit_exam_round,
)

router = APIRouter()


@router.get(
    "/rounds/{round_id}",
    response_model=ExamReportResponse,
    summary="Get completed exam report",
    description="Return score breakdown and per-question review for a submitted or abandoned exam round.",
)
async def fetch_exam_report(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    report = await get_exam_report(db, user_id=user.id, round_id=round_id)
    return ExamReportResponse(**report)


@router.post(
    "/rounds/{round_id}/submit",
    response_model=ExamReportResponse,
    summary="Submit an entire mock exam",
    description="Grade all answers, persist results/wrong-answers/FSRS/concept mastery atomically, and return the exam report.",
)
async def submit_exam(
    round_id: uuid.UUID,
    body: ExamSubmitRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    report = await submit_exam_round(
        db,
        user_id=user.id,
        round_id=round_id,
        answers=[item.model_dump() for item in body.answers],
    )
    await db.commit()
    return ExamReportResponse(**report)


@router.post(
    "/rounds/{round_id}/abandon",
    response_model=ExamAbandonResponse,
    summary="Abandon an in-progress mock exam",
)
async def abandon_exam(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await abandon_exam_round(db, user_id=user.id, round_id=round_id)
    await db.commit()
    return ExamAbandonResponse(**res)


@router.post(
    "/{course_id}/preview",
    response_model=ExamPreviewResponse,
    summary="Preview eligible problems for a mock exam",
)
async def preview_exam(
    course_id: uuid.UUID,
    body: ExamFilterRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    req = body or ExamFilterRequest()
    res = await preview_exam_pool(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_ids=req.content_node_ids,
        concept_ids=req.concept_ids,
        question_types=req.question_types,
        difficulty_layers=req.difficulty_layers,
        source_priorities=req.source_priorities,
        unanswered_only=req.unanswered_only,
    )
    return ExamPreviewResponse(**res)


@router.post(
    "/{course_id}/start",
    response_model=ExamRoundActiveResponse,
    summary="Start a mock exam round",
)
async def start_exam(
    course_id: uuid.UUID,
    body: ExamStartRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    req = body or ExamStartRequest()
    detail = await start_exam_round(
        db,
        user_id=user.id,
        course_id=course_id,
        content_node_ids=req.content_node_ids,
        concept_ids=req.concept_ids,
        question_types=req.question_types,
        difficulty_layers=req.difficulty_layers,
        source_priorities=req.source_priorities,
        unanswered_only=req.unanswered_only,
        total_count=req.total_count,
        difficulty_quotas=req.difficulty_quotas,
        duration_minutes=req.duration_minutes,
        replace_active_exam=req.replace_active_exam,
    )
    await db.commit()
    return ExamRoundActiveResponse(**detail)


@router.get(
    "/{course_id}/active",
    response_model=ExamRoundActiveResponse | None,
    summary="Get current in-progress mock exam",
)
async def fetch_active_exam(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    detail, mutated = await get_active_exam_round(db, user_id=user.id, course_id=course_id)
    if mutated:
        await db.commit()
    return ExamRoundActiveResponse(**detail) if detail is not None else None


@router.get(
    "/{course_id}/history",
    response_model=list[ExamHistoryItem],
    summary="List past mock exam rounds for a course",
)
async def fetch_exam_history(
    course_id: uuid.UUID,
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_or_404(db, course_id, user_id=user.id)
    items = await list_exam_history(db, user_id=user.id, course_id=course_id, limit=limit)
    return [ExamHistoryItem(**item) for item in items]
