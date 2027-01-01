"""Local LLM configuration persistence for single-user deployments."""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from dotenv import dotenv_values, set_key, unset_key

from config import settings
from libs.exceptions import PermissionDeniedError
from services.browser.public_http import PublicHTTPTransport
from services.llm import router as llm_router

# Fixed mask. Never echo a prefix or suffix of a provider key.
_CONFIGURED_KEY_MASK = "********"
_LOCAL_OLLAMA_NAMES = {"localhost", "host.docker.internal"}

LLM_ENV_FIELDS = {
    "llm_provider": "LLM_PROVIDER",
    "llm_model": "LLM_MODEL",
    "llm_required": "LLM_REQUIRED",
    "openai_api_key": "OPENAI_API_KEY",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "deepseek_api_key": "DEEPSEEK_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
    "groq_api_key": "GROQ_API_KEY",
    "mineru_api_token": "MINERU_API_TOKEN",
    "mineru_model_version": "MINERU_MODEL_VERSION",
}

MINERU_VALID_MODELS = frozenset({"vlm", "pipeline"})

PROVIDER_KEY_FIELDS = {
    "openai": "openai_api_key",
    "anthropic": "anthropic_api_key",
    "deepseek": "deepseek_api_key",
    "openrouter": "openrouter_api_key",
    "gemini": "gemini_api_key",
    "groq": "groq_api_key",
}

LOCAL_PROVIDERS = ("ollama", "lmstudio", "textgenwebui")

LOCAL_BASE_URL_ENV: dict[str, str] = {
    "ollama": "OLLAMA_BASE_URL",
    "vllm": "VLLM_BASE_URL",
    "lmstudio": "LMSTUDIO_BASE_URL",
}

LOCAL_BASE_URL_FIELD: dict[str, str] = {
    "ollama": "ollama_base_url",
    "vllm": "vllm_base_url",
    "lmstudio": "lmstudio_base_url",
}

OPENAI_COMPAT_BASE_URLS = {
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "groq": "https://api.groq.com/openai/v1",
}


def _env_path() -> Path:
    configured = os.environ.get("LOCAL_ENV_FILE")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[2] / ".env"


def _mask_secret(secret: str) -> str | None:
    """Return a constant mask when a key is set.

    The previous mask kept the first and last four characters. That is still
    key material, so callers only learn whether a key is configured.
    """
    if not secret:
        return None
    return _CONFIGURED_KEY_MASK


def ensure_single_user_runtime_config(*, allow_admin: bool = False) -> None:
    """Shared provider keys live in the process environment and ``.env``.

    默认保持 Fail-Closed（兼容既有安全回归测试）；仅已通过 ``require_admin`` 校验的
    管理员路由显式传入 ``allow_admin=True`` 放行。
    """
    if settings.deployment_mode == "single_user" or allow_admin:
        return
    raise PermissionDeniedError(
        "LLM runtime configuration is only available in single-user mode"
    )


def _reject_single_line(value: str, field: str) -> str:
    if any(char in value for char in ("\n", "\r", "\x00")):
        from libs.exceptions import ValidationError

        raise ValidationError(f"{field} must be a single line")
    return value


def _allow_private_ollama_host(hostname: str) -> bool:
    """Local and docker hostnames may resolve to loopback or private IPs.

    Public names stay on the default transport, which rejects those answers.
    Link-local and metadata addresses are never allowed, including literals.
    """
    host = hostname.lower().rstrip(".")
    if host in _LOCAL_OLLAMA_NAMES or host.endswith(".localhost"):
        return True
    if "." not in host or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (address.is_loopback or address.is_private) and not (
        address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def _normalize_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _apply_runtime_setting(field: str, value: Any) -> None:
    setattr(settings, field, value)
    env_name = LLM_ENV_FIELDS[field]
    if isinstance(value, bool):
        os.environ[env_name] = "true" if value else "false"
    elif value:
        os.environ[env_name] = str(value)
    else:
        os.environ.pop(env_name, None)


def _refresh_llm_registry() -> None:
    llm_router.reset_global_registry()


def _get_provider_secret(provider: str) -> str:
    field = PROVIDER_KEY_FIELDS.get(provider)
    if not field:
        return ""
    return str(getattr(settings, field, "") or "")


def get_llm_runtime_config(*, allow_admin: bool = False) -> dict[str, Any]:
    ensure_single_user_runtime_config(allow_admin=allow_admin)
    env_values = dotenv_values(_env_path())
    providers = []
    for provider in (*PROVIDER_KEY_FIELDS.keys(), *LOCAL_PROVIDERS):
        field = PROVIDER_KEY_FIELDS.get(provider)
        raw = (
            str(
                env_values.get(LLM_ENV_FIELDS[field], "")
                or getattr(settings, field)
                or ""
            )
            if field
            else ""
        )
        providers.append(
            {
                "provider": provider,
                "has_key": bool(raw),
                "masked_key": _mask_secret(raw),
                "requires_key": provider in PROVIDER_KEY_FIELDS,
            }
        )

    raw_mineru = str(
        env_values.get("MINERU_API_TOKEN", "")
        or getattr(settings, "mineru_api_token", "")
        or ""
    ).strip()
    mineru_ver = str(
        env_values.get("MINERU_MODEL_VERSION", "")
        or getattr(settings, "mineru_model_version", "vlm")
        or "vlm"
    ).strip().lower()
    if mineru_ver not in MINERU_VALID_MODELS:
        mineru_ver = "vlm"

    return {
        "provider": settings.llm_provider,
        "model": settings.llm_model,
        "llm_required": settings.llm_required,
        "providers": providers,
        "mineru_configured": bool(raw_mineru),
        "mineru_masked_token": _mask_secret(raw_mineru),
        "mineru_model_version": mineru_ver,
    }


def _format_env_value(value: str) -> str:
    """仅当值包含引号、反斜杠、空白或 shell 特殊字符时用单引号转义，避免污染普通配置值。"""
    if any(ch in value for ch in ("'", '"', "\\", "#", "$", " ", "\t")):
        escaped = value.replace("\\", "\\\\").replace("'", "\\'")
        return f"'{escaped}'"
    return value


def _rewrite_env_in_place(env_path: Path, env_key: str, value: str | None) -> None:
    """当代码目录只读但 .env 文件本身可写时，原地更新或删除指定键（避免同目录建临时文件触发 PermissionError）。"""
    existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    lines = existing.splitlines(keepends=True)
    prefix = f"{env_key}="
    new_lines: list[str] = []
    replaced = False
    formatted = _format_env_value(value) if value is not None else None

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith(prefix) or stripped.startswith(f"export {prefix}"):
            if formatted is not None and not replaced:
                new_lines.append(f"{env_key}={formatted}\n")
                replaced = True
            # 若 value is None（删除）或重复键则跳过
            continue
        new_lines.append(line)

    if formatted is not None and not replaced:
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] = new_lines[-1] + "\n"
        new_lines.append(f"{env_key}={formatted}\n")

    with env_path.open("w", encoding="utf-8") as fh:
        fh.writelines(new_lines)


def _set_env_key(env_path: Path, env_key: str, value: str) -> None:
    try:
        set_key(env_path, env_key, value, quote_mode="auto")
    except PermissionError:
        _rewrite_env_in_place(env_path, env_key, value)


def _unset_env_key(env_path: Path, env_key: str) -> None:
    try:
        unset_key(env_path, env_key, quote_mode="auto")
    except PermissionError:
        _rewrite_env_in_place(env_path, env_key, None)


def update_llm_runtime_config(payload: dict[str, Any], *, allow_admin: bool = False) -> dict[str, Any]:
    ensure_single_user_runtime_config(allow_admin=allow_admin)
    env_path = _env_path()

    updates: dict[str, Any] = {}
    if "provider" in payload:
        updates["llm_provider"] = _reject_single_line(
            str(payload["provider"]).strip().lower(), "provider"
        )
    if "model" in payload:
        updates["llm_model"] = _reject_single_line(
            str(payload["model"]).strip(), "model"
        )
    if "llm_required" in payload:
        updates["llm_required"] = _normalize_bool(payload["llm_required"])

    base_url_update: tuple[str, str, str] | None = None
    if "base_url" in payload:
        target_provider = updates.get("llm_provider", settings.llm_provider)
        env_key = LOCAL_BASE_URL_ENV.get(target_provider)
        attr_field = LOCAL_BASE_URL_FIELD.get(target_provider)
        if env_key and attr_field:
            base_url = _reject_single_line(
                str(payload["base_url"]).strip().rstrip("/"), "base_url"
            )
            base_url_update = (env_key, attr_field, base_url)

    provider_keys = payload.get("provider_keys") or {}
    for provider, secret in provider_keys.items():
        field = PROVIDER_KEY_FIELDS.get(provider)
        if not field:
            continue
        updates[field] = _reject_single_line(str(secret).strip(), field)

    llm_changed = bool(updates) or base_url_update is not None

    if "mineru_api_token" in payload and payload["mineru_api_token"] is not None:
        raw_token = _reject_single_line(str(payload["mineru_api_token"]).strip(), "mineru_api_token")
        # 防止前端误将脱敏掩码 "********" 回传覆盖真实 Token
        if raw_token != _CONFIGURED_KEY_MASK:
            updates["mineru_api_token"] = raw_token

    if "mineru_model_version" in payload and payload["mineru_model_version"] is not None:
        ver = _reject_single_line(
            str(payload["mineru_model_version"]).strip().lower(), "mineru_model_version"
        )
        if ver not in MINERU_VALID_MODELS:
            from libs.exceptions import ValidationError

            raise ValidationError("mineru_model_version must be 'vlm' or 'pipeline'.")
        updates["mineru_model_version"] = ver

    env_path.touch(exist_ok=True)
    if base_url_update is not None:
        env_key, attr_field, base_url = base_url_update
        _set_env_key(env_path, env_key, base_url)
        setattr(settings, attr_field, base_url)
        os.environ[env_key] = base_url

    for field, value in updates.items():
        env_name = LLM_ENV_FIELDS[field]
        if value == "":
            _unset_env_key(env_path, env_name)
        else:
            serialized = "true" if value is True else "false" if value is False else str(value)
            _set_env_key(env_path, env_name, serialized)
        _apply_runtime_setting(field, value)

    if llm_changed:
        _refresh_llm_registry()
    return get_llm_runtime_config(allow_admin=allow_admin)


async def test_llm_connection(
    provider: str,
    model: str | None = None,
    api_key: str | None = None,
    *,
    allow_admin: bool = False,
) -> dict[str, Any]:
    ensure_single_user_runtime_config(allow_admin=allow_admin)
    provider = _reject_single_line(provider.strip().lower(), "provider")
    if api_key is not None:
        api_key = _reject_single_line(api_key, "api_key")
    secret = (api_key or "").strip() or _get_provider_secret(provider)
    if provider not in PROVIDER_KEY_FIELDS and provider not in LOCAL_PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    if provider in PROVIDER_KEY_FIELDS and not secret:
        raise ValueError(f"No API key configured for {provider}")

    selected_model = (model or "").strip() or llm_router.default_model_for_provider(
        provider, settings.llm_model
    )

    if provider == "anthropic":
        client = llm_router.AnthropicClient(secret, selected_model)
    elif provider == "ollama":
        client = llm_router.OpenAIClient(
            "ollama",
            selected_model,
            base_url=f"{settings.ollama_base_url}/v1",
            name="ollama",
        )
    elif provider == "lmstudio":
        client = llm_router.OpenAIClient(
            "lm-studio",
            selected_model,
            base_url=settings.lmstudio_base_url,
            name="lmstudio",
        )
    elif provider == "textgenwebui":
        client = llm_router.OpenAIClient(
            "none",
            selected_model,
            base_url=settings.textgenwebui_base_url,
            name="textgenwebui",
        )
    else:
        client = llm_router.OpenAIClient(
            secret,
            selected_model,
            base_url=OPENAI_COMPAT_BASE_URLS.get(provider),
            name=provider,
        )

    try:
        response, usage = await client.extract(
            "Return exactly the word OK.",
            "Connection test. Reply with OK only.",
        )
    finally:
        close_fn = getattr(client, "aclose", None)
        if callable(close_fn):
            try:
                await close_fn()
            except Exception:
                pass
    return {
        "provider": provider,
        "model": selected_model,
        "ok": "OK" in response.upper(),
        "response_preview": response[:80],
        "usage": usage,
    }


logger = logging.getLogger(__name__)


async def get_ollama_models(base_url: str | None = None) -> list[dict[str, Any]]:
    """Fetch available models from a running Ollama instance.

    Outside single-user mode the client-supplied base URL is ignored. The
    request uses the pinned public transport, does not follow redirects, and
    does not honor HTTP(S)_PROXY.
    """
    if settings.deployment_mode != "single_user":
        base_url = None
    url = _reject_single_line(
        (base_url or settings.ollama_base_url).strip().rstrip("/"), "base_url"
    )
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Invalid Ollama base URL")
    transport = PublicHTTPTransport(
        allow_private=_allow_private_ollama_host(parsed.hostname)
    )
    async with httpx.AsyncClient(
        timeout=10,
        transport=transport,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        resp = await client.get(f"{url}/api/tags")
        if resp.is_redirect:
            raise ValueError("Ollama redirect blocked")
        resp.raise_for_status()
        data = resp.json()
    models = data.get("models", [])
    return [
        {
            "name": m.get("name", ""),
            "size": m.get("size", 0),
            "modified_at": m.get("modified_at", ""),
        }
        for m in models
    ]
