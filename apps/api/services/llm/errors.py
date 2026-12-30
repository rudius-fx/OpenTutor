"""Human-friendly diagnostics for LLM provider failures.

Self-hosters see generic errors when a provider is unreachable and have no
idea whether the cause is a wrong URL, a missing model, an invalid key, or a
crashed server. ``describe_llm_error`` classifies a raw exception (or error
string) into one of a few well-known failure modes and returns an actionable
message that names the provider, endpoint, and model.

Classification is substring/pattern based on the error text and exception
class name, so it works uniformly across openai/httpx/aiohttp/stdlib errors
without importing any provider SDK.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# Env var holding the API key, per cloud provider (used in auth hints)
_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
}

# Local backends where "connection refused" almost always means "not started"
_LOCAL_START_HINTS = {
    "ollama": "start it with `ollama serve`",
    "lmstudio": "open LM Studio and start the local server",
    "vllm": "start the vLLM server",
    "textgenwebui": "start text-generation-webui with --api",
}


def _text_of(error: BaseException | str) -> str:
    if isinstance(error, BaseException):
        return f"{type(error).__name__}: {error}"
    return str(error)


def classify_llm_error(error: BaseException | str) -> str:
    """Classify an LLM failure into a category keyword.

    Returns one of: ``connection_refused`` | ``dns`` | ``timeout`` | ``auth``
    | ``model_not_found`` | ``quota_exhausted`` | ``rate_limit`` | ``unknown``.
    """
    text = _text_of(error).lower()

    if any(p in text for p in (
        "getaddrinfo", "name or service not known", "nodename nor servname",
        "temporary failure in name resolution", "dns",
    )):
        return "dns"
    if any(p in text for p in (
        "connection refused", "connecterror", "connection error",
        "errno 111", "winerror 10061", "all connection attempts failed",
        "cannot connect to host", "connection reset", "unreachable",
    )):
        return "connection_refused"
    if any(p in text for p in ("timed out", "timeout", "deadline exceeded")):
        return "timeout"
    if any(p in text for p in (
        "401", "403", "unauthorized", "forbidden", "invalid api key",
        "incorrect api key", "authenticationerror", "permission",
        "invalid x-api-key", "api key not valid",
    )):
        return "auth"
    if any(p in text for p in (
        "model not found", "model_not_found", "no such model",
        "try pulling it", "does not exist or you do not have access",
        "notfounderror",
    )) or ("404" in text and "model" in text):
        return "model_not_found"
    if any(p in text for p in (
        "402", "payment required", "insufficient_quota", "insufficient_balance",
        "insufficient balance", "out of credits", "credit balance", "arrearage",
        "exceeded your current quota", "余额不足", "额度不足", "欠费",
    )):
        return "quota_exhausted"
    if any(p in text for p in ("429", "rate limit", "rate_limit", "ratelimit", "quota", "overloaded")):
        return "rate_limit"
    return "unknown"


_FATAL_QUOTA_PHRASES = (
    "insufficient balance",
    "insufficient_balance",
    "insufficient_quota",
    "quota_exhausted",
    "payment required",
    "exceeded your current quota",
    "credit balance",
    "out of credits",
    "arrearage",
    "billing",
    "余额不足",
    "额度不足",
    "欠费",
    "status_code: 402",
    "http 402",
    "error code: 402",
)

_FATAL_AUTH_PHRASES = (
    "invalid_api_key",
    "invalid api key",
    "incorrect api key",
    "authentication_error",
    "authenticationerror",
    "permissiondeniederror",
    "unauthorized",
    "403 forbidden",
    "category: auth",
    "status_code: 401",
    "status_code: 403",
    "http 401",
    "http 403",
    "error code: 401",
    "error code: 403",
)

_LOCAL_NON_TRANSPORT_ERRORS = (
    ValueError,
    json.JSONDecodeError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    asyncio.TimeoutError,
    TimeoutError,
)

FATAL_QUOTA_MESSAGE = "LLM 余额或配额不足（HTTP 402），请检查 API 账户余额后重试"
FATAL_AUTH_MESSAGE = "LLM API 鉴权失败（HTTP 401/403），请检查 API Key 配置"


def _extract_http_status_code(exc: BaseException | None) -> int | None:
    """从异常及其 __cause__ 链中提取显式 HTTP 状态码。"""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, "status_code", None)
        if code is None:
            resp = getattr(cur, "response", None)
            code = getattr(resp, "status_code", None) if resp is not None else None
        if isinstance(code, int) and not isinstance(code, bool):
            return code
        cur = getattr(cur, "__cause__", None)
    return None


def is_fatal_llm_error(
    exc: BaseException,
    client: Any | None = None,
) -> tuple[bool, str]:
    """判定异常是否属于不可恢复的 LLM 致命错误（402 配额/余额不足 或 401/403 鉴权失败）。

    严格遵守 5 步安全判定：
    1. 优先读取异常及 ``__cause__`` 链上的显式 HTTP ``status_code``（402 优先于 401/403）；
    2. 无显式 HTTP 状态码时，排除纯本地非传输异常（如 ``JSONDecodeError("line 1 column 402")``、超时）；
    3. 按带边界的无歧义短语匹配（绝不使用裸 ``"402" in text``）；
    4. 仅在 ``client`` 当前真实 ``not is_healthy`` 时读取其 ``last_error_category`` / ``last_status_code``，
       避免 ``mark_healthy()`` 恢复后因历史残留字段导致永久误杀；
    5. 其余异常返回 ``(False, "")``。
    """
    # Step 1: 显式 HTTP status_code（含 __cause__）
    status_code = _extract_http_status_code(exc)
    if status_code == 402:
        return True, FATAL_QUOTA_MESSAGE
    if status_code in (401, 403):
        return True, FATAL_AUTH_MESSAGE

    # Step 2: 排除纯本地非传输异常（除非上面已命中真实 HTTP status_code）
    if isinstance(exc, _LOCAL_NON_TRANSPORT_ERRORS):
        return False, ""

    # Step 3: 带边界的明确配额/鉴权短语（含 __cause__ 文本，配额优先于鉴权）
    texts = [_text_of(exc).lower()]
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, BaseException):
        texts.append(_text_of(cause).lower())
    combined = " | ".join(texts)

    if any(phrase in combined for phrase in _FATAL_QUOTA_PHRASES):
        return True, FATAL_QUOTA_MESSAGE
    if any(phrase in combined for phrase in _FATAL_AUTH_PHRASES):
        return True, FATAL_AUTH_MESSAGE

    # Step 4: 仅当客户端当下确实处于冷却/熔断状态时，参考其健康快照
    if client is not None and not getattr(client, "is_healthy", True):
        last_cat = getattr(client, "last_error_category", None)
        last_code = getattr(client, "last_status_code", None)
        if last_cat == "quota_exhausted" or last_code == 402:
            return True, FATAL_QUOTA_MESSAGE
        if last_cat == "auth" or last_code in (401, 403):
            return True, FATAL_AUTH_MESSAGE

    return False, ""


def describe_llm_error(
    error: BaseException | str,
    *,
    provider: str = "llm",
    base_url: str | None = None,
    model: str | None = None,
) -> str:
    """Return an actionable, user-facing message for an LLM failure.

    Provider exception bodies may echo credentials or submitted content. Only
    the classified cause is exposed; endpoint credentials and query parameters
    are omitted as well.
    """
    category = classify_llm_error(error)
    endpoint = ""
    if base_url:
        try:
            parsed = urlsplit(base_url)
            host = parsed.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            if parsed.port is not None:
                host = f"{host}:{parsed.port}"
            if parsed.scheme in {"http", "https"} and host:
                endpoint = " at " + urlunsplit((parsed.scheme, host, "", "", ""))
        except ValueError:
            endpoint = " at the configured endpoint"
    model_part = f" '{model}'" if model else ""

    if category == "connection_refused":
        hint = _LOCAL_START_HINTS.get(
            provider, "check that the server is running and the URL/port are correct"
        )
        msg = f"Cannot reach {provider}{endpoint} — connection refused; {hint}."
    elif category == "dns":
        msg = (
            f"Cannot resolve the {provider} endpoint{endpoint} — "
            "the hostname looks wrong; check the base URL in settings."
        )
    elif category == "timeout":
        msg = (
            f"{provider}{endpoint} timed out — the model{model_part} may be too "
            "large for the hardware or the server is overloaded; try a smaller "
            "model or increase the timeout."
        )
    elif category == "auth":
        key_env = _KEY_ENV.get(provider)
        key_hint = f"check {key_env}" if key_env else "check the configured API key"
        msg = f"Authentication with {provider} failed — {key_hint} (expired, revoked, or pasted with whitespace?)."
    elif category == "model_not_found":
        if provider == "ollama":
            pull = f"`ollama pull {model}`" if model else "`ollama pull <model>`"
            msg = f"Model{model_part} not found on {provider}{endpoint} — pull it with {pull} or pick an installed model (`ollama list`)."
        else:
            msg = f"Model{model_part} not found on {provider}{endpoint} — check the model name in settings and your account's model access."
    elif category == "quota_exhausted":
        msg = (
            f"{provider} account has insufficient quota or balance — "
            "top up your balance or switch to another provider/model in Settings, then resume."
        )
    elif category == "rate_limit":
        msg = f"{provider} is rate-limiting or out of quota — wait and retry, or check the plan/quota for this key."
    else:
        msg = f"{provider}{endpoint} request failed — check the provider settings and server logs."

    return f"{msg} [category: {category}]"
