"""管理员治理路由：注册模式、邀请码、用户角色/启停与重置密码。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from libs.exceptions import NotFoundError, ValidationError
from models.course import Course
from models.invite_code import InviteCode
from models.user import User
from models.user_ai_credential import UserAICredential
from services.auth.device_tokens import as_aware_utc
from services.auth.guest import GUEST_USER_EMAIL, is_guest_user
from services.auth.password import hash_password
from services.auth.registration import (
    RegistrationMode,
    create_invite_code,
    get_registration_mode,
    list_invite_codes,
    revoke_invite_code,
    set_registration_mode,
)
from services.auth.roles import get_user_role, require_admin, require_jwt_admin
from services.llm.usage import get_admin_usage_by_users
from services.llm.user_credentials import PERSONAL_CLOUD_PROVIDER_SET, invalidate_user_ai_cache

router = APIRouter()


def _iso_utc(dt: datetime | None) -> str | None:
    aware = as_aware_utc(dt)
    return aware.isoformat() if aware is not None else None


class RegistrationSettingsResponse(BaseModel):
    registration_mode: RegistrationMode


class RegistrationSettingsUpdateRequest(BaseModel):
    registration_mode: RegistrationMode


class InviteCodeCreateRequest(BaseModel):
    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_in_hours: int | None = Field(default=None, ge=1, le=8760)
    note: str | None = Field(default=None, max_length=200)


class InviteCodeResponse(BaseModel):
    id: str
    code: str
    note: str | None = None
    max_uses: int
    used_count: int
    expires_at: str | None = None
    revoked_at: str | None = None
    created_at: str | None = None
    is_active: bool


class AdminUserItem(BaseModel):
    id: str
    email: str | None = None
    name: str
    role: Literal["admin", "user"]
    is_active: bool
    allow_shared_ai: bool = False
    has_personal_llm: bool = False
    has_personal_mineru: bool = False
    created_at: str | None = None
    course_count: int = 0


class AdminUserUpdateRequest(BaseModel):
    role: Literal["admin", "user"] | None = None
    is_active: bool | None = None
    allow_shared_ai: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=100)


def _credential_flags(cred: UserAICredential | None) -> tuple[bool, bool]:
    """基于密文记录判定用户是否配置了个人 LLM 与 MinerU（无需解密）。"""
    if cred is None:
        return False, False
    keys = cred.encrypted_provider_keys if isinstance(cred.encrypted_provider_keys, dict) else {}
    prov = (cred.llm_provider or "").strip().lower()
    has_llm = (
        prov in PERSONAL_CLOUD_PROVIDER_SET
        and bool(keys.get(prov))
        and (prov != "custom" or bool((cred.llm_base_url or "").strip()))
    )
    has_mineru = bool((cred.encrypted_mineru_token or "").strip())
    return has_llm, has_mineru


class AdminResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=128)


def _serialize_invite(invite: InviteCode) -> InviteCodeResponse:
    now = datetime.now(timezone.utc)
    exp = as_aware_utc(invite.expires_at)
    expired = exp is not None and exp <= now
    active = invite.revoked_at is None and (not expired) and invite.used_count < invite.max_uses
    return InviteCodeResponse(
        id=str(invite.id),
        code=invite.code,
        note=invite.note,
        max_uses=invite.max_uses,
        used_count=invite.used_count,
        expires_at=_iso_utc(invite.expires_at),
        revoked_at=_iso_utc(invite.revoked_at),
        created_at=_iso_utc(invite.created_at),
        is_active=active,
    )


@router.get("/registration-settings", response_model=RegistrationSettingsResponse)
async def read_registration_settings(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return RegistrationSettingsResponse(registration_mode=await get_registration_mode(db))


@router.put("/registration-settings", response_model=RegistrationSettingsResponse)
async def update_registration_settings(
    body: RegistrationSettingsUpdateRequest,
    admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    mode = await set_registration_mode(db, body.registration_mode, updated_by=admin.id)
    await db.commit()
    return RegistrationSettingsResponse(registration_mode=mode)


@router.get("/invite-codes", response_model=list[InviteCodeResponse])
async def admin_list_invite_codes(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    codes = await list_invite_codes(db)
    return [_serialize_invite(c) for c in codes]


@router.post("/invite-codes", response_model=InviteCodeResponse, status_code=201)
async def admin_create_invite_code(
    body: InviteCodeCreateRequest,
    admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    invite = await create_invite_code(
        db,
        created_by=admin.id,
        max_uses=body.max_uses,
        expires_in_hours=body.expires_in_hours,
        note=body.note,
    )
    await db.commit()
    await db.refresh(invite)
    return _serialize_invite(invite)


@router.delete("/invite-codes/{code_id}", response_model=InviteCodeResponse)
async def admin_revoke_invite_code(
    code_id: uuid.UUID,
    _admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    invite = await revoke_invite_code(db, code_id)
    await db.commit()
    await db.refresh(invite)
    return _serialize_invite(invite)


@router.get("/users", response_model=list[AdminUserItem])
async def admin_list_users(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    users = (
        await db.execute(
            select(User)
            .where(func.lower(func.coalesce(User.email, "")) != GUEST_USER_EMAIL)
            .order_by(User.created_at.asc())
        )
    ).scalars().all()

    counts_rows = (
        await db.execute(
            select(Course.user_id, func.count(Course.id)).group_by(Course.user_id)
        )
    ).all()
    course_counts = {uid: int(cnt) for uid, cnt in counts_rows}

    cred_rows = (await db.execute(select(UserAICredential))).scalars().all()
    cred_by_user = {row.user_id: row for row in cred_rows}

    out: list[AdminUserItem] = []
    for u in users:
        role_val: Literal["admin", "user"] = "admin" if u.role == "admin" else "user"
        has_llm, has_mineru = _credential_flags(cred_by_user.get(u.id))
        out.append(
            AdminUserItem(
                id=str(u.id),
                email=u.email,
                name=u.name,
                role=role_val,
                is_active=bool(u.is_active),
                allow_shared_ai=(role_val == "admin") or bool(getattr(u, "allow_shared_ai", False)),
                has_personal_llm=has_llm,
                has_personal_mineru=has_mineru,
                created_at=_iso_utc(u.created_at),
                course_count=course_counts.get(u.id, 0),
            )
        )
    return out


@router.patch("/users/{user_id}", response_model=AdminUserItem)
async def admin_update_user(
    user_id: uuid.UUID,
    body: AdminUserUpdateRequest,
    admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if target is None:
        raise NotFoundError("User", user_id)
    if is_guest_user(target) or get_user_role(target) == "guest":
        raise ValidationError("Built-in guest account must be managed via guest settings.")
    if target.id == admin.id and body.is_active is False:
        raise ValidationError("You cannot disable your own administrator account.")

    changed = False
    ai_cache_dirty = False
    if body.role is not None and body.role != target.role:
        target.role = body.role
        if body.role == "admin":
            target.allow_shared_ai = True
        changed = True
        ai_cache_dirty = True
    if body.is_active is not None and body.is_active != target.is_active:
        target.is_active = body.is_active
        changed = True
        ai_cache_dirty = True
    if body.allow_shared_ai is not None and body.allow_shared_ai != bool(getattr(target, "allow_shared_ai", False)):
        target.allow_shared_ai = body.allow_shared_ai
        changed = True
        ai_cache_dirty = True
    if body.name is not None:
        cleaned = body.name.strip()
        if not cleaned:
            raise ValidationError("Name cannot be empty.")
        if cleaned != target.name:
            target.name = cleaned
            changed = True

    if changed:
        # 写锁内先 flush 再核查剩余活跃管理员数，彻底消除并发 TOCTOU 锁死风险
        await db.flush()
        remaining_admins = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(User)
                    .where(
                        User.role == "admin",
                        User.is_active.is_(True),
                        func.lower(func.coalesce(User.email, "")) != GUEST_USER_EMAIL,
                    )
                )
            ).scalar_one()
        )
        if remaining_admins < 1:
            await db.rollback()
            raise ValidationError("Cannot demote or disable the last active administrator.")
        await db.commit()
        await db.refresh(target)
        if ai_cache_dirty:
            invalidate_user_ai_cache(target.id)

    course_count = int(
        (
            await db.execute(
                select(func.count(Course.id)).where(Course.user_id == target.id)
            )
        ).scalar_one()
    )
    cred = (
        await db.execute(select(UserAICredential).where(UserAICredential.user_id == target.id))
    ).scalar_one_or_none()
    has_llm, has_mineru = _credential_flags(cred)
    role_val: Literal["admin", "user"] = "admin" if target.role == "admin" else "user"
    return AdminUserItem(
        id=str(target.id),
        email=target.email,
        name=target.name,
        role=role_val,
        is_active=bool(target.is_active),
        allow_shared_ai=(role_val == "admin") or bool(getattr(target, "allow_shared_ai", False)),
        has_personal_llm=has_llm,
        has_personal_mineru=has_mineru,
        created_at=_iso_utc(target.created_at),
        course_count=course_count,
    )


@router.get("/usage/users")
async def admin_usage_by_users(
    days: int = Query(30, ge=1, le=365),
    credential_source: Literal["all", "personal", "shared"] = Query("all"),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """管理员分人用量统计看板（支持时间窗与 personal/shared 来源筛选）。"""
    return await get_admin_usage_by_users(db, days=days, credential_source=credential_source)


@router.post("/users/{user_id}/reset-password")
async def admin_reset_user_password(
    user_id: uuid.UUID,
    body: AdminResetPasswordRequest,
    admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    target = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if target is None:
        raise NotFoundError("User", user_id)
    if is_guest_user(target) or get_user_role(target) == "guest":
        raise ValidationError("Cannot reset password for the built-in guest account.")
    if target.id == admin.id:
        raise ValidationError("Use the change-password endpoint to update your own password.")

    target.hashed_password = hash_password(body.new_password)
    await db.commit()
    return {"status": "ok", "user_id": str(target.id)}
