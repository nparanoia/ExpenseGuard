"""共用 HTTP 中间件与分页工具（限流、安全响应头、TraceID 透传与 Prometheus 指标）。"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Protocol, TypeVar

from backend.shared.metrics import (
    METRICS,
    new_trace_id,
    normalize_route,
    reset_trace_id,
    sanitize_trace_id,
    set_trace_id,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

_BASE_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)


class RateLimitBackend(Protocol):
    """滑动窗口限流后端协议。"""

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """返回 (是否放行, 需等待秒数 retry_after)。"""
        ...


class MemoryRateLimitBackend:
    """单机内存滑动窗口实现（默认，零外部依赖）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0


_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local cutoff_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local window_sec = tonumber(ARGV[4])
local member = ARGV[5]

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = window_sec
    if oldest and oldest[2] then
        local elapsed_sec = math.floor((now_ms - tonumber(oldest[2])) / 1000)
        retry_after = math.max(1, window_sec - elapsed_sec)
    end
    return {0, retry_after}
end
redis.call('ZADD', key, now_ms, member)
redis.call('EXPIRE', key, window_sec + 2)
return {1, 0}
"""


class RedisRateLimitBackend:
    """Redis 分布式原子 Lua 滑动窗口限流（多实例网关共享计数；Redis 异常时 fail-open 放行并告警）。"""

    def __init__(self, redis_url: str, *, key_prefix: str = "eg:rl:", client=None) -> None:
        if client is not None:
            self._client = client
        else:
            try:
                import redis  # type: ignore[import-not-found,import-untyped]
            except ImportError as exc:
                raise RuntimeError("启用 REDIS_URL 限流需要安装 redis 包") from exc
            self._client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.5, socket_timeout=1.5)
        self.key_prefix = key_prefix

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        cutoff_ms = now_ms - window_seconds * 1000
        full_key = f"{self.key_prefix}{key}"
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        try:
            res = self._client.eval(
                _SLIDING_WINDOW_LUA,
                1,
                full_key,
                now_ms,
                cutoff_ms,
                limit,
                window_seconds,
                member,
            )
            allowed = int(res[0]) == 1
            retry_after = int(res[1]) if len(res) > 1 else window_seconds
            return (True, 0) if allowed else (False, max(1, retry_after))
        except Exception as exc:
            logger.warning("redis rate limiter degraded (fail-open): %s", exc)
            return True, 0


def paginate(items: list[T], limit: int = 100, offset: int = 0) -> tuple[list[T], int]:
    """按 limit/offset 切片并返回 (当前页, 总条数)。"""
    total = len(items)
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))
    return items[clamped_offset : clamped_offset + clamped_limit], total


class SecurityHeadersMiddleware:
    """为所有响应注入基础安全响应头；/api/* 默认禁止缓存。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")

        async def send_with_headers(message) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {name.lower() for name, _val in headers}
                for name, val in _BASE_SECURITY_HEADERS:
                    if name not in existing:
                        headers.append((name, val))
                if path.startswith("/api/") and b"cache-control" not in existing:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimitMiddleware:
    """按客户端 IP + 路由的滑动窗口限流中间件（limit<=0 时关闭，支持切换 Redis）。"""

    def __init__(
        self,
        app,
        *,
        limit: int = 60,
        window_seconds: int = 60,
        protected_routes: set[tuple[str, str]] | None = None,
        backend: RateLimitBackend | None = None,
        redis_url: str = "",
    ) -> None:
        self.app = app
        self.limit = int(limit)
        self.window_seconds = max(1, int(window_seconds))
        self.protected_routes = protected_routes or set()
        if backend is not None:
            self._backend: RateLimitBackend = backend
        elif (redis_url or "").strip():
            self._backend = RedisRateLimitBackend(redis_url.strip())
        else:
            self._backend = MemoryRateLimitBackend()

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or self.limit <= 0:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")
        if (method, path) not in self.protected_routes:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_ip = str(client[0]) if isinstance(client, (tuple, list)) and client else "unknown"
        key = f"{client_ip}:{method}:{path}"

        allowed, retry_after = self._backend.check_and_hit(key, self.limit, self.window_seconds)
        if not allowed:
            body = json.dumps({"detail": "请求过于频繁，请稍后再试"}, ensure_ascii=False).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 429,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"retry-after", str(max(1, retry_after)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


class ObservabilityMiddleware:
    """注入/透传 X-Trace-Id 并记录标准化路由维度的 Prometheus 请求指标。"""

    def __init__(self, app, *, service_name: str) -> None:
        self.app = app
        self.service_name = service_name

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        incoming = ""
        for raw_name, raw_val in scope.get("headers") or ():
            if raw_name.lower() == b"x-trace-id":
                incoming = raw_val.decode("latin-1", errors="ignore")
                break
        trace_id = sanitize_trace_id(incoming) or new_trace_id()
        token = set_trace_id(trace_id)

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        route = normalize_route(path)
        status_code = 500
        t0 = time.perf_counter()

        async def send_with_trace(message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status") or 200)
                headers = list(message.get("headers") or [])
                if all(name.lower() != b"x-trace-id" for name, _ in headers):
                    headers.append((b"x-trace-id", trace_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            elapsed = max(0.0, time.perf_counter() - t0)
            reset_trace_id(token)
            if path != "/metrics":
                METRICS.inc_counter(
                    "http_requests_total",
                    labels={
                        "service": self.service_name,
                        "method": method,
                        "route": route,
                        "status": str(status_code),
                    },
                    help_text="Total HTTP requests processed by service and normalized route",
                )
                METRICS.observe_histogram(
                    "http_request_duration_seconds",
                    elapsed,
                    labels={
                        "service": self.service_name,
                        "method": method,
                        "route": route,
                    },
                    help_text="HTTP request latency distribution in seconds",
                )
