"""M1d 测验/考试轮次路由（须在 quiz_submission 之前注册，避免与 GET /{course_id} 冲突）。"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from schemas.quiz import (
    QuizRoundAbandonResponse,
    QuizRoundDetailResponse,
    QuizRoundStartRequest,
    QuizRoundSummaryResponse,
)
from services.auth.dependency import get_current_user
from services.course_access import get_course_for_read_or_404
from services.practice.quiz_rounds import (
    abandon_quiz_round,
    get_active_round,
    list_past_rounds,
    start_quiz_round,
)

router = APIRouter()


@router.post("/rounds", response_model=QuizRoundDetailResponse, summary="Start a quiz or exam round")
async def create_round(
    body: QuizRoundStartRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, body.course_id, user=user)
    detail = await start_quiz_round(
        db,
        user_id=user.id,
        course_id=body.course_id,
        kind=body.kind,
        content_node_id=body.content_node_id,
        problem_ids=body.problem_ids,
        limit=body.limit,
    )
    await db.commit()
    return QuizRoundDetailResponse(**detail)


@router.get(
    "/rounds/active",
    response_model=QuizRoundDetailResponse | None,
    summary="Get active quiz round for a course",
)
async def fetch_active_round(
    course_id: uuid.UUID = Query(...),
    kind: Literal["quiz", "exam"] = Query(default="quiz"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    detail, mutated = await get_active_round(
        db,
        user_id=user.id,
        course_id=course_id,
        kind=kind,
    )
    if mutated:
        await db.commit()
    return QuizRoundDetailResponse(**detail) if detail is not None else None


@router.get(
    "/rounds/history",
    response_model=list[QuizRoundSummaryResponse],
    summary="List past completed or abandoned quiz rounds",
)
async def fetch_past_rounds(
    course_id: uuid.UUID = Query(...),
    kind: Literal["quiz", "exam"] | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_course_for_read_or_404(db, course_id, user=user)
    items = await list_past_rounds(
        db,
        user_id=user.id,
        course_id=course_id,
        kind=kind,
        limit=limit,
    )
    return [QuizRoundSummaryResponse(**item) for item in items]


@router.post(
    "/rounds/{round_id}/abandon",
    response_model=QuizRoundAbandonResponse,
    summary="Abandon an in-progress quiz round",
)
async def abandon_round(
    round_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    res = await abandon_quiz_round(db, user_id=user.id, round_id=round_id)
    await db.commit()
    return QuizRoundAbandonResponse(**res)
