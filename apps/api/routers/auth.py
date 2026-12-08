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

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.exceptions import ConflictError, PermissionDeniedError, RegistrationClosedError

from database import get_db
from models.user import User
from schemas.auth import (
    AuthStatusResponse,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from services.auth.dependency import get_current_user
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
    """True once any user has a password — that is the moment registration closes."""
    return await _count_users(db, User.hashed_password.isnot(None)) > 0


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(db: AsyncSession = Depends(get_db)):
    """What the login page needs in order to pick a form. Never requires a token."""
    has_accounts = await _has_accounts(db)
    unclaimed = await _count_users(db, User.email.is_(None), User.hashed_password.is_(None))

    return AuthStatusResponse(
        auth_enabled=settings.auth_enabled,
        has_accounts=has_accounts,
        # A passwordless user is only worth advertising while nobody owns the
        # instance: once an owner exists we send them to the login form instead
        # of handing out a second set of credentials.
        needs_bootstrap=(not has_accounts) and unclaimed > 0,
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=201,
    dependencies=[Depends(require_auth_enabled)],
)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """Create the owner account. Three landing spots, in this order.

    1. an account with a password already exists -> 403 ``registration_closed``
    2. exactly one passwordless user exists      -> adopt that row
    3. no user at all                            -> insert a new one

    Adoption is a conditional ``UPDATE`` guarded by ``rowcount``, not a
    read-then-write: two concurrent registrations can both see the candidate,
    but only one can satisfy ``WHERE email IS NULL AND hashed_password IS NULL``.
    """
    if await _has_accounts(db):
        raise RegistrationClosedError()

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

    # Case-insensitive because rows written before normalisation existed may
    # still carry the address in whatever case it was typed.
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
            .values(email=body.email, hashed_password=hashed, name=name)
        )
        if result.rowcount != 1:
            # Another request claimed it between the SELECT and this UPDATE.
            raise ConflictError("That account was just claimed; try signing in instead")
        await db.commit()
        adopted = (await db.execute(select(User).where(User.id == adopt_id))).scalar_one()
        return UserResponse(id=str(adopted.id), email=adopted.email, name=adopted.name)

    user = User(name=name, email=body.email, hashed_password=hashed)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return UserResponse(id=str(user.id), email=user.email, name=user.name)


@router.get("/me", response_model=UserResponse)
async def me(user: User = Depends(get_current_user)):
    """Who the caller is. The settings page shows the account from here.

    Resolved through the same dependency as every other endpoint, so it answers
    correctly with authentication on (from the bearer token) and with it off
    (the single local user).
    """
    return UserResponse(id=str(user.id), email=user.email, name=user.name)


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

    return TokenResponse(
        access_token=create_access_token(str(user.id)),
        refresh_token=create_refresh_token(str(user.id)),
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
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found")

    return TokenResponse(
        access_token=create_access_token(str(user.id)),
        refresh_token=create_refresh_token(str(user.id)),
    )
