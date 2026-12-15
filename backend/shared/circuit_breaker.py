"""三态熔断器（Closed -> Open -> Half-Open），用于外部大模型与数据源快速失败降级。"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable, TypeVar

from backend.shared.metrics import METRICS

T = TypeVar("T")

_STATE_GAUGE = {"closed": 0.0, "half_open": 1.0, "open": 2.0}


class CircuitOpenError(RuntimeError):
    """熔断器处于 Open 或 Half-Open 探针已满时抛出，触发 0ms 快速降级。"""

    def __init__(self, breaker_name: str, retry_after_seconds: float) -> None:
        self.breaker_name = breaker_name
        self.retry_after_seconds = max(0.0, float(retry_after_seconds))
        super().__init__(
            f"circuit breaker '{breaker_name}' is open (retry after {self.retry_after_seconds:.1f}s)"
        )


class CircuitBreaker:
    """线程安全的三态熔断器。"""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 3,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout = max(0.1, float(recovery_timeout))
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self._clock = clock
        self._lock = threading.Lock()
        self._state: str = "closed"
        self._failure_count: int = 0
        self._opened_at: float = 0.0
        self._half_open_inflight: int = 0
        self._trips: int = 0
        self._rejected: int = 0
        self._successes: int = 0
        self._failures: int = 0
        self._publish_gauge()

    def _publish_gauge(self) -> None:
        METRICS.set_gauge(
            "circuit_breaker_state",
            _STATE_GAUGE.get(self._state, 0.0),
            labels={"name": self.name},
            help_text="Circuit breaker state (0=closed, 1=half_open, 2=open)",
        )

    def _refresh_state_locked(self) -> str:
        if self._state == "open":
            elapsed = self._clock() - self._opened_at
            if elapsed >= self.recovery_timeout:
                self._state = "half_open"
                self._half_open_inflight = 0
                self._publish_gauge()
        return self._state

    @property
    def state(self) -> str:
        with self._lock:
            return self._refresh_state_locked()

    def allow_request(self) -> None:
        with self._lock:
            state = self._refresh_state_locked()
            if state == "open":
                remaining = max(0.0, self.recovery_timeout - (self._clock() - self._opened_at))
                self._rejected += 1
                raise CircuitOpenError(self.name, remaining)
            if state == "half_open":
                if self._half_open_inflight >= self.half_open_max_calls:
                    self._rejected += 1
                    raise CircuitOpenError(self.name, 1.0)
                self._half_open_inflight += 1

    def record_success(self) -> None:
        with self._lock:
            self._successes += 1
            self._failure_count = 0
            self._half_open_inflight = 0
            if self._state != "closed":
                self._state = "closed"
            self._publish_gauge()

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            self._failure_count += 1
            if self._state == "half_open":
                self._half_open_inflight = max(0, self._half_open_inflight - 1)
                self._state = "open"
                self._opened_at = self._clock()
                self._trips += 1
            elif self._failure_count >= self.failure_threshold:
                if self._state != "open":
                    self._trips += 1
                self._state = "open"
                self._opened_at = self._clock()
            self._publish_gauge()

    def call(self, fn: Callable[..., T], *args, **kwargs) -> T:
        self.allow_request()
        try:
            result = fn(*args, **kwargs)
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            state = self._refresh_state_locked()
            return {
                "name": self.name,
                "state": state,
                "failure_count": self._failure_count,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout": self.recovery_timeout,
                "trips": self._trips,
                "rejected": self._rejected,
                "successes": self._successes,
                "failures": self._failures,
            }

    def reset(self) -> None:
        with self._lock:
            self._state = "closed"
            self._failure_count = 0
            self._opened_at = 0.0
            self._half_open_inflight = 0
            self._trips = 0
            self._rejected = 0
            self._successes = 0
            self._failures = 0
            self._publish_gauge()


_REGISTRY_LOCK = threading.Lock()
_BREAKERS: dict[str, CircuitBreaker] = {}


def get_breaker(
    name: str,
    *,
    failure_threshold: int | None = None,
    recovery_timeout: float | None = None,
) -> CircuitBreaker:
    """获取或初始化全局命名熔断器实例。"""
    with _REGISTRY_LOCK:
        existing = _BREAKERS.get(name)
        if existing is not None:
            return existing
        breaker = CircuitBreaker(
            name,
            failure_threshold=failure_threshold if failure_threshold is not None else 3,
            recovery_timeout=recovery_timeout if recovery_timeout is not None else 30.0,
        )
        _BREAKERS[name] = breaker
        return breaker


def all_breaker_snapshots() -> dict[str, dict[str, object]]:
    with _REGISTRY_LOCK:
        items = list(_BREAKERS.items())
    return {name: breaker.snapshot() for name, breaker in items}


def llm_circuit_breaker() -> CircuitBreaker:
    """获取 DeepSeek 大模型调用专用熔断器（可通过环境变量调参）。"""
    threshold = int(os.environ.get("LLM_CB_FAILURE_THRESHOLD", "3"))
    recovery = float(os.environ.get("LLM_CB_RECOVERY_SECONDS", "30"))
    return get_breaker("deepseek_llm", failure_threshold=threshold, recovery_timeout=recovery)
