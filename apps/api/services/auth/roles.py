"""统一三角色模型（admin / user / guest）与权限依赖守卫。"""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, Request

from libs.exceptions import PermissionDeniedError
from models.user import User
from services.auth import dependency as auth_dependency
from services.auth.guest import is_guest_user

UserRole = Literal["admin", "user", "guest"]
VALID_MANAGED_ROLES = frozenset({"admin", "user"})


def is_single_user_no_auth_mode() -> bool:
    """判断当前是否处于本地单用户无鉴权开发/桌面模式（与测试 monkeypatch 对齐）。"""
    cfg = auth_dependency.settings
    return cfg.deployment_mode == "single_user" and not cfg.auth_enabled


def get_user_role(user: User | None) -> UserRole:
    """解析用户当前权威角色（始终使用 getattr 兼容测试 SimpleNamespace 覆盖对象）。"""
    if user is None:
        return "user"
    if is_guest_user(user) or getattr(user, "role", None) == "guest":
        return "guest"
    if is_single_user_no_auth_mode():
        return "admin"
    if getattr(user, "role", None) == "admin":
        return "admin"
    return "user"


def is_admin_user(user: User | None) -> bool:
    return get_user_role(user) == "admin"


async def require_non_guest(
    user: User = Depends(auth_dependency.get_current_user),
) -> User:
    """拦截访客账号，允许所有已登录正式用户（admin / user）。"""
    if is_guest_user(user) or get_user_role(user) == "guest":
        raise PermissionDeniedError("Guest accounts cannot perform this action.")
    return user


async def require_jwt_non_guest(
    request: Request,
    user: User = Depends(require_non_guest),
) -> User:
    """高敏个人写操作守卫：本地单机无鉴权放行，其余情形要求正式用户交互式 JWT 会话（拦截访客与设备令牌）。"""
    if is_single_user_no_auth_mode():
        return user
    if getattr(request.state, "auth_method", None) != "jwt":
        raise PermissionDeniedError("This action requires an interactive JWT session.")
    return user


async def require_admin(
    user: User = Depends(auth_dependency.get_current_user),
) -> User:
    """仅允许管理员访问。"""
    if not is_admin_user(user):
        raise PermissionDeniedError("Administrator privileges required.")
    return user


async def require_jwt_admin(
    request: Request,
    user: User = Depends(require_admin),
) -> User:
    """高敏管理员写操作守卫：本地单机无鉴权放行，其余情形强制要求交互式 JWT 会话（拦截设备令牌）。"""
    if is_single_user_no_auth_mode():
        return user
    if getattr(request.state, "auth_method", None) != "jwt":
        raise PermissionDeniedError("This administrative action requires an interactive JWT session.")
    return user
