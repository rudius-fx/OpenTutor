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

        self._healthy = False
        self._consecutive_failures += 1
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

    def reset_circuit_breaker(self):
        """显式重置熔断器并清空历史诊断，用于用户处理异常后立即续跑。"""
        self.mark_healthy()
        self.last_error_detail = None
        self.last_error_category = None
        self.last_status_code = None

    async def ping(self) -> bool:
        """Active liveness check. Override for providers that need probing."""
        return self.is_healthy
