"""Shared helpers for resolving database records consistently."""

import uuid
from typing import Literal, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError
from models.course import Course

T = TypeVar("T")

CourseVisibility = Literal["private", "internal_public", "guest_public"]
VALID_COURSE_VISIBILITIES = frozenset({"private", "internal_public", "guest_public"})


def get_course_visibility(course: Course | None) -> CourseVisibility:
    """读取课程三档可见性（兼容历史仅写 metadata.guest_accessible 的课程）。"""
    if course is None:
        return "private"
    vis = getattr(course, "visibility", None)
    if vis in ("internal_public", "guest_public"):
        return vis
    meta = getattr(course, "metadata_", None)
    if isinstance(meta, dict) and meta.get("guest_accessible") is True:
        return "guest_public"
    return "private"


def is_course_owner(course: Course | None, user) -> bool:
    from services.auth.guest import is_guest_user

    if course is None or user is None or is_guest_user(user):
        return False
    return getattr(course, "user_id", None) == getattr(user, "id", None)


def can_read_course(course: Course | None, user) -> bool:
    """判定用户是否具备读取目标课程的权限（支持三档可见性）。"""
    from services.auth.guest import is_guest_user

    if course is None or user is None:
        return False
    vis = get_course_visibility(course)
    if is_guest_user(user):
        return vis == "guest_public"
    if course.user_id == getattr(user, "id", None):
        return True
    return vis in ("internal_public", "guest_public")


async def list_readable_courses(db: AsyncSession, *, user) -> list[Course]:
    """查询当前用户有权限读取的全部课程（自有课 + 公开课）。"""
    from services.auth.guest import is_guest_user

    result = await db.execute(select(Course).order_by(Course.updated_at.desc(), Course.created_at.desc()))
    all_courses = list(result.scalars().all())
    if is_guest_user(user):
        return [c for c in all_courses if get_course_visibility(c) == "guest_public"]
    return [c for c in all_courses if can_read_course(c, user)]


async def get_or_404(
    db: AsyncSession,
    model: type[T],
    record_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    label: str | None = None,
) -> T:
    """Return a record by primary key or raise NotFoundError.

    When ``user_id`` is provided, also checks ownership via the model's
    ``user_id`` column (if it exists).
    """
    query = select(model).where(model.id == record_id)  # type: ignore[attr-defined]
    if user_id is not None and hasattr(model, "user_id"):
        query = query.where(model.user_id == user_id)  # type: ignore[attr-defined]

    result = await db.execute(query)
    obj = result.scalar_one_or_none()
    if not obj:
        raise NotFoundError(label or model.__name__, record_id)  # type: ignore[attr-defined]
    return obj


async def get_course_or_404(
    db: AsyncSession,
    course_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
) -> Course:
    """Return a course or raise 404 (owner-only when user_id is provided)."""
    return await get_or_404(db, Course, course_id, user_id=user_id, label="Course")


async def get_course_for_read_or_404(
    db: AsyncSession,
    course_id: uuid.UUID,
    *,
    user,
) -> Course:
    """支持三档可见性的统一课程读取鉴权入口（无权访问的私有课程一律返回 404）。"""
    course = await get_or_404(db, Course, course_id, label="Course")
    if not can_read_course(course, user):
        raise NotFoundError("Course", course_id)
    return course
