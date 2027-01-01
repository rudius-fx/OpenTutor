"""个人加密 BYOK（LLM 与 MinerU）凭据管理、有界 LRU 缓存与连通性测试服务。"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from libs.exceptions import ValidationError
from models.user import User
from models.user_ai_credential import UserAICredential
from services.auth.roles import get_user_role, is_single_user_no_auth_mode
from services.browser.public_http import PublicHTTPTransport
from services.llm.providers.anthropic_client import AnthropicClient
from services.llm.providers.openai_client import OpenAIClient
from services.security.crypto import (
    CONFIGURED_KEY_MASK,
    decrypt_secret,
    encrypt_secret,
    is_encryption_configured,
    mask_secret,
)

logger = logging.getLogger(__name__)

# 个人 BYOK 仅允许云端或公网 HTTPS 自定义端点，严禁宿主机本地推理服务
PERSONAL_CLOUD_PROVIDERS: tuple[str, ...] = (
    "deepseek",
    "openai",
    "anthropic",
    "openrouter",
    "gemini",
    "groq",
    "custom",
)
PERSONAL_CLOUD_PROVIDER_SET = frozenset(PERSONAL_CLOUD_PROVIDERS)
DISALLOWED_PERSONAL_PROVIDERS = frozenset({"ollama", "vllm", "lmstudio", "textgenwebui", "litellm", "mock"})

PERSONAL_PROVIDER_BASE_URLS: dict[str, str] = {
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "groq": "https://api.groq.com/openai/v1",
}

PERSONAL_PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "deepseek": "deepseek-chat",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
    "openrouter": "openai/gpt-4o-mini",
    "gemini": "gemini-2.0-flash",
    "groq": "llama-3.3-70b-versatile",
    "custom": "gpt-4o-mini",
}

MINERU_VALID_MODELS = frozenset({"vlm", "pipeline"})
_LOCAL_FORBIDDEN_HOSTS = frozenset({"localhost", "host.docker.internal", "ip6-localhost", "ip6-loopback"})
_MAX_CACHE_ENTRIES = 256


@dataclass(frozen=True)
class UserAICredentialSnapshot:
    """单用户个人 AI 凭据内存快照（仅内存使用，禁止原样序列化返回前端）。"""

    user_id: uuid.UUID
    llm_provider: str | None
    llm_model: str | None
    llm_base_url: str | None
    configured_providers: tuple[str, ...]
    has_personal_llm: bool
    has_personal_mineru: bool
    mineru_token: str | None
    mineru_model_version: str
    updated_at_key: str


@dataclass
class _UserAICacheEntry:
    updated_at_key: str
    snapshot: UserAICredentialSnapshot
    personal_registry: Any | None


_USER_AI_CACHE: OrderedDict[uuid.UUID, _UserAICacheEntry] = OrderedDict()


def _reject_single_line(value: str, field: str) -> str:
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise ValidationError(f"{field} must be a single line.")
    return value


def validate_personal_custom_base_url(url: str) -> str:
    """静态预检个人 custom 端点：强制公网 https://，拒绝内嵌账密、本地域名与非公网 IP。"""
    cleaned = _reject_single_line(str(url or "").strip(), "base_url").rstrip("/")
    if not cleaned:
        raise ValidationError("Custom provider requires an HTTPS base_url.")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise ValidationError("Personal custom base_url must use https://.")
    if parsed.username or parsed.password:
        raise ValidationError("Personal custom base_url must not contain embedded credentials.")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValidationError("Personal custom base_url must include a valid public hostname.")
    if (
        hostname in _LOCAL_FORBIDDEN_HOSTS
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise ValidationError("Local or private hostnames are not allowed for personal custom endpoints.")
    try:
        addr = ipaddress.ip_address(hostname)
    except ValueError:
        if "." not in hostname:
            raise ValidationError("Personal custom base_url must use a public domain name.")
        return cleaned
    if (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        raise ValidationError("Private, loopback, or reserved IP addresses are not allowed.")
    return cleaned


def _create_personal_custom_http_client() -> httpx.AsyncClient:
    """为个人 custom 端点创建强制公网 HTTPS、禁重定向、禁代理的受限 httpx 客户端。"""
    transport = PublicHTTPTransport(allow_private=False, require_https=True)
    return httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(connect=10, read=120, write=30, pool=60),
    )


def _create_personal_llm_client(
    provider: str,
    api_key: str,
    model: str | None = None,
    base_url: str | None = None,
):
    selected_model = (model or "").strip() or PERSONAL_PROVIDER_DEFAULT_MODELS.get(provider, "gpt-4o-mini")
    if provider == "anthropic":
        return AnthropicClient(api_key, selected_model), selected_model
    if provider == "custom":
        safe_url = validate_personal_custom_base_url(base_url or "")
        http_client = _create_personal_custom_http_client()
        client = OpenAIClient(
            api_key,
            selected_model,
            base_url=safe_url,
            name="custom",
            http_client=http_client,
            skip_ping=True,
        )
        return client, selected_model
    client = OpenAIClient(
        api_key,
        selected_model,
        base_url=PERSONAL_PROVIDER_BASE_URLS.get(provider),
        name=provider,
    )
    return client, selected_model


def _build_personal_registry(
    provider: str,
    api_key: str,
    model: str | None = None,
    base_url: str | None = None,
):
    from services.llm.router import ProviderRegistry

    registry = ProviderRegistry()
    client, _ = _create_personal_llm_client(provider, api_key, model=model, base_url=base_url)
    registry.register(provider, client, primary=True)
    return registry


def _schedule_registry_close(registry: Any | None, *, delay_seconds: float = 30.0) -> None:
    """延迟关闭被淘汰/失效的个人 ProviderRegistry，避免提前切断在途 SSE 流或后台导入请求。"""
    if registry is None or not hasattr(registry, "aclose"):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if loop.is_closed():
        return

    async def _delayed_close() -> None:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        await registry.aclose()

    try:
        task = loop.create_task(_delayed_close())
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
    except RuntimeError:
        pass


def invalidate_user_ai_cache(user_id: uuid.UUID) -> None:
    """立即失效指定用户的个人凭据缓存并异步释放底层连接池。"""
    entry = _USER_AI_CACHE.pop(user_id, None)
    if entry is not None:
        _schedule_registry_close(entry.personal_registry)


async def close_all_user_ai_caches() -> None:
    """应用停机或测试清理时关闭所有已缓存的个人 ProviderRegistry 连接池。"""
    entries = list(_USER_AI_CACHE.values())
    _USER_AI_CACHE.clear()
    for entry in entries:
        reg = entry.personal_registry
        if reg is not None and hasattr(reg, "aclose"):
            try:
                await reg.aclose()
            except Exception:
                logger.debug("Ignoring personal registry aclose error during shutdown")


def _compute_row_cache_key(row: UserAICredential | None) -> str:
    if row is None:
        return "none"
    keys_dict = row.encrypted_provider_keys if isinstance(row.encrypted_provider_keys, dict) else {}
    digest_payload = json.dumps(
        {
            "updated_at": row.updated_at.isoformat() if row.updated_at else "",
            "provider": row.llm_provider or "",
            "model": row.llm_model or "",
            "base_url": row.llm_base_url or "",
            "keys": sorted((str(k), str(v)) for k, v in keys_dict.items()),
            "mineru_token": row.encrypted_mineru_token or "",
            "mineru_ver": row.mineru_model_version or "",
        },
        sort_keys=True,
    )
    return hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()


def _normalize_mineru_version(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    return val if val in MINERU_VALID_MODELS else "vlm"


def user_can_use_shared_ai(user: User) -> bool:
    """判断用户是否获准使用站点全局共享 AI（admin / allow_shared_ai=True / 单机无鉴权模式）。"""
    role = get_user_role(user)
    if role == "guest":
        return False
    if is_single_user_no_auth_mode():
        return True
    if role == "admin":
        return True
    return bool(getattr(user, "allow_shared_ai", False))


def resolve_effective_sources(
    user: User,
    snapshot: UserAICredentialSnapshot,
) -> tuple[Literal["personal", "shared", "none"], Literal["personal", "shared", "none"]]:
    """按锁定优先级计算用户的 LLM 与 MinerU 凭据来源：personal > shared > none。"""
    role = get_user_role(user)
    if role == "guest":
        return "none", "none"
    shared_allowed = user_can_use_shared_ai(user)
    llm_source: Literal["personal", "shared", "none"] = (
        "personal" if snapshot.has_personal_llm else ("shared" if shared_allowed else "none")
    )
    mineru_source: Literal["personal", "shared", "none"] = (
        "personal"
        if snapshot.has_personal_mineru
        else ("shared" if (shared_allowed and bool(str(settings.mineru_api_token or "").strip())) else "none")
    )
    return llm_source, mineru_source


async def get_cached_user_ai_state(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> tuple[UserAICredentialSnapshot, Any | None]:
    """读取并缓存指定用户的个人 AI 快照与独立 ProviderRegistry（有界 LRU=256）。"""
    row = (
        await db.execute(select(UserAICredential).where(UserAICredential.user_id == user_id))
    ).scalar_one_or_none()
    cache_key = _compute_row_cache_key(row)

    cached = _USER_AI_CACHE.get(user_id)
    if cached is not None and cached.updated_at_key == cache_key:
        _USER_AI_CACHE.move_to_end(user_id)
        return cached.snapshot, cached.personal_registry

    if row is None:
        snapshot = UserAICredentialSnapshot(
            user_id=user_id,
            llm_provider=None,
            llm_model=None,
            llm_base_url=None,
            configured_providers=(),
            has_personal_llm=False,
            has_personal_mineru=False,
            mineru_token=None,
            mineru_model_version="vlm",
            updated_at_key=cache_key,
        )
        registry = None
    else:
        raw_keys = row.encrypted_provider_keys if isinstance(row.encrypted_provider_keys, dict) else {}
        configured_providers = tuple(
            p for p in PERSONAL_CLOUD_PROVIDERS if isinstance(raw_keys.get(p), str) and raw_keys.get(p)
        )
        active_provider = (row.llm_provider or "").strip().lower() or None
        if active_provider not in PERSONAL_CLOUD_PROVIDER_SET:
            active_provider = None

        registry = None
        has_personal_llm = False
        if active_provider and active_provider in configured_providers:
            cipher = raw_keys[active_provider]
            try:
                api_key = decrypt_secret(cipher)
                if active_provider == "custom":
                    if row.llm_base_url:
                        registry = _build_personal_registry(
                            active_provider,
                            api_key,
                            model=row.llm_model,
                            base_url=row.llm_base_url,
                        )
                        has_personal_llm = True
                else:
                    registry = _build_personal_registry(
                        active_provider,
                        api_key,
                        model=row.llm_model,
                    )
                    has_personal_llm = True
            except ValidationError:
                logger.warning(
                    "Failed to activate personal LLM credential for user_id=%s provider=%s",
                    user_id,
                    active_provider,
                )

        mineru_token: str | None = None
        if row.encrypted_mineru_token:
            try:
                mineru_token = decrypt_secret(row.encrypted_mineru_token)
            except ValidationError:
                logger.warning("Failed to decrypt personal MinerU token for user_id=%s", user_id)

        snapshot = UserAICredentialSnapshot(
            user_id=user_id,
            llm_provider=active_provider,
            llm_model=(row.llm_model or "").strip() or None,
            llm_base_url=(row.llm_base_url or "").strip() or None,
            configured_providers=configured_providers,
            has_personal_llm=has_personal_llm,
            has_personal_mineru=bool(mineru_token),
            mineru_token=mineru_token,
            mineru_model_version=_normalize_mineru_version(row.mineru_model_version),
            updated_at_key=cache_key,
        )

    old_entry = _USER_AI_CACHE.pop(user_id, None)
    if old_entry is not None:
        _schedule_registry_close(old_entry.personal_registry)

    while len(_USER_AI_CACHE) >= _MAX_CACHE_ENTRIES:
        _, evicted = _USER_AI_CACHE.popitem(last=False)
        _schedule_registry_close(evicted.personal_registry)

    _USER_AI_CACHE[user_id] = _UserAICacheEntry(
        updated_at_key=cache_key,
        snapshot=snapshot,
        personal_registry=registry,
    )
    return snapshot, registry


async def get_personal_ai_config_payload(db: AsyncSession, user: User) -> dict[str, Any]:
    """返回脱敏后的个人 AI/MinerU 配置响应体（绝不返回明文密钥）。"""
    snapshot, _ = await get_cached_user_ai_state(db, user.id)
    llm_source, mineru_source = resolve_effective_sources(user, snapshot)
    configured_set = set(snapshot.configured_providers)
    providers = [
        {
            "provider": provider,
            "has_key": provider in configured_set,
            "masked_key": mask_secret(provider in configured_set),
            "default_model": PERSONAL_PROVIDER_DEFAULT_MODELS.get(provider, "gpt-4o-mini"),
        }
        for provider in PERSONAL_CLOUD_PROVIDERS
    ]
    return {
        "encryption_configured": is_encryption_configured(),
        "allow_shared_ai": user_can_use_shared_ai(user),
        "effective_source": llm_source,
        "effective_mineru_source": mineru_source,
        "provider": snapshot.llm_provider,
        "model": snapshot.llm_model,
        "base_url": snapshot.llm_base_url,
        "providers": providers,
        "has_personal_llm": snapshot.has_personal_llm,
        "mineru_configured": snapshot.has_personal_mineru,
        "mineru_masked_token": mask_secret(snapshot.has_personal_mineru),
        "mineru_model_version": snapshot.mineru_model_version,
        "has_personal_mineru": snapshot.has_personal_mineru,
    }


async def update_personal_ai_config(
    db: AsyncSession,
    user: User,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """加密保存或清空当前用户的个人 LLM / MinerU 配置，并即时失效缓存。"""
    row = (
        await db.execute(select(UserAICredential).where(UserAICredential.user_id == user.id))
    ).scalar_one_or_none()
    if row is None:
        row = UserAICredential(user_id=user.id, encrypted_provider_keys={})
        db.add(row)

    existing_keys: dict[str, str] = (
        dict(row.encrypted_provider_keys)
        if isinstance(row.encrypted_provider_keys, dict)
        else {}
    )

    provider_explicitly_set = "provider" in payload
    next_provider: str | None = row.llm_provider
    if provider_explicitly_set:
        raw_provider = payload.get("provider")
        cleaned_provider = _reject_single_line(str(raw_provider or "").strip().lower(), "provider")
        if not cleaned_provider:
            next_provider = None
        else:
            if cleaned_provider in DISALLOWED_PERSONAL_PROVIDERS or cleaned_provider not in PERSONAL_CLOUD_PROVIDER_SET:
                raise ValidationError(
                    f"Unsupported personal LLM provider '{cleaned_provider}'. "
                    f"Allowed cloud providers: {', '.join(PERSONAL_CLOUD_PROVIDERS)}."
                )
            next_provider = cleaned_provider

    next_model = row.llm_model
    if "model" in payload:
        raw_model = payload.get("model")
        cleaned_model = _reject_single_line(str(raw_model or "").strip(), "model")
        next_model = cleaned_model or None

    next_base_url = row.llm_base_url
    if "base_url" in payload:
        raw_url = payload.get("base_url")
        cleaned_url = str(raw_url or "").strip()
        next_base_url = validate_personal_custom_base_url(cleaned_url) if cleaned_url else None

    provider_keys_payload = payload.get("provider_keys")
    if provider_keys_payload is not None:
        if not isinstance(provider_keys_payload, dict):
            raise ValidationError("provider_keys must be an object mapping provider to API key.")
        for raw_prov, raw_secret in provider_keys_payload.items():
            prov = _reject_single_line(str(raw_prov or "").strip().lower(), "provider")
            if prov in DISALLOWED_PERSONAL_PROVIDERS or prov not in PERSONAL_CLOUD_PROVIDER_SET:
                raise ValidationError(f"Unsupported personal LLM provider '{prov}'.")
            if raw_secret is None:
                continue
            cleaned_secret = _reject_single_line(str(raw_secret).strip(), f"provider_keys.{prov}")
            if cleaned_secret == CONFIGURED_KEY_MASK:
                # 掩码保护：保留既有密文，绝不将 "********" 加密覆写
                continue
            if cleaned_secret == "":
                existing_keys.pop(prov, None)
            else:
                existing_keys[prov] = encrypt_secret(cleaned_secret, field=f"{prov}_api_key")

    # 校验当前选中的 llm_provider 与密钥/端点一致性
    if next_provider is not None:
        if next_provider not in existing_keys:
            if provider_explicitly_set and next_provider != row.llm_provider:
                raise ValidationError(f"Please configure an API key for '{next_provider}' before selecting it.")
            # 若用户清空了当前激活供应商的密钥且未切换到其他供应商，自动清空 llm_provider 避免意外漂移
            next_provider = None
        elif next_provider == "custom":
            if not next_base_url:
                raise ValidationError("Custom provider requires an HTTPS base_url.")
            next_base_url = validate_personal_custom_base_url(next_base_url)

    if "mineru_api_token" in payload and payload["mineru_api_token"] is not None:
        cleaned_token = _reject_single_line(str(payload["mineru_api_token"]).strip(), "mineru_api_token")
        if cleaned_token == CONFIGURED_KEY_MASK:
            pass  # 保留既有密文
        elif cleaned_token == "":
            row.encrypted_mineru_token = None
        else:
            row.encrypted_mineru_token = encrypt_secret(cleaned_token, field="mineru_api_token")

    if "mineru_model_version" in payload and payload["mineru_model_version"] is not None:
        ver = _reject_single_line(str(payload["mineru_model_version"]).strip().lower(), "mineru_model_version")
        if ver not in MINERU_VALID_MODELS:
            raise ValidationError("mineru_model_version must be 'vlm' or 'pipeline'.")
        row.mineru_model_version = ver

    row.llm_provider = next_provider
    row.llm_model = next_model
    row.llm_base_url = next_base_url
    row.encrypted_provider_keys = dict(existing_keys)
    row.updated_at = datetime.now(timezone.utc)

    await db.commit()
    invalidate_user_ai_cache(user.id)
    return await get_personal_ai_config_payload(db, user)


async def test_personal_llm_connection(
    db: AsyncSession,
    user: User,
    *,
    provider: str,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """测试个人 BYOK LLM 连通性（严格仅使用入参或本人已存密文，绝不回退站长全局 Key）。"""
    clean_provider = _reject_single_line(str(provider or "").strip().lower(), "provider")
    if clean_provider in DISALLOWED_PERSONAL_PROVIDERS or clean_provider not in PERSONAL_CLOUD_PROVIDER_SET:
        raise ValidationError(
            f"Unsupported personal LLM provider '{clean_provider}'. "
            f"Allowed cloud providers: {', '.join(PERSONAL_CLOUD_PROVIDERS)}."
        )

    row = (
        await db.execute(select(UserAICredential).where(UserAICredential.user_id == user.id))
    ).scalar_one_or_none()

    resolved_key = ""
    if api_key is not None:
        cleaned_input = _reject_single_line(str(api_key).strip(), "api_key")
        if cleaned_input and cleaned_input != CONFIGURED_KEY_MASK:
            resolved_key = cleaned_input

    if not resolved_key:
        stored_keys = row.encrypted_provider_keys if (row and isinstance(row.encrypted_provider_keys, dict)) else {}
        cipher = stored_keys.get(clean_provider)
        if not cipher:
            raise ValidationError(f"No personal API key configured for '{clean_provider}'.")
        resolved_key = decrypt_secret(cipher)

    effective_model = (model or "").strip() or (
        row.llm_model if (row and row.llm_provider == clean_provider and row.llm_model) else None
    )
    effective_base_url = (base_url or "").strip() or (row.llm_base_url if row else None)

    client, selected_model = _create_personal_llm_client(
        clean_provider,
        resolved_key,
        model=effective_model,
        base_url=effective_base_url,
    )
    try:
        response, usage = await client.extract(
            "Return exactly the word OK.",
            "Connection test. Reply with OK only.",
        )
    finally:
        await client.aclose()

    return {
        "provider": clean_provider,
        "model": selected_model,
        "ok": "OK" in response.upper(),
        "response_preview": response[:80],
        "usage": usage,
    }
