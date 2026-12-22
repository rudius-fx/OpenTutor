"""基于 contextvars 的请求/后台任务级 LLM 与 MinerU 凭据上下文管理。"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from typing import Any, Iterator, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from models.user import User
from services.auth.roles import get_user_role
from services.llm.user_credentials import (
    get_cached_user_ai_state,
    resolve_effective_sources,
    user_can_use_shared_ai,
)
from services.task_center import resolve_task_session_factory

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LLMRequestContext:
    """当前协程生效的 AI 凭据与计量归属上下文。"""

    user_id: uuid.UUID | None
    user_role: str = "user"
    allow_shared_ai: bool = False
    course_id: uuid.UUID | None = None
    call_source: str = "api"
    credential_source: Literal["personal", "shared", "none"] = "shared"
    personal_registry: Any | None = None
    mineru_token: str | None = None
    mineru_model_version: str = "vlm"
    mineru_source: Literal["personal", "shared", "none"] = "none"
    db_factory: Any = None


_llm_ctx: ContextVar[LLMRequestContext | None] = ContextVar(
    "opentutor_llm_request_ctx",
    default=None,
)


def get_llm_context() -> LLMRequestContext | None:
    """获取当前协程绑定的 LLMRequestContext（未绑定返回 None）。"""
    return _llm_ctx.get()


def set_llm_context(ctx: LLMRequestContext | None) -> Token[LLMRequestContext | None]:
    return _llm_ctx.set(ctx)


def reset_llm_context(token: Token[LLMRequestContext | None]) -> None:
    _llm_ctx.reset(token)


@contextmanager
def bind_llm_context(ctx: LLMRequestContext | None) -> Iterator[LLMRequestContext | None]:
    """同步上下文管理器：绑定指定的 LLMRequestContext 并在退出时恢复。"""
    token = _llm_ctx.set(ctx)
    try:
        yield ctx
    finally:
        _llm_ctx.reset(token)


def with_context_overrides(
    ctx: LLMRequestContext | None,
    *,
    course_id: uuid.UUID | None = None,
    call_source: str | None = None,
) -> LLMRequestContext | None:
    """基于现有上下文派生副本并补充 course_id / call_source。"""
    if ctx is None:
        return None
    updates: dict[str, Any] = {}
    if course_id is not None:
        updates["course_id"] = course_id
    if call_source is not None:
        updates["call_source"] = call_source
    return replace(ctx, **updates) if updates else ctx


def _resolve_db_factory(db: AsyncSession | None, request: Any = None, explicit: Any = None) -> Any:
    if explicit is not None:
        return explicit
    if request is not None:
        app = getattr(request, "app", None)
        state = getattr(app, "state", None)
        test_factory = getattr(state, "test_session_factory", None) if state is not None else None
        if test_factory is not None:
            return test_factory
    if db is not None and hasattr(db, "bind"):
        return resolve_task_session_factory(db)
    import database as database_module

    return database_module.async_session


def _normalize_global_mineru_version() -> str:
    ver = str(getattr(settings, "mineru_model_version", "vlm") or "vlm").strip().lower()
    return ver if ver in {"vlm", "pipeline"} else "vlm"


async def resolve_user_llm_context(
    db: AsyncSession | None,
    user: User,
    *,
    request: Any = None,
    course_id: uuid.UUID | None = None,
    call_source: str = "api",
    db_factory: Any = None,
) -> LLMRequestContext:
    """结合 User 权限与加密个人 BYOK 快照解析最终 LLMRequestContext。"""
    role = get_user_role(user)
    shared_allowed = user_can_use_shared_ai(user)
    effective_factory = _resolve_db_factory(db, request=request, explicit=db_factory)

    raw_uid = getattr(user, "id", None)
    user_uuid: uuid.UUID | None = None
    if isinstance(raw_uid, uuid.UUID):
        user_uuid = raw_uid
    elif raw_uid is not None:
        try:
            user_uuid = uuid.UUID(str(raw_uid))
        except (ValueError, TypeError):
            user_uuid = None

    if role == "guest":
        return LLMRequestContext(
            user_id=user_uuid,
            user_role="guest",
            allow_shared_ai=False,
            course_id=course_id,
            call_source=call_source,
            credential_source="none",
            personal_registry=None,
            mineru_token=None,
            mineru_model_version="vlm",
            mineru_source="none",
            db_factory=effective_factory,
        )

    personal_registry = None
    mineru_token: str | None = None
    mineru_version = _normalize_global_mineru_version()

    if db is not None and hasattr(db, "execute") and user_uuid is not None:
        snapshot, personal_registry = await get_cached_user_ai_state(db, user_uuid)
        llm_source, mineru_source = resolve_effective_sources(user, snapshot)
        if mineru_source == "personal":
            mineru_token = snapshot.mineru_token
            mineru_version = snapshot.mineru_model_version
        elif mineru_source == "shared":
            mineru_token = str(getattr(settings, "mineru_api_token", "") or "").strip() or None
            mineru_version = _normalize_global_mineru_version()
    else:
        llm_source = "shared" if shared_allowed else "none"
        global_mineru = str(getattr(settings, "mineru_api_token", "") or "").strip() or None
        mineru_source = "shared" if (shared_allowed and global_mineru) else "none"
        mineru_token = global_mineru if mineru_source == "shared" else None

    return LLMRequestContext(
        user_id=user_uuid,
        user_role=role,
        allow_shared_ai=shared_allowed,
        course_id=course_id,
        call_source=call_source,
        credential_source=llm_source,
        personal_registry=personal_registry if llm_source == "personal" else None,
        mineru_token=mineru_token,
        mineru_model_version=mineru_version,
        mineru_source=mineru_source,
        db_factory=effective_factory,
    )


async def bind_request_llm_context(
    db: AsyncSession | None,
    user: User,
    *,
    request: Any = None,
    course_id: uuid.UUID | None = None,
    call_source: str = "api",
) -> LLMRequestContext:
    """在当前 HTTP 请求协程内解析并绑定 LLMRequestContext。"""
    ctx = await resolve_user_llm_context(
        db,
        user,
        request=request,
        course_id=course_id,
        call_source=call_source,
    )
    _llm_ctx.set(ctx)
    return ctx


@asynccontextmanager
async def bind_user_llm_context_by_id(
    db_factory: Any,
    user_id: uuid.UUID | str | None,
    *,
    course_id: uuid.UUID | str | None = None,
    call_source: str = "background",
):
    """供后台任务、Durable Engine、定时任务按 user_id 安全绑定并退出自动清理上下文。"""
    uid: uuid.UUID | None = None
    if isinstance(user_id, uuid.UUID):
        uid = user_id
    elif user_id is not None:
        try:
            uid = uuid.UUID(str(user_id))
        except (ValueError, TypeError):
            uid = None

    cid: uuid.UUID | None = None
    if isinstance(course_id, uuid.UUID):
        cid = course_id
    elif course_id is not None:
        try:
            cid = uuid.UUID(str(course_id))
        except (ValueError, TypeError):
            cid = None

    if uid is None:
        restricted = LLMRequestContext(
            user_id=None,
            user_role="user",
            allow_shared_ai=False,
            course_id=cid,
            call_source=call_source,
            credential_source="none",
            mineru_source="none",
            db_factory=db_factory,
        )
        token = _llm_ctx.set(restricted)
        try:
            yield restricted
        finally:
            _llm_ctx.reset(token)
        return

    async with db_factory() as db:
        user = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if user is None or not getattr(user, "is_active", True):
            ctx = LLMRequestContext(
                user_id=uid,
                user_role="user",
                allow_shared_ai=False,
                course_id=cid,
                call_source=call_source,
                credential_source="none",
                mineru_source="none",
                db_factory=db_factory,
            )
        else:
            ctx = await resolve_user_llm_context(
                db,
                user,
                course_id=cid,
                call_source=call_source,
                db_factory=db_factory,
            )

    token = _llm_ctx.set(ctx)
    try:
        yield ctx
    finally:
        _llm_ctx.reset(token)


class LLMContextResetMiddleware:
    """纯 ASGI 中间件（不继承 BaseHTTPMiddleware），在最内层确保每请求隔离并复位 LLM 上下文。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        token = _llm_ctx.set(None)
        try:
            await self.app(scope, receive, send)
        finally:
            _llm_ctx.reset(token)
