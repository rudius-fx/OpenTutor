"""LiteLLM provider integration.

Opt-in alternative that provides access to 100+ LLM backends through
the litellm library. Enable via USE_LITELLM=true in environment.

When enabled, LiteLLM acts as a universal adapter -- you can use any
model string that litellm supports (e.g., "anthropic/claude-3-opus",
"openai/gpt-4o", "azure/gpt-4", "bedrock/claude-3", etc.)
"""

import json
import logging
from typing import Any, AsyncIterator

import httpx
import openai

from services.llm.base_client import LLMClient

logger = logging.getLogger(__name__)

# Match the OpenAI/Anthropic clients: 10s connect, 120s read, 30s write, 10s pool.
_LITELLM_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)


def _build_litellm_user_content(text: str, images: list[dict] | None = None) -> str | list[dict]:
    """Build OpenAI/LiteLLM-compatible user content with optional vision image blocks."""
    if not images:
        return text
    content: list[dict] = [{"type": "text", "text": text}]
    for img in images:
        data_uri = f"data:{img.get('media_type', 'image/png')};base64,{img['data']}"
        content.append({"type": "image_url", "image_url": {"url": data_uri, "detail": "auto"}})
    return content


class LiteLLMClient(LLMClient):
    """LLM client backed by the litellm library.

    Provides a unified interface to 100+ LLM providers through litellm's
    routing layer. Supports streaming, function calling, and token tracking.
    """

    provider_name = "litellm"

    def __init__(
        self, model: str, api_base: str | None = None, api_key: str | None = None
    ):
        super().__init__()
        self.model = model
        self.api_base = api_base
        self.api_key = api_key

        # Verify litellm is available
        try:
            import litellm

            self._litellm = litellm
            # Suppress litellm's verbose logging
            litellm.suppress_debug_info = True
        except ImportError:
            raise ImportError(
                "litellm is required for USE_LITELLM=true. "
                "Install it with: pip install litellm"
            )

    def _completion_kwargs(self, **overrides: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "timeout": _LITELLM_TIMEOUT,
        }
        if self.api_base:
            kwargs["api_base"] = self.api_base
        if self.api_key:
            kwargs["api_key"] = self.api_key
        kwargs.update(overrides)
        return kwargs

    @staticmethod
    def _extract_litellm_usage(usage_obj: Any) -> dict[str, int]:
        """提取 LiteLLM 统一 usage，按需附加缓存键。"""
        if not usage_obj:
            return {"input_tokens": 0, "output_tokens": 0}
        in_tok = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        details = getattr(usage_obj, "prompt_tokens_details", None)
        if isinstance(details, dict):
            cached = int(details.get("cached_tokens", 0) or 0)
            cache_write = int(details.get("cache_write_tokens", 0) or 0)
        else:
            cached = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
            cache_write = int(getattr(details, "cache_write_tokens", 0) or 0) if details is not None else 0
        if cached <= 0:
            cached = int(
                getattr(usage_obj, "prompt_cache_hit_tokens", 0)
                or getattr(usage_obj, "cache_read_input_tokens", 0)
                or 0
            )
        if cache_write <= 0:
            cache_write = int(getattr(usage_obj, "cache_creation_input_tokens", 0) or 0)
        result: dict[str, int] = {"input_tokens": in_tok, "output_tokens": out_tok}
        if cached > 0:
            result["cached_tokens"] = cached
        if cache_write > 0:
            result["cache_creation_tokens"] = cache_write
        return result

    async def stream_chat(
        self, system_prompt: str, user_message: str, images: list[dict] | None = None
    ) -> AsyncIterator[str]:
        self._reset_task_usage()
        try:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _build_litellm_user_content(user_message, images)},
            ]

            response = await self._litellm.acompletion(
                **self._completion_kwargs(messages=messages, stream=True)
            )

            marked_healthy = False
            async for chunk in response:
                if hasattr(chunk, "usage") and chunk.usage:
                    self._record_task_usage(self._extract_litellm_usage(chunk.usage))
                delta = chunk.choices[0].delta if chunk.choices else None
                if delta and delta.content:
                    if not marked_healthy:
                        self.mark_healthy()
                        marked_healthy = True
                    yield delta.content
        except (
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.RateLimitError,
            openai.APIError,
        ) as e:
            self.mark_unhealthy(e)
            raise
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as e:
            self.mark_unhealthy(e)
            raise
        except Exception as e:  # Catch-all: litellm may raise provider-specific errors
            self.mark_unhealthy(e)
            raise

    async def chat(
        self,
        system_prompt: str,
        user_message: str,
        images: list[dict] | None = None,
        *,
        temperature: float | None = None,
    ) -> tuple[str, dict]:
        try:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _build_litellm_user_content(user_message, images)},
            ]
            extra_kwargs = {"temperature": temperature} if temperature is not None else {}
            response = await self._litellm.acompletion(
                **self._completion_kwargs(messages=messages, **extra_kwargs)
            )

            self.mark_healthy()
            usage = self._extract_litellm_usage(getattr(response, "usage", None))
            self._record_task_usage(usage)
            return response.choices[0].message.content or "", usage
        except (
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.RateLimitError,
            openai.APIError,
        ) as e:
            self.mark_unhealthy(e)
            raise
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as e:
            self.mark_unhealthy(e)
            raise
        except Exception as e:  # Catch-all: litellm may raise provider-specific errors
            self.mark_unhealthy(e)
            raise

    async def extract(self, system_prompt: str, user_message: str) -> tuple[str, dict]:
        return await self.chat(system_prompt, user_message)

    async def chat_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
    ) -> tuple[str, list[dict], dict]:
        """Chat with function calling via litellm."""
        try:
            response = await self._litellm.acompletion(
                **self._completion_kwargs(
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                )
            )

            self.mark_healthy()
            msg = response.choices[0].message
            text = msg.content or ""
            tool_calls: list[dict[str, Any]] = []

            if msg.tool_calls:
                for tc in msg.tool_calls:
                    try:
                        args = json.loads(tc.function.arguments)
                    except (json.JSONDecodeError, TypeError):
                        args = {"raw": tc.function.arguments}
                    tool_calls.append(
                        {
                            "id": tc.id,
                            "name": tc.function.name,
                            "arguments": args,
                        }
                    )

            usage = self._extract_litellm_usage(getattr(response, "usage", None))
            self._record_task_usage(usage)
            return text, tool_calls, usage
        except (
            openai.APIConnectionError,
            openai.APITimeoutError,
            openai.RateLimitError,
            openai.APIError,
        ) as e:
            self.mark_unhealthy(e)
            raise
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as e:
            self.mark_unhealthy(e)
            raise
        except Exception as e:  # Catch-all: litellm may raise provider-specific errors
            self.mark_unhealthy(e)
            raise
