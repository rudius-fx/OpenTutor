"""访客账号（只读浏览开放课程 + 零 LLM 做卷）的统一身份识别、总开关与路由白名单策略。"""

from __future__ import annotations

import re
import uuid
from typing import Literal

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import PermissionDeniedError
from models.course import Course
from models.user import User

GUEST_USER_EMAIL = "guest@opentutor.local"
GUEST_USER_NAME = "Guest"

_UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

# 显式 Fail-Closed 路由白名单：仅允许只读开放课程端点 + 零 LLM 做卷端点
_GUEST_ALLOWED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/api/health$")),
    ("GET", re.compile(r"^/api/auth/status$")),
    ("GET", re.compile(r"^/api/auth/me$")),
    ("GET", re.compile(r"^/api/courses/?$")),
    ("GET", re.compile(r"^/api/courses/overview$")),
    ("GET", re.compile(rf"^/api/courses/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/courses/{_UUID_RE}/content-tree$")),
    ("GET", re.compile(rf"^/api/courses/{_UUID_RE}/concepts$")),
    ("GET", re.compile(rf"^/api/progress/courses/{_UUID_RE}/knowledge-graph$")),
    ("GET", re.compile(rf"^/api/notes/generated/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/notes/generated/{_UUID_RE}/by-node/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/question-bank/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/question-bank/{_UUID_RE}/summary$")),
    ("GET", re.compile(rf"^/api/question-bank/{_UUID_RE}/source-labels$")),
    ("POST", re.compile(rf"^/api/question-bank/{_UUID_RE}/practice-set$")),
    ("GET", re.compile(rf"^/api/quiz/problems/{_UUID_RE}$")),
    ("POST", re.compile(r"^/api/quiz/submit$")),
    ("GET", re.compile(rf"^/api/exams/{_UUID_RE}/papers$")),
    ("GET", re.compile(rf"^/api/exams/papers/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/exams/papers/{_UUID_RE}/export$")),
    ("GET", re.compile(rf"^/api/exams/{_UUID_RE}/active$")),
    ("GET", re.compile(rf"^/api/exams/{_UUID_RE}/history$")),
    ("POST", re.compile(rf"^/api/exams/papers/{_UUID_RE}/start$")),
    ("POST", re.compile(rf"^/api/exams/papers/{_UUID_RE}/grade-guest$")),
    ("GET", re.compile(r"^/api/problem-sets/?$")),
    ("GET", re.compile(rf"^/api/problem-sets/{_UUID_RE}$")),
    ("GET", re.compile(rf"^/api/problem-sets/{_UUID_RE}/problems$")),
    ("POST", re.compile(rf"^/api/problem-sets/{_UUID_RE}/practice-set$")),
    ("GET", re.compile(rf"^/api/problem-sets/{_UUID_RE}/exams/active$")),
    ("GET", re.compile(rf"^/api/problem-sets/{_UUID_RE}/exams/history$")),
    ("POST", re.compile(rf"^/api/problem-sets/{_UUID_RE}/sections/{_UUID_RE}/exam/start$")),
    ("POST", re.compile(rf"^/api/problem-sets/{_UUID_RE}/sections/{_UUID_RE}/exam/grade-guest$")),
)


def is_guest_user(user: User | None) -> bool:
    """判断用户是否为内置访客账号（兼容测试 SimpleNamespace 对象）。"""
    if user is None:
        return False
    return (getattr(user, "email", None) or "").strip().lower() == GUEST_USER_EMAIL


def get_user_role(user: User | None) -> Literal["admin", "user", "guest"]:
    from services.auth.roles import get_user_role as _get_user_role

    return _get_user_role(user)


def is_course_guest_accessible(course: Course | None) -> bool:
    """读取课程 metadata 中的 guest_accessible 开关（默认关闭）。"""
    if course is None:
        return False
    meta = getattr(course, "metadata_", None)
    return isinstance(meta, dict) and meta.get("guest_accessible") is True


def enforce_guest_route_policy(request: Request, user: User) -> None:
    """在依赖层统一拦截访客对非白名单接口的一切访问（默认 Fail-Closed）。"""
    if not is_guest_user(user):
        return
    method = request.method.upper()
    path = request.url.path
    for allowed_method, pattern in _GUEST_ALLOWED_PATTERNS:
        if method == allowed_method and pattern.match(path):
            return
    raise PermissionDeniedError(
        "Guest accounts have read-only access to public courses and exam practice only."
    )


async def get_guest_user(db: AsyncSession) -> User | None:
    res = await db.execute(select(User).where(func.lower(User.email) == GUEST_USER_EMAIL))
    return res.scalar_one_or_none()


async def get_guest_access_enabled(db: AsyncSession) -> bool:
    """访客开关状态直接映射内置访客行的 is_active，关闭后已签发访客 JWT 立即失效。"""
    guest = await get_guest_user(db)
    return bool(guest is not None and guest.is_active)


async def set_guest_access_enabled(db: AsyncSession, enabled: bool) -> bool:
    """开启或关闭访客总开关（不私自 commit）。"""
    guest = await get_guest_user(db)
    if guest is None:
        if not enabled:
            return False
        guest = User(
            id=uuid.uuid4(),
            name=GUEST_USER_NAME,
            email=GUEST_USER_EMAIL,
            hashed_password=None,
            role="guest",
            is_active=True,
        )
        db.add(guest)
        await db.flush()
        return True

    guest.is_active = bool(enabled)
    await db.flush()
    return bool(guest.is_active)


async def get_or_403_active_guest_user(db: AsyncSession) -> User:
    """仅当已有管理员账号且访客总开关开启时返回活跃访客用户，否则抛 403。"""
    owner_count = int(
        (
            await db.execute(
                select(func.count()).select_from(User).where(User.hashed_password.isnot(None))
            )
        ).scalar_one()
    )
    if owner_count == 0:
        raise PermissionDeniedError("Guest access is unavailable before an owner account is created.")

    guest = await get_guest_user(db)
    if guest is None or not guest.is_active:
        raise PermissionDeniedError("Guest access is currently disabled by the administrator.")
    return guest
