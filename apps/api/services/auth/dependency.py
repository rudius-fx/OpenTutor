"""FastAPI dependency for user authentication.

When AUTH_ENABLED=false (default), falls back to single-user local mode.
When AUTH_ENABLED=true, requires a valid JWT bearer token.
"""

import logging
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import or_, select, update
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from database import get_db
from models.device_token import DeviceToken
from models.user import User
from services.auth.guest import GUEST_USER_EMAIL, enforce_guest_route_policy, is_guest_user

logger = logging.getLogger(__name__)

security = HTTPBearer(auto_error=False)
SCHEMA_INIT_DETAIL = "Database schema is not initialized. Run 'alembic upgrade head' before starting the API."


def _is_missing_user_table(exc: ProgrammingError) -> bool:
    message = str(exc).lower()
    return 'relation "users" does not exist' in message or "no such table: users" in message


async def _execute_user_query(db: AsyncSession, query):
    try:
        return await db.execute(query)
    except ProgrammingError as exc:
        if _is_missing_user_table(exc):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=SCHEMA_INIT_DETAIL,
            ) from exc
        raise


async def get_current_user(
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> User:
    """Resolve the current user from JWT or fall back to local user."""
    if settings.deployment_mode == "single_user" and not settings.auth_enabled:
        # Explicit single-user deployment mode (never mistake guest account for local owner).
        result = await _execute_user_query(
            db,
            select(User)
            .where(or_(User.email.is_(None), User.email != GUEST_USER_EMAIL))
            .limit(1),
        )
        user = result.scalar_one_or_none()
        if not user:
            user = User(name="Owner", role="admin", allow_shared_ai=True)
            db.add(user)
            await db.commit()
            await db.refresh(user)
        if request is not None:
            request.state.user_id = str(user.id)
            request.state.deployment_mode = settings.deployment_mode
        from services.llm.context import bind_request_llm_context

        await bind_request_llm_context(db, user, request=request)
        return user

    if not settings.auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AUTH_ENABLED must be true when DEPLOYMENT_MODE is multi_user",
        )

    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raw_token = credentials.credentials
    from services.auth.device_tokens import (
        DEVICE_TOKEN_PREFIX,
        LAST_USED_THROTTLE_SECONDS,
        as_aware_utc,
        hash_secret,
    )

    if raw_token.startswith(DEVICE_TOKEN_PREFIX):
        token_hash = hash_secret(raw_token)
        token_result = await _execute_user_query(
            db,
            select(DeviceToken).where(
                DeviceToken.token_hash == token_hash,
                DeviceToken.revoked_at.is_(None),
            ),
        )
        device_token = token_result.scalar_one_or_none()
        if device_token is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked device token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        user_result = await _execute_user_query(
            db, select(User).where(User.id == device_token.user_id)
        )
        user = user_result.scalar_one_or_none()
        if not user or not user.is_active:
            raise HTTPException(status_code=401, detail="User not found or inactive")

        token_id = device_token.id
        now = datetime.now(timezone.utc)
        last_used = as_aware_utc(device_token.last_used_at)
        if last_used is None or (now - last_used).total_seconds() > LAST_USED_THROTTLE_SECONDS:
            try:
                await db.execute(
                    update(DeviceToken)
                    .where(DeviceToken.id == token_id)
                    .values(last_used_at=now)
                )
                await db.commit()
                await db.refresh(user)
            except SQLAlchemyError:
                await db.rollback()
                logger.warning("Failed to update device token last_used_at (token_id=%s)", token_id)

        if request is not None:
            request.state.user_id = str(user.id)
            request.state.deployment_mode = settings.deployment_mode
            request.state.auth_method = "device_token"
            request.state.device_token_id = str(token_id)
        from services.llm.context import bind_request_llm_context

        await bind_request_llm_context(db, user, request=request)
        return user

    from services.auth.jwt import JWTError, decode_token
    try:
        payload = decode_token(raw_token)
        if payload.get("type") != "access":
            raise HTTPException(status_code=401, detail="Invalid token type")
        user_id = uuid.UUID(payload["sub"])
    except HTTPException:
        raise  # Re-raise specific HTTP errors (e.g. "Invalid token type") as-is
    except (JWTError, ValueError, KeyError) as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from e

    result = await _execute_user_query(db, select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    if request is not None:
        request.state.user_id = str(user.id)
        request.state.deployment_mode = settings.deployment_mode
        request.state.auth_method = "jwt"
        if is_guest_user(user):
            enforce_guest_route_policy(request, user)
    from services.llm.context import bind_request_llm_context

    await bind_request_llm_context(db, user, request=request)
    return user


async def require_jwt_user(
    request: Request,
    user: User = Depends(get_current_user),
) -> User:
    """限制设备管理等高敏操作必须由 JWT 会话发起，禁止设备令牌自我增殖或互相吊销。"""
    if getattr(request.state, "auth_method", None) != "jwt":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires an interactive JWT session",
        )
    return user
