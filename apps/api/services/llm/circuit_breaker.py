"""Circuit breaker and progressive cooldown for LLM providers.

Implements:
- Progressive cooldown (openakita pattern): increasing backoff on failures
- Circuit breaker (circuitbreaker pattern): auto-open after N failures,
  auto-reset after timeout
"""

import time
import logging

logger = logging.getLogger(__name__)

# Progressive cooldown steps (borrowed from openakita)
COOLDOWN_STEPS = [5, 10, 20, 60]

# Circuit breaker thresholds
CIRCUIT_OPEN_THRESHOLD = 3  # failures before opening circuit
CIRCUIT_RESET_TIMEOUT = 120  # seconds before trying again
# 高并发下 429 限流突发合并窗口：2 秒内多个在途并发同时触发 429 只计 1 步，且前 2 窗口不置全局冷却
_TRANSIENT_CATEGORIES = frozenset({"rate_limit"})
_TRANSIENT_BURST_WINDOW_SECONDS = 2.0


class CircuitBreakerMixin:
    """Health tracking mixin for LLM clients.

    Provides progressive cooldown + circuit breaker logic.
    Mix into any LLMClient subclass.
    """

    provider_name: str = "base"

    def __init__(self):
        self._healthy = True
        self._cooldown_until: float = 0
        self._consecutive_failures: int = 0
        self._circuit_open: bool = False
        self._circuit_open_time: float = 0
        self._last_transient_failure_mono: float | None = None
        self.last_error_detail: str | None = None  # User-facing diagnostic of the last failure
        self.last_error_category: str | None = None
        self.last_status_code: int | None = None

    @property
    def is_healthy(self) -> bool:
        # Circuit breaker: auto-reset after timeout
        if self._circuit_open:
            if time.time() - self._circuit_open_time >= CIRCUIT_RESET_TIMEOUT:
                self._circuit_open = False
                self._healthy = True
                self._consecutive_failures = 0
                self._last_transient_failure_mono = None
                logger.info("Circuit breaker reset for %s", type(self).__name__)
            else:
                return False

        if self._cooldown_until > 0 and time.time() >= self._cooldown_until:
            self._healthy = True
            self._cooldown_until = 0
        return self._healthy

    def mark_unhealthy(self, error: BaseException | str, *, status_code: int | None = None):
        """Progressive cooldown + circuit breaker (openakita + circuitbreaker pattern)."""
        from services.llm.errors import classify_llm_error, describe_llm_error

        resolved_status: int | None = status_code
        if resolved_status is None and isinstance(error, BaseException):
            raw_code = getattr(error, "status_code", None)
            if raw_code is None:
                raw_code = getattr(getattr(error, "response", None), "status_code", None)
            if isinstance(raw_code, int):
                resolved_status = raw_code

        # Every provider failure funnels through here — record an actionable
        # diagnostic so "all providers unhealthy" errors can say *why*.
        endpoint = (
            getattr(self, "base_url", None)
            or getattr(self, "api_base", None)
            or getattr(getattr(self, "client", None), "base_url", None)
        )
        self.last_error_detail = describe_llm_error(
            error,
            provider=self.provider_name,
            base_url=str(endpoint) if endpoint is not None else None,
            model=getattr(self, "model", None),
        )
        # Public diagnostics retain useful configured names. Logs must not
        # include those user-controlled strings or allow forged log lines.
        category = classify_llm_error(error)
        if category == "unknown" and resolved_status == 402:
            category = "quota_exhausted"
        elif category == "unknown" and resolved_status in (401, 403):
            category = "auth"
        elif category == "unknown" and resolved_status == 429:
            category = "rate_limit"
        self.last_error_category = category
        self.last_status_code = resolved_status

        status_suffix = f", status_code: {resolved_status}" if resolved_status is not None else ""

        if category in _TRANSIENT_CATEGORIES:
            # 高并发突发 429 合并计数：2s 窗口内最多计 1 步；未达熔断阈值前保持 _healthy 原值不动，
            # 避免单次偶发 429 置 5s 全局冷却误杀同波并发请求，也不误把已处于硬故障冷却的实例标回健康。
            now_mono = time.monotonic()
            if (
                self._last_transient_failure_mono is None
                or (now_mono - self._last_transient_failure_mono) >= _TRANSIENT_BURST_WINDOW_SECONDS
            ):
                self._consecutive_failures += 1
                self._last_transient_failure_mono = now_mono
            if self._consecutive_failures >= CIRCUIT_OPEN_THRESHOLD:
                self._healthy = False
                self._circuit_open = True
                self._circuit_open_time = time.time()
                logger.error(
                    "Circuit OPEN for %s after %d failures (category: %s%s)",
                    type(self).__name__, self._consecutive_failures, category, status_suffix,
                )
                return
            logger.warning(
                "LLM %s transient failure (category: %s%s, burst_count=%d/%d)",
                type(self).__name__,
                category,
                status_suffix,
                self._consecutive_failures,
                CIRCUIT_OPEN_THRESHOLD,
            )
            return

        self._healthy = False
        self._consecutive_failures += 1

        # Circuit breaker: open after threshold
        if self._consecutive_failures >= CIRCUIT_OPEN_THRESHOLD:
            self._circuit_open = True
            self._circuit_open_time = time.time()
            logger.error(
                "Circuit OPEN for %s after %d failures (category: %s%s)",
                type(self).__name__, self._consecutive_failures, category, status_suffix,
            )
            return

        idx = min(self._consecutive_failures - 1, len(COOLDOWN_STEPS) - 1)
        cooldown = COOLDOWN_STEPS[idx]
        self._cooldown_until = time.time() + cooldown
        logger.warning(
            "LLM %s unhealthy (category: %s%s), cooldown %ss",
            type(self).__name__, category, status_suffix, cooldown,
        )

    def mark_healthy(self):
        self._healthy = True
        self._consecutive_failures = 0
        self._cooldown_until = 0
        self._circuit_open = False
        self._last_transient_failure_mono = None

    def reset_circuit_breaker(self):
        """显式重置熔断器并清空历史诊断，用于用户处理异常后立即续跑。"""
        self.mark_healthy()
        self.last_error_detail = None
        self.last_error_category = None
        self.last_status_code = None

    async def ping(self) -> bool:
        """Active liveness check. Override for providers that need probing."""
        return self.is_healthy
