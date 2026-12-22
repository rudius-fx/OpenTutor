"""Today queue — what should be reviewed right now.

薄路由壳层：具体 7 步只读编排、防雪崩折叠、多课配额与时间预算裁剪全部收口于
``services/review/queue_builder.py``（L2 热点 2 拆分）。
"""

from typing import Any
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.params import Param as FastAPIParam
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from services.auth.dependency import get_current_user
from services.review.queue_builder import (  # noqa: F401 — re-exported for callers/tests
    CARD_BUDGET_SECONDS,
    DEFAULT_NEW_CARD_LIMIT,
    OVERDUE_THRESHOLD,
    build_today_queue,
)

router = APIRouter()


def _unwrap_param(value: Any) -> Any:
    """兼容单测直接调用路由函数时 FastAPI Query(...) 占位对象的默认值解包。"""
    return value.default if isinstance(value, FastAPIParam) else value


@router.get(
    "",
    summary="Get today's review queue",
    description=(
        "Return every problem (from `problem_srs`) and every flashcard (from the "
        "FSRS state inside `generated_assets` JSON) that is due now, merged into "
        "one list ordered by due time. Supports anti-avalanche concept collapsing, "
        "multi-course fair quota, and daily time budget clipping (100% read-only)."
    ),
)
async def get_today_queue(
    limit: int = Query(200, ge=1, le=1000, description="Maximum number of items/problems to return."),
    course_id: uuid.UUID | None = Query(None, description="Restrict the queue to one course."),
    problem_set_id: uuid.UUID | None = Query(None, description="Restrict the queue to one standalone problem set."),
    ahead_hours: int = Query(
        0,
        ge=0,
        le=168,
        description="Also return items falling due within this many hours (a look-ahead, not a reorder).",
    ),
    new_cards: int = Query(
        DEFAULT_NEW_CARD_LIMIT,
        ge=0,
        le=500,
        description="How many never-reviewed flashcards to admit (0 disables them).",
    ),
    sprint: bool = Query(
        True,
        description="Apply the exam sprint overlay (re-ranks only; never rewrites a schedule).",
    ),
    budget_minutes: int | None = Query(
        None,
        ge=5,
        le=240,
        description="Optional daily time budget in minutes (keeps at least 1 due item).",
    ),
    max_per_concept: int | None = Query(
        None,
        ge=1,
        le=20,
        description="Optional cap of due problems per concept bucket per course to prevent review avalanche.",
    ),
    course_quota: bool = Query(
        False,
        description="Interleave due items across courses via weighted round-robin (2:1 sprint vs normal).",
    ),
    exclude_suspended: bool = Query(
        True,
        description="Exclude problems marked as review_suspended.",
    ),
    exclude_out_of_scope: bool = Query(
        True,
        description="Exclude problems marked as out_of_scope in note_coverage.",
    ),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Build the today queue for the current user (read-only)."""
    return await build_today_queue(
        db,
        user_id=user.id,
        limit=_unwrap_param(limit),
        course_id=_unwrap_param(course_id),
        problem_set_id=_unwrap_param(problem_set_id),
        ahead_hours=_unwrap_param(ahead_hours),
        new_cards=_unwrap_param(new_cards),
        sprint=_unwrap_param(sprint),
        budget_minutes=_unwrap_param(budget_minutes),
        max_per_concept=_unwrap_param(max_per_concept),
        course_quota=_unwrap_param(course_quota),
        exclude_suspended=_unwrap_param(exclude_suspended),
        exclude_out_of_scope=_unwrap_param(exclude_out_of_scope),
    )


@router.get(
    "/shadow-diff",
    summary="Read-only shadow diff between problem-level and concept-level queues",
    description=(
        "Run both problem-level and concept-level queue builders in 100% read-only mode "
        "without changing any schedule or enabling concept scheduling, returning diff and observability metrics."
    ),
)
async def get_today_shadow_diff(
    limit: int = Query(200, ge=1, le=1000),
    course_id: uuid.UUID | None = Query(None),
    ahead_hours: int = Query(0, ge=0, le=168),
    sprint: bool = Query(True),
    budget_minutes: int | None = Query(None, ge=5, le=240),
    max_per_concept: int | None = Query(None, ge=1, le=20),
    course_quota: bool = Query(False),
    exclude_suspended: bool = Query(True),
    exclude_out_of_scope: bool = Query(True),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Build read-only shadow reconciliation report between problem and concept queues."""
    from services.review.concept_queue import build_shadow_diff

    return await build_shadow_diff(
        db,
        user_id=user.id,
        limit=_unwrap_param(limit),
        course_id=_unwrap_param(course_id),
        ahead_hours=_unwrap_param(ahead_hours),
        sprint=_unwrap_param(sprint),
        budget_minutes=_unwrap_param(budget_minutes),
        max_per_concept=_unwrap_param(max_per_concept),
        course_quota=_unwrap_param(course_quota),
        exclude_suspended=_unwrap_param(exclude_suspended),
        exclude_out_of_scope=_unwrap_param(exclude_out_of_scope),
    )
