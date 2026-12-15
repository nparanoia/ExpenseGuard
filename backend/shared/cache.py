"""Cache-Aside 缓存抽象（单机 LRU+TTL 与 Redis 双模式）及 Singleflight 防击穿保护。"""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Protocol, TypeVar

from backend.shared.metrics import METRICS

logger = logging.getLogger("expenseguard.cache")
T = TypeVar("T")
_NULL_SENTINEL_KEY = "__eg_cache_null__"


class CacheBackend(Protocol):
    """统一缓存后端协议。"""

    backend_name: str

    def get_json(self, key: str) -> Any | None: ...

    def set_json(self, key: str, value: Any, ttl_seconds: int) -> None: ...

    def delete(self, key: str) -> None: ...

    def delete_prefix(self, prefix: str) -> int: ...

    def size(self) -> int: ...


class MemoryCacheBackend:
    """线程安全的单机内存缓存（OrderedDict LRU 淘汰 + monotonic TTL）。"""

    backend_name = "memory"

    def __init__(self, max_entries: int = 512) -> None:
        self.max_entries = max(16, int(max_entries))
        self._lock = threading.RLock()
        self._store: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def get_json(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, payload = entry
            if expires_at <= now:
                self._store.pop(key, None)
                return None
            self._store.move_to_end(key)
            return json.loads(payload)

    def set_json(self, key: str, value: Any, ttl_seconds: int) -> None:
        ttl = max(1, int(ttl_seconds))
        expires_at = time.monotonic() + ttl
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            self._store[key] = (expires_at, payload)
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        with self._lock:
            keys = [k for k in self._store if k.startswith(prefix)]
            for k in keys:
                self._store.pop(k, None)
            return len(keys)

    def size(self) -> int:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, (exp, _) in self._store.items() if exp <= now]
            for k in expired:
                self._store.pop(k, None)
            return len(self._store)


class RedisCacheBackend:
    """Redis 分布式缓存后端；Redis 异常时 fail-open 降级为直查 DB 并告警。"""

    backend_name = "redis"

    def __init__(self, redis_url: str, *, key_prefix: str = "eg:cache:") -> None:
        try:
            import redis  # type: ignore[import-not-found,import-untyped]
        except ImportError as exc:
            raise RuntimeError("启用 REDIS_URL 缓存需要安装 redis 包") from exc
        self._client = redis.Redis.from_url(redis_url, socket_connect_timeout=1.5, socket_timeout=1.5)
        self.key_prefix = key_prefix

    def get_json(self, key: str) -> Any | None:
        full_key = f"{self.key_prefix}{key}"
        try:
            raw = self._client.get(full_key)
            if raw is None:
                return None
            text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            return json.loads(text)
        except Exception as exc:
            logger.warning("redis cache get degraded (fail-open): %s", exc)
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: int) -> None:
        full_key = f"{self.key_prefix}{key}"
        try:
            payload = json.dumps(value, ensure_ascii=False)
            self._client.setex(full_key, max(1, int(ttl_seconds)), payload)
        except Exception as exc:
            logger.warning("redis cache set degraded: %s", exc)

    def delete(self, key: str) -> None:
        full_key = f"{self.key_prefix}{key}"
        try:
            self._client.delete(full_key)
        except Exception as exc:
            logger.warning("redis cache delete degraded: %s", exc)

    def delete_prefix(self, prefix: str) -> int:
        pattern = f"{self.key_prefix}{prefix}*"
        try:
            keys = list(self._client.scan_iter(match=pattern, count=200))
            if not keys:
                return 0
            return int(self._client.delete(*keys))
        except Exception as exc:
            logger.warning("redis cache delete_prefix degraded: %s", exc)
            return 0

    def size(self) -> int:
        try:
            return int(sum(1 for _ in self._client.scan_iter(match=f"{self.key_prefix}*", count=200)))
        except Exception:
            return 0


class CacheClient:
    """带单 key Singleflight 防击穿锁与 Prometheus 指标统计的 Cache-Aside 客户端。"""

    def __init__(self, backend: CacheBackend, *, name: str = "default") -> None:
        self.backend = backend
        self.name = name
        self._stats_lock = threading.Lock()
        self._meta_lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self.hits = 0
        self.null_hits = 0
        self.misses = 0
        self.sets = 0
        self.invalidations = 0
        self.singleflight_waits = 0

    def _lock_for(self, key: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def _inc_stat(self, field: str, delta: int = 1) -> None:
        with self._stats_lock:
            setattr(self, field, getattr(self, field) + delta)

    def _unwrap(self, raw: Any) -> tuple[bool, Any]:
        if raw is None:
            return False, None
        if isinstance(raw, dict) and raw.get(_NULL_SENTINEL_KEY) is True:
            self._inc_stat("null_hits")
            return True, None
        return True, raw

    def get_or_load(
        self,
        key: str,
        ttl_seconds: int,
        loader: Callable[[], T],
        *,
        clone: bool = True,
        cache_none: bool = False,
        null_ttl_seconds: int = 15,
    ) -> T:
        found, cached = self._unwrap(self.backend.get_json(key))
        if found:
            self._inc_stat("hits")
            METRICS.inc_counter(
                "cache_events_total",
                labels={"cache": self.name, "result": "hit"},
                help_text="Total cache lookup and invalidation events",
            )
            return copy.deepcopy(cached) if (clone and cached is not None) else cached

        key_lock = self._lock_for(key)
        with key_lock:
            found_again, cached_again = self._unwrap(self.backend.get_json(key))
            if found_again:
                self._inc_stat("hits")
                self._inc_stat("singleflight_waits")
                METRICS.inc_counter(
                    "cache_events_total",
                    labels={"cache": self.name, "result": "hit"},
                    help_text="Total cache lookup and invalidation events",
                )
                return copy.deepcopy(cached_again) if (clone and cached_again is not None) else cached_again

            self._inc_stat("misses")
            METRICS.inc_counter(
                "cache_events_total",
                labels={"cache": self.name, "result": "miss"},
                help_text="Total cache lookup and invalidation events",
            )
            value = loader()
            if value is None and cache_none:
                self.backend.set_json(key, {_NULL_SENTINEL_KEY: True}, max(1, int(null_ttl_seconds)))
                self._inc_stat("sets")
            elif value is not None:
                self.backend.set_json(key, value, ttl_seconds)
                self._inc_stat("sets")
            METRICS.set_gauge(
                "cache_entries",
                float(self.backend.size()),
                labels={"cache": self.name, "backend": self.backend.backend_name},
                help_text="Current active entries stored in cache",
            )
            return copy.deepcopy(value) if (clone and value is not None) else value

    def delete(self, key: str) -> None:
        self.backend.delete(key)
        self._inc_stat("invalidations")
        METRICS.inc_counter(
            "cache_events_total",
            labels={"cache": self.name, "result": "invalidate"},
            help_text="Total cache lookup and invalidation events",
        )
        METRICS.set_gauge(
            "cache_entries",
            float(self.backend.size()),
            labels={"cache": self.name, "backend": self.backend.backend_name},
            help_text="Current active entries stored in cache",
        )

    def delete_prefix(self, prefix: str) -> int:
        removed = self.backend.delete_prefix(prefix)
        self._inc_stat("invalidations")
        METRICS.inc_counter(
            "cache_events_total",
            labels={"cache": self.name, "result": "invalidate"},
            help_text="Total cache lookup and invalidation events",
        )
        METRICS.set_gauge(
            "cache_entries",
            float(self.backend.size()),
            labels={"cache": self.name, "backend": self.backend.backend_name},
            help_text="Current active entries stored in cache",
        )
        return removed

    def stats(self) -> dict[str, Any]:
        with self._stats_lock:
            return {
                "backend": self.backend.backend_name,
                "hits": self.hits,
                "null_hits": self.null_hits,
                "misses": self.misses,
                "sets": self.sets,
                "invalidations": self.invalidations,
                "singleflight_waits": self.singleflight_waits,
                "entries": self.backend.size(),
            }


def build_cache(redis_url: str = "", *, name: str = "default", max_entries: int = 512) -> CacheClient:
    """按环境变量创建内存或 Redis 缓存客户端。"""
    clean_url = (redis_url or "").strip()
    if clean_url:
        return CacheClient(RedisCacheBackend(clean_url), name=name)
    return CacheClient(MemoryCacheBackend(max_entries=max_entries), name=name)
