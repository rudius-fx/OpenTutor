"""三档注册模式（closed / invite_only / open）与邀请码原子管理服务。"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from libs.exceptions import NotFoundError, ValidationError
from models.invite_code import InviteCode
from models.system_setting import SystemSetting
from services.auth.device_tokens import as_aware_utc

RegistrationMode = Literal["closed", "invite_only", "open"]
VALID_REGISTRATION_MODES = frozenset({"closed", "invite_only", "open"})
DEFAULT_REGISTRATION_MODE: RegistrationMode = "invite_only"
REGISTRATION_MODE_KEY = "registration_mode"

# 剔除易混淆字符 0/O/1/I/L
_INVITE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def normalize_invite_code(raw: str | None) -> str:
    return (raw or "").strip().upper()


def _generate_invite_code_string() -> str:
    part1 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    return f"OT-{part1}-{part2}"


async def get_registration_mode(db: AsyncSession) -> RegistrationMode:
    """读取当前全局注册模式，未配置时默认 invite_only。"""
    row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == REGISTRATION_MODE_KEY))
    ).scalar_one_or_none()
    if row and isinstance(row.value_json, dict):
        mode = row.value_json.get("mode")
        if mode in VALID_REGISTRATION_MODES:
            return mode
    return DEFAULT_REGISTRATION_MODE


async def set_registration_mode(
    db: AsyncSession,
    mode: RegistrationMode,
    *,
    updated_by: uuid.UUID | None = None,
) -> RegistrationMode:
    """写入全局注册模式（不提交事务）。"""
    if mode not in VALID_REGISTRATION_MODES:
        raise ValidationError(f"Invalid registration mode '{mode}'.")
    now = datetime.now(timezone.utc)
    row = (
        await db.execute(select(SystemSetting).where(SystemSetting.key == REGISTRATION_MODE_KEY))
    ).scalar_one_or_none()
    if row is None:
        row = SystemSetting(
            key=REGISTRATION_MODE_KEY,
            value_json={"mode": mode},
            updated_by=updated_by,
            updated_at=now,
        )
        db.add(row)
    else:
        row.value_json = {"mode": mode}
        row.updated_by = updated_by
        row.updated_at = now
    await db.flush()
    return mode


async def create_invite_code(
    db: AsyncSession,
    *,
    created_by: uuid.UUID | None,
    max_uses: int = 1,
    expires_in_hours: int | None = None,
    note: str | None = None,
) -> InviteCode:
    """创建一枚新邀请码（不提交事务）。"""
    if max_uses < 1 or max_uses > 1000:
        raise ValidationError("max_uses must be between 1 and 1000.")
    expires_at: datetime | None = None
    if expires_in_hours is not None:
        if expires_in_hours < 1 or expires_in_hours > 8760:
            raise ValidationError("expires_in_hours must be between 1 and 8760.")
        expires_at = datetime.now(timezone.utc) + timedelta(hours=expires_in_hours)

    cleaned_note = (note or "").strip()[:200] or None

    code_str = _generate_invite_code_string()
    for _ in range(8):
        exists = (
            await db.execute(select(InviteCode.id).where(InviteCode.code == code_str))
        ).scalar_one_or_none()
        if exists is None:
            break
        code_str = _generate_invite_code_string()

    invite = InviteCode(
        id=uuid.uuid4(),
        code=code_str,
        created_by=created_by,
        note=cleaned_note,
        max_uses=max_uses,
        used_count=0,
        expires_at=expires_at,
    )
    db.add(invite)
    await db.flush()
    return invite


async def list_invite_codes(db: AsyncSession) -> list[InviteCode]:
    result = await db.execute(select(InviteCode).order_by(InviteCode.created_at.desc()))
    return list(result.scalars().all())


async def revoke_invite_code(db: AsyncSession, code_id: uuid.UUID) -> InviteCode:
    invite = (
        await db.execute(select(InviteCode).where(InviteCode.id == code_id))
    ).scalar_one_or_none()
    if invite is None:
        raise NotFoundError("InviteCode", code_id)
    if invite.revoked_at is None:
        invite.revoked_at = datetime.now(timezone.utc)
        await db.flush()
    return invite


async def consume_invite_code_or_raise(db: AsyncSession, raw_code: str | None) -> InviteCode:
    """在当前事务内校验并原子核销一次邀请码使用额度（防并发超用）。"""
    code = normalize_invite_code(raw_code)
    if not code:
        raise ValidationError("An invite code is required to register.")

    invite = (
        await db.execute(select(InviteCode).where(func.upper(InviteCode.code) == code))
    ).scalar_one_or_none()
    if invite is None:
        raise ValidationError("Invalid invite code.")
    if invite.revoked_at is not None:
        raise ValidationError("This invite code has been revoked.")

    now = datetime.now(timezone.utc)
    exp = as_aware_utc(invite.expires_at)
    if exp is not None and exp <= now:
        raise ValidationError("This invite code has expired.")
    if invite.used_count >= invite.max_uses:
        raise ValidationError("This invite code has reached its usage limit.")

    # 带条件原子自增，杜绝并发超用
    res = await db.execute(
        update(InviteCode)
        .where(
            InviteCode.id == invite.id,
            InviteCode.revoked_at.is_(None),
            InviteCode.used_count < InviteCode.max_uses,
        )
        .values(used_count=InviteCode.used_count + 1)
    )
    if res.rowcount != 1:
        raise ValidationError("This invite code is no longer available.")
    return invite
