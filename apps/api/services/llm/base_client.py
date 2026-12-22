"""Abstract base class for LLM clients.

Combines the CircuitBreakerMixin with the abstract LLM interface.
All provider clients inherit from LLMClient.
"""

from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import AsyncIterator

from services.llm.circuit_breaker import CircuitBreakerMixin

# 每协程隔离的最近一次调用 usage，避免多用户共享单例客户端时 self._last_usage 并发串账
_task_last_usage: ContextVar[dict | None] = ContextVar("opentutor_llm_task_last_usage", default=None)


class LLMClient(CircuitBreakerMixin, ABC):
    """Base LLM client (openakita LLMProvider pattern).

    Token tracking (OpenClaw SessionEntry pattern):
    - chat() and extract() return tuple[str, dict] with usage info
    - stream_chat() stores usage in per-task ContextVar + _last_usage, accessible via get_last_usage()
    """

    provider_name: str = "base"

    def __init__(self):
        super().__init__()
        self._last_usage: dict = {}

    def _reset_task_usage(self) -> None:
        """在单次流式调用入口清零当前协程 usage，避免流中断或无 usage 返回时误读陈旧计数。"""
        _task_last_usage.set({})

    def _record_task_usage(self, usage: dict) -> None:
        """同时写入每协程 ContextVar（并发安全）与实例属性（兼容既有单测）。"""
        snapshot = dict(usage)
        self._last_usage = snapshot
        _task_last_usage.set(snapshot)

    def get_call_usage(self) -> dict:
        """读取当前协程最近一次调用的 usage（仅读 ContextVar，避免跨协程串账）。"""
        task_usage = _task_last_usage.get()
        return dict(task_usage) if isinstance(task_usage, dict) else {}

    def get_last_usage(self) -> dict:
        """Get token usage from the last API call (prefers per-task ContextVar)."""
        task_usage = _task_last_usage.get()
        if task_usage is not None:
            return dict(task_usage)
        return self._last_usage

    @abstractmethod
    async def stream_chat(self, system_prompt: str, user_message: str, images: list[dict] | None = None) -> AsyncIterator[str]:
        """Stream chat response chunks. Token usage stored in _last_usage.

        images: optional list of {"data": base64_str, "media_type": "image/png"|...}
        """
        ...

    @abstractmethod
    async def chat(
        self,
        system_prompt: str,
        user_message: str,
        images: list[dict] | None = None,
        *,
        temperature: float | None = None,
    ) -> tuple[str, dict]:
        """Non-streaming chat response. Returns (content, usage_dict).

        images: optional list of {"data": base64_str, "media_type": "image/png"|...}
        """
        ...

    @abstractmethod
    async def extract(self, system_prompt: str, user_message: str) -> tuple[str, dict]:
        """Lightweight extraction call. Returns (content, usage_dict)."""
        ...
