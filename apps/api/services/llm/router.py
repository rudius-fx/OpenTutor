"""LLM Provider Registry with circuit breaker pattern + token tracking.

This is the main entry point. All public names are re-exported here for
backward compatibility -- existing imports like
``from services.llm.router import get_llm_client`` continue to work.

Internal implementation lives in:
- circuit_breaker.py  -- progressive cooldown + circuit breaker
- base_client.py      -- abstract LLMClient ABC
- providers/          -- OpenAIClient, AnthropicClient, MockLLMClient
"""

from __future__ import annotations

import asyncio
import threading
import time
import logging
from typing import Any, AsyncIterator

from sqlalchemy.exc import SQLAlchemyError

from config import settings
from libs.exceptions import LLMUnavailableError

# ── Re-exports (backward compatibility) ──────────────────────
from services.llm.circuit_breaker import (  # noqa: F401
    COOLDOWN_STEPS,
    CIRCUIT_OPEN_THRESHOLD,
    CIRCUIT_RESET_TIMEOUT,
)
from services.llm.base_client import LLMClient  # noqa: F401
from services.llm.providers.openai_client import (  # noqa: F401
    OpenAIClient,
    _build_openai_user_content,
)
from services.llm.providers.anthropic_client import (  # noqa: F401
    AnthropicClient,
    _build_anthropic_user_content,
)
from services.llm.providers.mock_client import MockLLMClient  # noqa: F401

logger = logging.getLogger(__name__)


class LLMConfigurationError(RuntimeError):
    """Raised when AI features are used without a configured real provider."""


# ──────────────────────────────────────────────────────────────
# Provider Registry (nanobot pattern)
# ──────────────────────────────────────────────────────────────

class ProviderRegistry:
    """Registry of LLM providers with automatic fallback.

    Borrowed from nanobot: keyword-based registration + easy extension.
    Added: circuit breaker fallback chain.
    """

    def __init__(self):
        self._providers: dict[str, LLMClient] = {}
        self._primary: str | None = None
        self._fallback_order: list[str] = []
        self._model_variants: dict[str, LLMClient] = {}
        # Background health monitor (OpenClaw pattern)
        self._probe_cache: dict[str, dict] = {}
        self._probe_task: "asyncio.Task[None] | None" = None

    def register(self, name: str, client: LLMClient, primary: bool = False):
        """Register a provider."""
        self._providers[name] = client
        if primary:
            self._primary = name
        if name not in self._fallback_order:
            self._fallback_order.append(name)

    def register_variant(self, hint: str, client: LLMClient):
        """Register a model variant for size hints (large/small/fast)."""
        self._model_variants[hint] = client

    def reset_all_circuit_breakers(self) -> int:
        """显式重置注册表内所有 provider 与 model variant 的熔断状态。"""
        seen: set[int] = set()
        count = 0
        for client in (*self._providers.values(), *self._model_variants.values()):
            cid = id(client)
            if cid in seen:
                continue
            seen.add(cid)
            if hasattr(client, "reset_circuit_breaker"):
                client.reset_circuit_breaker()
            elif hasattr(client, "mark_healthy"):
                client.mark_healthy()
            count += 1
        return count

    def get_last_failure_snapshot(self, name: str | None = None) -> dict | None:
        """返回最近一次 LLM 异常的结构化诊断快照（不含密钥）。"""
        candidates: list[LLMClient] = []
        if name and name in self._model_variants:
            candidates.append(self._model_variants[name])
        if name and name in self._providers:
            candidates.append(self._providers[name])
        if self._primary and self._primary in self._providers:
            candidates.append(self._providers[self._primary])
        for pname in self._fallback_order:
            if pname in self._providers:
                candidates.append(self._providers[pname])
        candidates.extend(self._model_variants.values())

        seen: set[int] = set()
        for client in candidates:
            cid = id(client)
            if cid in seen:
                continue
            seen.add(cid)
            detail = getattr(client, "last_error_detail", None)
            cat = getattr(client, "last_error_category", None)
            code = getattr(client, "last_status_code", None)
            if detail or cat or code is not None or not client.is_healthy:
                return {
                    "category": cat or "unknown",
                    "status_code": code,
                    "detail": detail,
                    "provider": getattr(client, "provider_name", type(client).__name__),
                    "model": getattr(client, "model", None),
                }
        return None

    def get(self, name: str | None = None) -> LLMClient:
        """Get a healthy provider, with automatic fallback.

        Args:
            name: Provider name (e.g. "openai"), model preference hint
                  ("large"/"small"/"fast"), or None for default.

        Fallback chain: model_variants -> primary -> fallback_order.
        """
        if not self._providers:
            raise LLMConfigurationError(
                "No LLM provider is configured. Set an API key or local LLM backend before using AI features."
            )

        # Check model_preference hints (large/small/fast) first
        if name and name in self._model_variants:
            client = self._model_variants[name]
            if client.is_healthy:
                return client
            # If variant is unhealthy, fall through to primary/fallback

        # Translate unknown names to None for fallback
        if name and name not in self._providers:
            name = None  # Fall through to primary/fallback chain

        # Try requested provider first
        if name and name in self._providers:
            client = self._providers[name]
            if client.is_healthy:
                return client

        # Try primary
        if self._primary and self._primary in self._providers:
            client = self._providers[self._primary]
            if client.is_healthy:
                return client

        # Fallback chain
        for provider_name in self._fallback_order:
            client = self._providers[provider_name]
            if client.is_healthy:
                logger.info(f"Falling back to {provider_name}")
                return client

        # Surface the per-provider diagnostics recorded by the circuit breaker
        # so users see *why* (wrong URL / server down / bad key / missing model)
        # instead of a generic failure.
        reasons = "; ".join(
            f"{name}: {client.last_error_detail}"
            for name, client in self._providers.items()
            if getattr(client, "last_error_detail", None)
        )
        message = "All LLM providers are unhealthy."
        if reasons:
            message = f"{message} {reasons}"
        else:
            message = f"{message} Please check API keys and network."
        raise RuntimeError(message)

    @property
    def available_providers(self) -> list[str]:
        return list(self._providers.keys())

    @property
    def primary_name(self) -> str | None:
        """Name of the primary provider (public accessor)."""
        return self._primary

    async def ping_all(self) -> dict[str, bool]:
        """Actively probe all providers and return live health status."""
        import asyncio
        results = await asyncio.gather(
            *(client.ping() for client in self._providers.values()),
            return_exceptions=True,
        )
        return {
            name: (r is True)
            for (name, _), r in zip(self._providers.items(), results)
        }

    # ── Background health monitor (OpenClaw pattern) ──────────

    def start_health_monitor(self, interval: float = 30.0):
        """Start background health probe loop. Call once at app startup."""
        import asyncio
        if self._probe_task is not None:
            return

        async def _loop():
            while True:
                await self._refresh_probe_cache()
                await asyncio.sleep(interval)

        self._probe_task = asyncio.create_task(_loop())
        logger.info("Health monitor started (interval=%ss)", interval)

    async def stop_health_monitor(self):
        """Cancel background probe loop on shutdown."""
        import asyncio
        task = self._probe_task
        if task is not None and isinstance(task, asyncio.Task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self._probe_task = None

    async def _refresh_probe_cache(self):
        """Probe every provider, store detailed results in cache."""
        import asyncio
        items = list(self._providers.items())
        results = await asyncio.gather(
            *(self._probe_one(name, client) for name, client in items),
            return_exceptions=True,
        )
        for (name, _), result in zip(items, results):
            if isinstance(result, dict):
                self._probe_cache[name] = result
            else:
                self._probe_cache[name] = {
                    "healthy": False,
                    "status": "error",
                    "error": str(result),
                    "latency_ms": 0,
                    "checked_at": time.time(),
                }

    async def _probe_one(self, name: str, client: LLMClient) -> dict:
        start = time.time()
        try:
            healthy = await client.ping()
            elapsed = (time.time() - start) * 1000
            return {
                "healthy": healthy,
                "status": "ok" if healthy else "unhealthy",
                "error": None if healthy else getattr(client, '_last_error', None),
                "latency_ms": round(elapsed, 1),
                "checked_at": time.time(),
            }
        except Exception as e:  # Catch-all: wraps arbitrary probe failures into health status dict
            logger.debug("Provider %s probe failed: %s", name, e)
            elapsed = (time.time() - start) * 1000
            return {
                "healthy": False,
                "status": "error",
                "error": str(e),
                "latency_ms": round(elapsed, 1),
                "checked_at": time.time(),
            }

    @property
    def provider_health_cached(self) -> dict[str, dict]:
        """Cached probe details per provider (OpenClaw pattern)."""
        return dict(self._probe_cache)

    @property
    def provider_health(self) -> dict[str, bool]:
        """Health status of all registered providers (public accessor)."""
        if self._probe_cache:
            return {name: d["healthy"] for name, d in self._probe_cache.items()}
        return {name: client.is_healthy for name, client in self._providers.items()}

    async def aclose(self) -> None:
        """关闭注册表内所有去重客户端的底层 HTTP 连接池。"""
        seen: set[int] = set()
        for client in (*self._providers.values(), *self._model_variants.values()):
            cid = id(client)
            if cid in seen:
                continue
            seen.add(cid)
            close_fn = getattr(client, "aclose", None)
            if callable(close_fn):
                try:
                    await close_fn()
                except Exception:
                    logger.debug(
                        "Ignoring client.aclose() error for %s",
                        getattr(client, "provider_name", type(client).__name__),
                    )


PERSONAL_AI_UNAVAILABLE_MESSAGE = (
    "AI features are unavailable for your account. "
    "Configure your personal AI API key in Settings, or ask an administrator to enable shared AI access."
)


class RestrictedProviderRegistry(ProviderRegistry):
    """无 AI 凭据权限时的受限空注册表：所有 .get() 均拒绝并抛出 LLMUnavailableError。"""

    def get(self, name: str | None = None) -> LLMClient:
        raise LLMUnavailableError(PERSONAL_AI_UNAVAILABLE_MESSAGE)


async def _record_usage_detached(
    *,
    db_factory: Any,
    user_id: Any,
    course_id: Any,
    call_source: str,
    credential_source: str,
    model_provider: str,
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
    tool_calls: int = 0,
) -> None:
    """以独立异步短事务持久化单次 LLM 调用账单，严禁异常干扰主业务流或测试清理。"""
    try:
        from services.llm.usage import record_usage

        async with db_factory() as db:
            await record_usage(
                db,
                user_id=user_id,
                course_id=course_id,
                agent_name=call_source,
                model_provider=model_provider,
                model_name=model_name,
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                cached_tokens=int(cached_tokens or 0),
                cache_creation_tokens=int(cache_creation_tokens or 0),
                tool_calls=int(tool_calls or 0),
                metadata={
                    "credential_source": credential_source,
                    "call_source": call_source,
                },
            )
    except asyncio.CancelledError:
        return
    except (SQLAlchemyError, RuntimeError, OSError, ConnectionError, TimeoutError, ValueError) as exc:
        logger.debug("Metered usage recording skipped: %s", exc)


class MeteredLLMClient:
    """并发安全的 LLMClient 计量代理：按请求级上下文异步记账，不篡改底层单例状态。"""

    def __init__(self, inner: LLMClient, ctx: Any):
        self._inner = inner
        self._ctx = ctx

    def _schedule_record(
        self,
        input_tokens: int,
        output_tokens: int,
        tool_calls: int = 0,
        *,
        cached_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ) -> None:
        user_id = getattr(self._ctx, "user_id", None)
        if user_id is None:
            return
        db_factory = getattr(self._ctx, "db_factory", None)
        if db_factory is None:
            import database as database_module

            db_factory = database_module.async_session
        try:
            loop = asyncio.get_running_loop()
            if loop.is_closed():
                return
            from services.agent.background_runtime import track_background_task

            task = loop.create_task(
                _record_usage_detached(
                    db_factory=db_factory,
                    user_id=user_id,
                    course_id=getattr(self._ctx, "course_id", None),
                    call_source=getattr(self._ctx, "call_source", "api") or "api",
                    credential_source=getattr(self._ctx, "credential_source", "shared") or "shared",
                    model_provider=getattr(self._inner, "provider_name", "unknown") or "unknown",
                    model_name=getattr(self._inner, "model", "unknown") or "unknown",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    cache_creation_tokens=cache_creation_tokens,
                    tool_calls=tool_calls,
                )
            )
            track_background_task(task)
        except RuntimeError:
            pass

    async def chat(
        self,
        system_prompt: str,
        user_message: str,
        images: list[dict] | None = None,
        *,
        temperature: float | None = None,
    ) -> tuple[str, dict]:
        if temperature is not None:
            text, usage = await self._inner.chat(
                system_prompt, user_message, images, temperature=temperature
            )
        else:
            text, usage = await self._inner.chat(system_prompt, user_message, images)
        usage_dict = usage if isinstance(usage, dict) else {}
        self._schedule_record(
            int(usage_dict.get("input_tokens", 0) or 0),
            int(usage_dict.get("output_tokens", 0) or 0),
            cached_tokens=int(usage_dict.get("cached_tokens", 0) or 0),
            cache_creation_tokens=int(usage_dict.get("cache_creation_tokens", 0) or 0),
        )
        return text, usage

    async def extract(self, system_prompt: str, user_message: str) -> tuple[str, dict]:
        # 直接委托底层 extract() 仅记账 1 次，避免内部调 chat() 触发双倍计费
        text, usage = await self._inner.extract(system_prompt, user_message)
        usage_dict = usage if isinstance(usage, dict) else {}
        self._schedule_record(
            int(usage_dict.get("input_tokens", 0) or 0),
            int(usage_dict.get("output_tokens", 0) or 0),
            cached_tokens=int(usage_dict.get("cached_tokens", 0) or 0),
            cache_creation_tokens=int(usage_dict.get("cache_creation_tokens", 0) or 0),
        )
        return text, usage

    async def _metered_chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
    ) -> tuple[str, list[dict], dict]:
        text, tool_calls, usage = await self._inner.chat_with_tools(messages, tools)
        usage_dict = usage if isinstance(usage, dict) else {}
        self._schedule_record(
            int(usage_dict.get("input_tokens", 0) or 0),
            int(usage_dict.get("output_tokens", 0) or 0),
            tool_calls=len(tool_calls) if isinstance(tool_calls, list) else 0,
            cached_tokens=int(usage_dict.get("cached_tokens", 0) or 0),
            cache_creation_tokens=int(usage_dict.get("cache_creation_tokens", 0) or 0),
        )
        return text, tool_calls, usage

    async def stream_chat(
        self,
        system_prompt: str,
        user_message: str,
        images: list[dict] | None = None,
    ) -> AsyncIterator[str]:
        reset_fn = getattr(self._inner, "_reset_task_usage", None)
        if callable(reset_fn):
            reset_fn()
        yielded_chunks = 0
        completed = False
        try:
            async for chunk in self._inner.stream_chat(system_prompt, user_message, images):
                yielded_chunks += 1
                yield chunk
            completed = True
        finally:
            get_usage_fn = getattr(self._inner, "get_call_usage", None)
            usage = get_usage_fn() if callable(get_usage_fn) else {}
            in_tok = int(usage.get("input_tokens", 0) or 0) if isinstance(usage, dict) else 0
            out_tok = int(usage.get("output_tokens", 0) or 0) if isinstance(usage, dict) else 0
            cached_tok = int(usage.get("cached_tokens", 0) or 0) if isinstance(usage, dict) else 0
            creation_tok = int(usage.get("cache_creation_tokens", 0) or 0) if isinstance(usage, dict) else 0
            # 有真实 token 或流正常产出内容（兼容不返回 chunk.usage 的 custom 网关）时记录 1 次调用；
            # 异常中断且无 usage 时绝不误记陈旧账单；不清空 ContextVar 以便上游读取 get_last_usage()
            if in_tok > 0 or out_tok > 0 or (completed and yielded_chunks > 0):
                self._schedule_record(
                    in_tok,
                    out_tok,
                    cached_tokens=cached_tok,
                    cache_creation_tokens=creation_tok,
                )

    def __getattr__(self, name: str) -> Any:
        if name == "chat_with_tools":
            if hasattr(self._inner, "chat_with_tools"):
                return self._metered_chat_with_tools
            raise AttributeError(name)
        return getattr(self._inner, name)


def _wrap_metered_client(client: LLMClient, ctx: Any) -> Any:
    if isinstance(client, (MockLLMClient, MeteredLLMClient)):
        return client
    if getattr(client, "provider_name", None) == "mock":
        return client
    if getattr(ctx, "user_id", None) is None:
        return client
    return MeteredLLMClient(client, ctx)


class ScopedProviderRegistry:
    """只读轻量包装器：动态按当前请求上下文包装计量代理，绝不修改共享/缓存 ProviderRegistry。"""

    def __init__(self, inner: ProviderRegistry, ctx: Any):
        self._inner = inner
        self._ctx = ctx

    def get(self, name: str | None = None) -> Any:
        client = self._inner.get(name)
        return _wrap_metered_client(client, self._ctx)

    @property
    def available_providers(self) -> list[str]:
        return self._inner.available_providers

    @property
    def primary_name(self) -> str | None:
        return self._inner.primary_name

    @property
    def provider_health(self) -> dict[str, bool]:
        return self._inner.provider_health

    @property
    def provider_health_cached(self) -> dict[str, dict]:
        return self._inner.provider_health_cached

    async def ping_all(self) -> dict[str, bool]:
        return await self._inner.ping_all()

    def reset_all_circuit_breakers(self) -> int:
        return self._inner.reset_all_circuit_breakers()

    def get_last_failure_snapshot(self, name: str | None = None) -> dict | None:
        return self._inner.get_last_failure_snapshot(name)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


# ──────────────────────────────────────────────────────────────
# Registry builder and global singleton
# ──────────────────────────────────────────────────────────────

_registry: ProviderRegistry | None = None
_registry_lock = threading.Lock()


def _register_variant(registry: ProviderRegistry, provider: str, variant_model: str, hint: str):
    """Create a variant client using the same provider but a different model."""
    primary_client = registry._providers.get(provider)
    if primary_client is None:
        return
    if isinstance(primary_client, OpenAIClient):
        variant = OpenAIClient(
            primary_client.client.api_key,
            variant_model,
            base_url=str(primary_client.client.base_url) if primary_client.client.base_url else None,
            name=f"{provider}-{hint}",
        )
        registry.register_variant(hint, variant)
    elif isinstance(primary_client, AnthropicClient):
        variant = AnthropicClient(primary_client.client.api_key, variant_model)
        registry.register_variant(hint, variant)


# ── Declarative provider definitions ─────────────────────────
# Each entry: (name, settings_key_attr, base_url, default_model, model_prefixes)
_OPENAI_COMPAT_PROVIDERS = [
    ("openai",     "openai_api_key",     None,                                                           "gpt-4o-mini",              ("gpt-", "o1-", "o3-", "o4-")),
    ("deepseek",   "deepseek_api_key",   "https://api.deepseek.com/v1",                                  "deepseek-chat",            ("deepseek-",)),
    ("openrouter", "openrouter_api_key", "https://openrouter.ai/api/v1",                                 "openai/gpt-4o-mini",       ()),
    ("gemini",     "gemini_api_key",     "https://generativelanguage.googleapis.com/v1beta/openai/",     "gemini-2.0-flash",         ("gemini-",)),
    ("groq",       "groq_api_key",       "https://api.groq.com/openai/v1",                               "llama-3.3-70b-versatile",  ("llama-", "mixtral-", "gemma-")),
]

_LOCAL_PROVIDERS = [
    # (name, dummy_api_key, base_url_attr)
    ("vllm",          "none",       "vllm_base_url"),
    ("lmstudio",      "lm-studio",  "lmstudio_base_url"),
    ("textgenwebui",  "none",       "textgenwebui_base_url"),
]


def _resolve_model(user_model: str, default_model: str, prefixes: tuple[str, ...]) -> str:
    """Pick provider-appropriate model: use user_model if it matches prefixes, else default."""
    if not prefixes:
        return default_model
    if any(user_model.lower().startswith(p) for p in prefixes):
        return user_model
    return default_model


def _build_registry() -> ProviderRegistry:
    """Build the provider registry from env vars."""
    registry = ProviderRegistry()
    provider = settings.llm_provider.lower()
    model = settings.llm_model

    # --- OpenAI-compatible cloud providers ---
    for name, key_attr, base_url, default_model, prefixes in _OPENAI_COMPAT_PROVIDERS:
        api_key = getattr(settings, key_attr, None)
        if not api_key:
            continue
        pmodel = model if provider == name else _resolve_model(model, default_model, prefixes)
        client = OpenAIClient(api_key, pmodel, base_url=base_url, name=name)
        registry.register(name, client, primary=(provider == name))

    # --- Anthropic (separate client class) ---
    if settings.anthropic_api_key:
        amodel = model if provider == "anthropic" else (
            model if model.lower().startswith("claude-") else "claude-sonnet-4-20250514"
        )
        client = AnthropicClient(settings.anthropic_api_key, amodel)
        registry.register("anthropic", client, primary=(provider == "anthropic"))

    # --- Ollama (opt-in local provider) ---
    if provider == "ollama":
        ollama_model = model or "llama3.2:3b"
        ollama_client = OpenAIClient(
            "ollama",
            ollama_model,
            base_url=f"{settings.ollama_base_url}/v1",
            name="ollama",
        )
        registry.register("ollama", ollama_client, primary=True)

    # --- Local inference backends (only when selected) ---
    for name, dummy_key, base_url_attr in _LOCAL_PROVIDERS:
        if provider == name:
            client = OpenAIClient(dummy_key, model, base_url=getattr(settings, base_url_attr), name=name)
            registry.register(name, client, primary=True)

    # --- Generic OpenAI-compatible endpoint ---
    if settings.custom_llm_base_url:
        client = OpenAIClient(
            settings.custom_llm_api_key or "none",
            settings.custom_llm_model or model,
            base_url=settings.custom_llm_base_url, name="custom",
        )
        registry.register("custom", client, primary=(provider == "custom"))

    # --- LiteLLM (opt-in universal adapter) ---
    if settings.use_litellm and settings.litellm_model:
        try:
            from services.llm.litellm_client import LiteLLMClient
            client = LiteLLMClient(
                model=settings.litellm_model,
                api_base=settings.litellm_api_base or None,
                api_key=settings.litellm_api_key or None,
            )
            registry.register("litellm", client, primary=True)
            logger.info("LiteLLM provider registered with model: %s", settings.litellm_model)
        except ImportError:
            logger.warning("LiteLLM requested but not installed. Run: pip install litellm")
        except (ConnectionError, ValueError, RuntimeError, OSError) as e:
            logger.exception("LiteLLM registration failed")

    # --- Model size variants (agent preference routing) ---
    for attr, hint in [("llm_model_large", "large"), ("llm_model_small", "small"),
                       ("llm_model_fast", "fast"), ("llm_model_standard", "standard"),
                       ("llm_model_frontier", "frontier")]:
        variant_model = getattr(settings, attr, None)
        if variant_model and variant_model != model:
            _register_variant(registry, provider, variant_model, hint)
    # Alias fallbacks: fast<->small, frontier<->large
    if "fast" not in registry._model_variants and "small" in registry._model_variants:
        registry.register_variant("fast", registry._model_variants["small"])
    if "frontier" not in registry._model_variants and "large" in registry._model_variants:
        registry.register_variant("frontier", registry._model_variants["large"])

    # --- Mock fallback ---
    if not registry.available_providers:
        if settings.llm_required:
            logger.error(
                "No LLM provider configured while LLM_REQUIRED is enabled. "
                "AI endpoints will fail until a real provider is configured."
            )
        else:
            logger.warning(
                "No LLM provider available; using mock fallback. "
                "Install Ollama (https://ollama.com) for local AI, or set an API key "
                "(OPENAI_API_KEY / ANTHROPIC_API_KEY / etc.) for cloud providers."
            )
            registry.register("mock", MockLLMClient(), primary=True)

    return registry


def default_model_for_provider(provider: str, configured_model: str | None = None) -> str:
    """为指定 provider 推导默认模型（兼容未显式传入 model 的连通性测试）。"""
    p = (provider or "").strip().lower()
    user_model = (configured_model or "").strip()
    for name, _key_attr, _base_url, default_model, prefixes in _OPENAI_COMPAT_PROVIDERS:
        if name == p:
            return _resolve_model(user_model, default_model, prefixes) if user_model else default_model
    if p == "anthropic":
        if user_model.lower().startswith("claude-"):
            return user_model
        return "claude-sonnet-4-20250514"
    if p == "ollama":
        return user_model or "llama3.2:3b"
    return user_model or "gpt-4o-mini"


# 兼容别名
_default_model_for_provider = default_model_for_provider


def reset_global_registry() -> None:
    """热重载站点全局注册表：安全停止旧健康探测协程并异步关闭旧 HTTP 连接池。"""
    global _registry
    with _registry_lock:
        old = _registry
        _registry = None
    if old is None:
        return
    probe_task = getattr(old, "_probe_task", None)
    if probe_task is not None and isinstance(probe_task, asyncio.Task) and not probe_task.done():
        try:
            probe_task.cancel()
        except Exception:
            pass
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if not loop.is_closed():
        async def _cleanup_old_registry() -> None:
            try:
                await old.stop_health_monitor()
            except Exception:
                pass
            try:
                await old.aclose()
            except Exception:
                pass

        try:
            task = loop.create_task(_cleanup_old_registry())
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        except RuntimeError:
            pass


def get_global_registry() -> ProviderRegistry:
    """获取站点全局 ProviderRegistry 单例（忽略请求级 contextvars）。"""
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = _build_registry()
    return _registry


def get_llm_client(provider: str | None = None) -> LLMClient:
    """Get or create LLM client from the effective Provider Registry (context-aware).

    - 请求级上下文为 none → 抛 LLMUnavailableError
    - 请求级上下文为 personal → 返回带计量代理的个人 BYOK 客户端（绝不回退站长 Key）
    - 请求级上下文为 shared → 返回带计量代理的站点全局客户端
    - 无请求级上下文 → 返回站点全局客户端
    """
    return get_registry().get(provider)


def get_registry(*, use_context: bool = True) -> ProviderRegistry:
    """Get the effective provider registry (context-aware by default)."""
    if use_context:
        from services.llm.context import get_llm_context

        ctx = get_llm_context()
        if ctx is not None:
            if ctx.credential_source == "none":
                return RestrictedProviderRegistry()
            if ctx.credential_source == "personal" and ctx.personal_registry is not None:
                return ScopedProviderRegistry(ctx.personal_registry, ctx)  # type: ignore[return-value]
            return ScopedProviderRegistry(get_global_registry(), ctx)  # type: ignore[return-value]
    return get_global_registry()


def reset_llm_circuit_breakers() -> int:
    """重置全局注册表中所有 LLM 客户端的熔断器（用户处理异常后调用）。"""
    return get_registry().reset_all_circuit_breakers()


def get_llm_failure_snapshot(name: str | None = None) -> dict | None:
    """读取最近一次 LLM 失败的结构化诊断快照。"""
    return get_registry().get_last_failure_snapshot(name)
