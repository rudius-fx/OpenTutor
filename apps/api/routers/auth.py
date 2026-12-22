"""Authentication endpoints: status, register, login, refresh.

The router is mounted unconditionally (see ``services/router_registry.py``).
When ``AUTH_ENABLED`` is false the three token endpoints answer **503**, not a
404: "this instance has authentication switched off" is a far more useful
answer than "no such route", and it removes the old trap where a 404 was the
only signal that the feature existed at all.

This instance is single-owner. The first account to receive a password owns it,
and registration closes at that point. A database created before authentication
existed already holds one passwordless user (``Local User`` or ``Owner``,
depending on which code path created it) with every course attached; the first
registration *adopts* that row instead of inserting a second one, so no existing
data is orphaned.
"""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    RegistrationClosedError,
    ValidationError,
)

from database import get_db
from models.device_token import DeviceToken
from models.user import User
from schemas.auth import (
    AuthStatusResponse,
    ChangePasswordRequest,
    DevicePairingCreateResponse,
    DevicePairingExchangeRequest,
    DevicePairingExchangeResponse,
    DeviceTokenItem,
    GuestSettingsResponse,
    GuestSettingsUpdateRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from services.auth.dependency import get_current_user, require_jwt_user
from services.auth.guest import (
    GUEST_USER_EMAIL,
    get_guest_access_enabled,
    get_or_403_active_guest_user,
    is_guest_user,
    set_guest_access_enabled,
)
from services.auth.registration import consume_invite_code_or_raise, get_registration_mode
from services.auth.roles import get_user_role, require_admin, require_jwt_admin
from services.auth.device_tokens import (
    PAIRING_CODE_TTL_SECONDS,
    as_aware_utc,
    create_pairing_code,
    exchange_pairing_code,
    is_exchange_rate_limited,
    record_exchange_failure,
)
from services.auth.password import hash_password, verify_password
from services.auth.jwt import JWTError, create_access_token, create_refresh_token, decode_token

router = APIRouter()

AUTH_DISABLED_DETAIL = (
    "Authentication is disabled on this instance. Set AUTH_ENABLED=true "
    "(and JWT_SECRET_KEY, at least 32 characters) and restart the API."
)

# Two or more candidate rows means there is no safe way to pick one. Say so and
# hand over the exact query needed to look at them, rather than guessing and
# silently attaching the new password to the wrong owner.
AMBIGUOUS_BOOTSTRAP_DETAIL = (
    "Found {count} users without an email or password, so there is no safe way to "
    "choose which one to adopt. Refusing to guess. Inspect them with: "
    'sqlite3 <database-file> "SELECT id, name, created_at FROM users '
    'WHERE hashed_password IS NULL;" '
    "then delete the rows you do not need (or give them an email and password "
    "yourself) and retry."
)


def require_auth_enabled() -> None:
    """503 on the token endpoints while authentication is switched off."""
    if not settings.auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_DISABLED_DETAIL,
        )


async def _count_users(db: AsyncSession, *conditions) -> int:
    stmt = select(func.count()).select_from(User)
    for condition in conditions:
        stmt = stmt.where(condition)
    return int((await db.execute(stmt)).scalar_one())


async def _has_accounts(db: AsyncSession) -> bool:
    """True once any non-guest user has a password."""
    return (
        await _count_users(
            db,
            User.hashed_password.isnot(None),
            func.lower(func.coalesce(User.email, "")) != GUEST_USER_EMAIL,
        )
        > 0
    )


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(db: AsyncSession = Depends(get_db)):
    """What the login page needs in order to pick a form. Never requires a token."""
    has_accounts = await _has_accounts(db)
    unclaimed = await _count_users(db, User.email.is_(None), User.hashed_password.is_(None))
    guest_enabled = has_accounts and await get_guest_access_enabled(db)
    reg_mode = await get_registration_mode(db)

    return AuthStatusResponse(
        auth_enabled=settings.auth_enabled,
        has_accounts=has_accounts,
        needs_bootstrap=(not has_accounts) and unclaimed > 0,
        guest_enabled=guest_enabled,
        registration_mode=reg_mode,
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=201,
    dependencies=[Depends(require_auth_enabled)],
)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """用户注册入口：首启自动创建/收养首位管理员；之后遵循三档注册模式（closed / invite_only / open）。"""
    if body.email == GUEST_USER_EMAIL:
        raise ValidationError("Reserved guest email cannot be registered.")

    has_accounts = await _has_accounts(db)

    # ── 常规多用户注册（已有管理员账号） ──
    if has_accounts:
        reg_mode = await get_registration_mode(db)
        if reg_mode == "closed":
            raise RegistrationClosedError()

        existing = (
            await db.execute(select(User.id).where(func.lower(User.email) == body.email))
        ).scalar_one_or_none()
        if existing is not None:
            raise ConflictError("Email already registered")

        if reg_mode == "invite_only":
            await consume_invite_code_or_raise(db, body.invite_code)

        hashed = hash_password(body.password)
        name = body.name.strip() or body.email.split("@", 1)[0] or "User"
        user = User(name=name, email=body.email, hashed_password=hashed, role="user", is_active=True)
        db.add(user)
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise ConflictError("Email already registered") from exc
        await db.refresh(user)
        return UserResponse(
            id=str(user.id),
            email=user.email,
            name=user.name,
            role=get_user_role(user),
            is_active=bool(user.is_active),
        )

    # ── 首启引导：无带密码账号，收养唯一本地无密码用户或新建首位 admin ──
    unclaimed = (
        await db.execute(
            select(User.id).where(User.email.is_(None), User.hashed_password.is_(None))
        )
    ).scalars().all()

    if len(unclaimed) > 1:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=AMBIGUOUS_BOOTSTRAP_DETAIL.format(count=len(unclaimed)),
        )

    adopt_id = unclaimed[0] if len(unclaimed) == 1 else None

    claimed = (
        await db.execute(select(User.id).where(func.lower(User.email) == body.email))
    ).scalars().all()
    if any(user_id != adopt_id for user_id in claimed):
        raise ConflictError("Email already registered")

    hashed = hash_password(body.password)
    name = body.name.strip() or "Owner"

    if adopt_id is not None:
        result = await db.execute(
            update(User)
            .where(
                User.id == adopt_id,
                User.email.is_(None),
                User.hashed_password.is_(None),
            )
            .values(
                email=body.email,
                hashed_password=hashed,
                name=name,
                role="admin",
                allow_shared_ai=True,
            )
        )
        if result.rowcount != 1:
            raise ConflictError("That account was just claimed; try signing in instead")
        await db.commit()
        adopted = (await db.execute(select(User).where(User.id == adopt_id))).scalar_one()
        return UserResponse(
            id=str(adopted.id),
            email=adopted.email,
            name=adopted.name,
            role=get_user_role(adopted),
            is_active=bool(adopted.is_active),
        )

    user = User(
        name=name,
        email=body.email,
        hashed_password=hashed,
        role="admin",
        allow_shared_ai=True,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return UserResponse(
        id=str(user.id),
        email=user.email,
        name=user.name,
        role=get_user_role(user),
        is_active=bool(user.is_active),
    )


@router.get("/me", response_model=UserResponse)
async def me(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Who the caller is (plus zero-network-I/O AI capability flags for UI gating)."""
    from services.llm.readiness import get_llm_runtime_status
    from services.llm.user_credentials import get_cached_user_ai_state, user_can_use_shared_ai

    role = get_user_role(user)
    if role == "guest":
        return UserResponse(
            id=str(user.id),
            email=user.email,
            name=user.name,
            role="guest",
            is_active=bool(user.is_active),
            allow_shared_ai=False,
            has_personal_llm=False,
            has_personal_mineru=False,
            ai_available=False,
        )

    snapshot, _ = await get_cached_user_ai_state(db, user.id)
    allow_shared = user_can_use_shared_ai(user)
    global_runtime = await get_llm_runtime_status(probe_if_needed=False, use_request_context=False)
    shared_ready = global_runtime["status"] not in {"mock_fallback", "configuration_required"}
    ai_available = bool(snapshot.has_personal_llm or (allow_shared and shared_ready))

    return UserResponse(
        id=str(user.id),
        email=user.email,
        name=user.name,
        role=role,
        is_active=bool(user.is_active),
        allow_shared_ai=allow_shared,
        has_personal_llm=snapshot.has_personal_llm,
        has_personal_mineru=snapshot.has_personal_mineru,
        ai_available=ai_available,
    )


@router.post(
    "/change-password",
    dependencies=[Depends(require_auth_enabled)],
)
async def change_password(
    body: ChangePasswordRequest,
    user: User = Depends(require_jwt_user),
    db: AsyncSession = Depends(get_db),
):
    """允许已登录正式用户通过原密码修改本人密码。"""
    if is_guest_user(user) or get_user_role(user) == "guest":
        raise PermissionDeniedError("Guest accounts cannot change password.")
    if not user.hashed_password or not verify_password(body.current_password, user.hashed_password):
        raise ValidationError("Current password is incorrect.")
    user.hashed_password = hash_password(body.new_password)
    await db.commit()
    return {"status": "ok"}


@router.post(
    "/guest",
    response_model=TokenResponse,
    dependencies=[Depends(require_auth_enabled)],
)
async def guest_login(db: AsyncSession = Depends(get_db)):
    """Passwordless login for read-only guest access to public courses and exam practice."""
    guest = await get_or_403_active_guest_user(db)
    return TokenResponse(
        access_token=create_access_token(str(guest.id), role="guest"),
        refresh_token=create_refresh_token(str(guest.id), role="guest"),
    )


@router.get("/guest-settings", response_model=GuestSettingsResponse)
async def read_guest_settings(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    return GuestSettingsResponse(enabled=await get_guest_access_enabled(db))


@router.put("/guest-settings", response_model=GuestSettingsResponse)
async def update_guest_settings(
    body: GuestSettingsUpdateRequest,
    _admin: User = Depends(require_jwt_admin),
    db: AsyncSession = Depends(get_db),
):
    enabled = await set_guest_access_enabled(db, body.enabled)
    await db.commit()
    return GuestSettingsResponse(enabled=enabled)


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(require_auth_enabled)],
)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)):
    """Login with email and password, returns JWT tokens."""
    result = await db.execute(select(User).where(func.lower(User.email) == body.email))
    user = result.scalar_one_or_none()

    if not user or not user.hashed_password:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not verify_password(body.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not user.is_active:
        raise PermissionDeniedError("Account disabled")

    role = get_user_role(user)
    return TokenResponse(
        access_token=create_access_token(str(user.id), role=role),
        refresh_token=create_refresh_token(str(user.id), role=role),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    dependencies=[Depends(require_auth_enabled)],
)
async def refresh(body: RefreshRequest, db: AsyncSession = Depends(get_db)):
    """Refresh access token using a valid refresh token."""
    try:
        payload = decode_token(body.refresh_token)
        if payload.get("type") != "refresh":
            raise HTTPException(status_code=401, detail="Invalid token type")
    except HTTPException:
        raise
    except (JWTError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token") from exc

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token: missing subject")
    try:
        user_uuid = uuid.UUID(str(user_id))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid token subject") from exc
    result = await db.execute(select(User).where(User.id == user_uuid))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found")

    role = get_user_role(user)
    return TokenResponse(
        access_token=create_access_token(str(user.id), role=role),
        refresh_token=create_refresh_token(str(user.id), role=role),
    )


def _iso_utc(dt: datetime | None) -> str | None:
    aware = as_aware_utc(dt)
    return aware.isoformat() if aware is not None else None


@router.post(
    "/device-pairing",
    response_model=DevicePairingCreateResponse,
    status_code=201,
    dependencies=[Depends(require_auth_enabled)],
)
async def create_device_pairing(
    user: User = Depends(require_jwt_user),
    db: AsyncSession = Depends(get_db),
):
    """生成 5 分钟有效的一次性设备配对码（仅允许交互式 JWT 会话调用）。"""
    display_code, record = await create_pairing_code(db, user_id=user.id)
    return DevicePairingCreateResponse(
        code=display_code,
        expires_at=_iso_utc(record.expires_at) or "",
        expires_in_seconds=PAIRING_CODE_TTL_SECONDS,
    )


@router.post(
    "/device-pairing/exchange",
    response_model=DevicePairingExchangeResponse,
    status_code=201,
    dependencies=[Depends(require_auth_enabled)],
)
async def exchange_device_pairing(
    body: DevicePairingExchangeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """客户端凭一次性配对码换取长期设备令牌（明文令牌仅返回这一次）。"""
    from middleware.security import _extract_client_ip

    client_ip = _extract_client_ip(request)
    if is_exchange_rate_limited(client_ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed pairing attempts. Please try again later.",
        )

    exchanged = await exchange_pairing_code(
        db,
        raw_code=body.code,
        device_name=body.device_name,
    )
    if exchanged is None:
        record_exchange_failure(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired pairing code",
        )

    raw_token, token_row = exchanged
    return DevicePairingExchangeResponse(
        token=raw_token,
        token_id=str(token_row.id),
        name=token_row.name,
        token_prefix=token_row.token_prefix,
        created_at=_iso_utc(token_row.created_at) or "",
    )


@router.get(
    "/device-tokens",
    response_model=list[DeviceTokenItem],
    dependencies=[Depends(require_auth_enabled)],
)
async def list_device_tokens(
    user: User = Depends(require_jwt_user),
    db: AsyncSession = Depends(get_db),
):
    """列出当前用户已签发的所有设备令牌（不含明文与哈希）。"""
    rows = (
        await db.execute(
            select(DeviceToken)
            .where(DeviceToken.user_id == user.id)
            .order_by(DeviceToken.created_at.desc())
        )
    ).scalars().all()
    return [
        DeviceTokenItem(
            id=str(row.id),
            name=row.name,
            token_prefix=row.token_prefix,
            created_at=_iso_utc(row.created_at) or "",
            last_used_at=_iso_utc(row.last_used_at),
            revoked_at=_iso_utc(row.revoked_at),
        )
        for row in rows
    ]


@router.delete(
    "/device-tokens/{token_id}",
    status_code=204,
    dependencies=[Depends(require_auth_enabled)],
)
async def revoke_device_token(
    token_id: uuid.UUID,
    user: User = Depends(require_jwt_user),
    db: AsyncSession = Depends(get_db),
):
    """立即吊销指定设备令牌（幂等，不影响其他令牌）。"""
    row = (
        await db.execute(
            select(DeviceToken).where(
                DeviceToken.id == token_id,
                DeviceToken.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Device token")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        await db.commit()
    return None
