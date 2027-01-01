"""题目集（ProblemSet）统一访问控制、治理权限校验与默认题集自动装配。

隐私与治理铁律（P7）：
- 访客（guest）仅可读 visibility='guest_public' 且未归档题集；
- 登录用户（含 admin）仅可读本人题集或 visibility in ('internal_public', 'guest_public') 题集；
  严禁管理员读取或操作他人的 private 私有题集；
- 编辑题干/章节/元信息仅限作者本人（can_edit_problem_set）；
- 管理员对他人公开题集仅拥有治理权（can_moderate_problem_set：调整 visibility 与 is_featured）；
- 仅管理员可将题集设为 guest_public 或修改 is_featured。
"""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, PermissionDeniedError, ValidationError
from models.course import Course
from models.problem_set import CourseProblemSet, ProblemSet, ProblemSetSection
from models.user import User
from services.auth.guest import is_guest_user
from services.auth.roles import is_admin_user

OrganizationMode = Literal["flat", "workbook", "past_papers"]
SectionType = Literal["chapter", "paper"]
ProblemSetVisibility = Literal["private", "internal_public", "guest_public"]

VALID_ORGANIZATION_MODES: tuple[OrganizationMode, ...] = ("flat", "workbook", "past_papers")
VALID_SECTION_TYPES: tuple[SectionType, ...] = ("chapter", "paper")
VALID_VISIBILITIES: tuple[ProblemSetVisibility, ...] = ("private", "internal_public", "guest_public")


def normalize_problem_set_visibility(raw: str | None) -> ProblemSetVisibility:
    val = (raw or "private").strip().lower()
    if val in VALID_VISIBILITIES:
        return val  # type: ignore[return-value]
    return "private"


def can_read_problem_set(ps: ProblemSet | None, user: User | None) -> bool:
    """判断用户是否有权读取该题目集（与 course_access.can_read_course 隐私隔离口径一致）。"""
    if ps is None or bool(getattr(ps, "is_archived", False)):
        return False
    vis = normalize_problem_set_visibility(getattr(ps, "visibility", None))
    if user is None or is_guest_user(user):
        return vis == "guest_public"
    if ps.owner_id == user.id:
        return True
    return vis in ("internal_public", "guest_public")


def can_edit_problem_set(ps: ProblemSet | None, user: User | None) -> bool:
    """仅作者本人（且非访客）可编辑题集内容、章节与题目。"""
    if ps is None or user is None or is_guest_user(user) or bool(getattr(ps, "is_archived", False)):
        return False
    return ps.owner_id == user.id


def can_moderate_problem_set(ps: ProblemSet | None, user: User | None) -> bool:
    """管理员对本人题集或任意他人公开题集拥有治理权（严禁接触他人 private 题集）。"""
    if ps is None or user is None or not is_admin_user(user) or bool(getattr(ps, "is_archived", False)):
        return False
    if ps.owner_id == user.id:
        return True
    vis = normalize_problem_set_visibility(getattr(ps, "visibility", None))
    return vis in ("internal_public", "guest_public")


def validate_visibility_change(
    ps: ProblemSet,
    user: User,
    *,
    new_visibility: str | None,
    new_featured: bool | None,
) -> tuple[ProblemSetVisibility, bool]:
    """按 P7 校验可见性与精选变更，返回最终合法的 (visibility, is_featured)。"""
    if is_guest_user(user):
        raise PermissionDeniedError("Guest users cannot change problem set visibility.")

    is_owner = ps.owner_id == user.id
    is_admin = is_admin_user(user)
    if not is_owner and not can_moderate_problem_set(ps, user):
        raise PermissionDeniedError("Only the owner or an administrator can update visibility.")

    current_vis = normalize_problem_set_visibility(ps.visibility)
    current_featured = bool(ps.is_featured)

    target_vis: ProblemSetVisibility = current_vis
    if new_visibility is not None:
        cleaned = new_visibility.strip().lower()
        if cleaned not in VALID_VISIBILITIES:
            raise ValidationError(
                f"Invalid visibility '{new_visibility}'. Allowed: {', '.join(VALID_VISIBILITIES)}."
            )
        target_vis = cleaned  # type: ignore[assignment]
        if target_vis == "guest_public" and not is_admin:
            raise PermissionDeniedError("Only administrators can publish a problem set to guests.")

    target_featured = current_featured
    if new_featured is not None and bool(new_featured) != current_featured:
        if not is_admin:
            raise PermissionDeniedError("Only administrators can feature or unfeature a problem set.")
        target_featured = bool(new_featured)

    # 下架至私有状态时自动取消精选，防止私有题集挂精选标记
    if target_vis == "private":
        target_featured = False

    return target_vis, target_featured


async def get_problem_set_for_read_or_404(
    db: AsyncSession,
    problem_set_id: uuid.UUID,
    user: User | None,
) -> ProblemSet:
    """读取用户可见的未归档题目集，无权或不存在统一抛 404 隐藏存在性。"""
    ps = (
        await db.execute(
            select(ProblemSet).where(
                ProblemSet.id == problem_set_id,
                ProblemSet.is_archived.is_(False),
            )
        )
    ).scalar_one_or_none()
    if ps is None or not can_read_problem_set(ps, user):
        raise NotFoundError("ProblemSet", problem_set_id)
    return ps


async def get_problem_set_for_edit_or_404(
    db: AsyncSession,
    problem_set_id: uuid.UUID,
    user: User,
) -> ProblemSet:
    """获取当前用户可编辑（归属本人）的题目集；非本人可读时抛 403，不可读抛 404。"""
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    if not can_edit_problem_set(ps, user):
        raise PermissionDeniedError("Only the problem set owner can edit its content.")
    return ps


async def get_problem_set_for_moderate_or_404(
    db: AsyncSession,
    problem_set_id: uuid.UUID,
    user: User,
) -> ProblemSet:
    """获取当前用户可治理（本人或管理员对公开题集）的题目集。"""
    ps = await get_problem_set_for_read_or_404(db, problem_set_id, user)
    if not (can_edit_problem_set(ps, user) or can_moderate_problem_set(ps, user)):
        raise PermissionDeniedError("You do not have permission to update this problem set.")
    return ps


async def ensure_course_default_problem_set(
    db: AsyncSession,
    course: Course,
) -> ProblemSet:
    """幂等获取或创建课程对应的默认题目集与 CourseProblemSet(is_default=True) 挂载。"""
    existing_ps = (
        await db.execute(
            select(ProblemSet)
            .join(CourseProblemSet, CourseProblemSet.problem_set_id == ProblemSet.id)
            .where(
                CourseProblemSet.course_id == course.id,
                CourseProblemSet.is_default.is_(True),
                ProblemSet.is_archived.is_(False),
            )
            .order_by(CourseProblemSet.sort_order.asc(), CourseProblemSet.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing_ps is not None:
        return existing_ps

    # v0.45.0 起新建课程始终私有，默认题集亦为私有（随时可在工坊发布共享）
    ps = ProblemSet(
        owner_id=course.user_id,
        title=(course.name or "Untitled Problem Set")[:200],
        description=course.description,
        organization_mode="flat",
        visibility="private",
        is_featured=False,
        is_course_default=True,
        metadata_={"default_for_course_id": str(course.id)},
    )
    db.add(ps)
    await db.flush()

    link = CourseProblemSet(
        course_id=course.id,
        problem_set_id=ps.id,
        sort_order=0,
        is_default=True,
    )
    db.add(link)
    await db.flush()
    return ps


async def ensure_course_default_problem_set_id(
    db: AsyncSession,
    course_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """按 course_id 幂等解析或创建课程默认题目集 ID（无课程对象时便捷入口）。"""
    if course_id is None:
        return None
    course = (await db.execute(select(Course).where(Course.id == course_id))).scalar_one_or_none()
    if course is None:
        return None
    ps = await ensure_course_default_problem_set(db, course)
    return ps.id


async def get_paper_section_or_404(
    db: AsyncSession,
    *,
    problem_set_id: uuid.UUID,
    section_id: uuid.UUID,
) -> ProblemSetSection:
    """加载题目集下的指定试卷分节（section_type='paper'），不存在则抛 404。"""
    sec = (
        await db.execute(
            select(ProblemSetSection).where(
                ProblemSetSection.id == section_id,
                ProblemSetSection.problem_set_id == problem_set_id,
                ProblemSetSection.section_type == "paper",
            )
        )
    ).scalar_one_or_none()
    if sec is None:
        raise NotFoundError("ProblemSetSection", section_id)
    return sec
