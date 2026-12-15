"""线程安全的实时 Agent 事件总线（支持进程内内存与分布式 Redis Pub/Sub 双模式 + SSE 断点重放）。"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from backend.enterprise.observability import utcnow_iso
from backend.shared.redact import redact_obj

logger = logging.getLogger("expenseguard.event_bus")


@dataclass
class _ClaimChannel:
    events: deque[dict] = field(default_factory=lambda: deque(maxlen=60))
    seq: int = 0
    updated_at: float = field(default_factory=time.monotonic)
    subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = field(default_factory=list)


def _safe_put(queue: asyncio.Queue, item: dict) -> None:
    try:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(item)
    except Exception:
        pass


def format_sse(event_type: str, data: dict, event_id: int | None = None) -> str:
    """将事件序列化为标准 Server-Sent Events 报文块。"""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_type}")
    payload = json.dumps(redact_obj(data), ensure_ascii=False)
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


class ClaimEventBus:
    """跨线程/跨进程实时事件总线：支持单机内存直推与多副本 Redis Pub/Sub + 历史重放。"""

    def __init__(self, *, ttl_seconds: float = 600.0) -> None:
        self._ttl = float(ttl_seconds)
        self._lock = threading.Lock()
        self._channels: dict[str, _ClaimChannel] = {}
        self._redis: Any = None
        self._redis_prefix: str = "eg:sse:"

    @property
    def backend_name(self) -> str:
        return "redis" if self._redis is not None else "memory"

    def configure_redis(
        self,
        redis_url: str = "",
        *,
        client: Any = None,
        key_prefix: str = "eg:sse:",
    ) -> bool:
        """按 Redis URL 或注入客户端开启分布式 Pub/Sub SSE；异常时 fail-open 回退进程内总线。"""
        self._redis_prefix = key_prefix
        if client is not None:
            self._redis = client
            return True
        clean = (redis_url or "").strip()
        if not clean:
            self._redis = None
            return False
        try:
            import redis  # type: ignore[import-not-found,import-untyped]

            self._redis = redis.Redis.from_url(clean, socket_connect_timeout=1.5, socket_timeout=1.5)
            return True
        except Exception as exc:
            logger.warning("redis event bus disabled (fallback to memory): %s", exc)
            self._redis = None
            return False

    def _prune_locked(self, now: float) -> None:
        expired = [
            cid
            for cid, ch in self._channels.items()
            if not ch.subscribers and (now - ch.updated_at) > self._ttl
        ]
        for cid in expired:
            self._channels.pop(cid, None)

    def _publish_local(self, cid: str, event_type: str, safe_data: dict, *, fixed_seq: int | None = None) -> dict:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            ch = self._channels.setdefault(cid, _ClaimChannel())
            ch.seq = fixed_seq if fixed_seq is not None else (ch.seq + 1)
            ch.updated_at = now
            event = {
                "seq": ch.seq,
                "event": event_type,
                "timestamp": utcnow_iso(),
                "data": safe_data,
            }
            ch.events.append(event)
            subs = list(ch.subscribers)

        for loop, queue in subs:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(_safe_put, queue, event)
            except RuntimeError:
                pass
        return event

    def publish(self, claim_id: str, event_type: str, data: dict | None = None) -> dict | None:
        cid = (claim_id or "").strip()
        if not cid:
            return None
        redacted = redact_obj(data or {})
        safe_data: dict = redacted if isinstance(redacted, dict) else {}
        if self._redis is not None:
            ttl_sec = max(60, int(self._ttl))
            seq_key = f"{self._redis_prefix}seq:{cid}"
            hist_key = f"{self._redis_prefix}hist:{cid}"
            ch_key = f"{self._redis_prefix}ch:{cid}"
            try:
                seq = int(self._redis.incr(seq_key))
                self._redis.expire(seq_key, ttl_sec)
                event = {
                    "seq": seq,
                    "event": event_type,
                    "timestamp": utcnow_iso(),
                    "data": safe_data,
                }
                raw = json.dumps(event, ensure_ascii=False)
                self._redis.rpush(hist_key, raw)
                self._redis.ltrim(hist_key, -60, -1)
                self._redis.expire(hist_key, ttl_sec)
                self._redis.publish(ch_key, raw)
                self._publish_local(cid, event_type, safe_data, fixed_seq=seq)
                return event
            except Exception as exc:
                logger.warning("redis event publish degraded to local: %s", exc)
        return self._publish_local(cid, event_type, safe_data)

    def history(self, claim_id: str) -> list[dict]:
        cid = (claim_id or "").strip()
        if not cid:
            return []
        if self._redis is not None:
            hist_key = f"{self._redis_prefix}hist:{cid}"
            try:
                rows = self._redis.lrange(hist_key, 0, -1)
                parsed: list[dict] = []
                for raw in rows or []:
                    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    obj = json.loads(text)
                    if isinstance(obj, dict):
                        parsed.append(obj)
                if parsed:
                    return parsed
            except Exception as exc:
                logger.warning("redis event history degraded to local: %s", exc)
        with self._lock:
            ch = self._channels.get(cid)
            return list(ch.events) if ch is not None else []

    def clear(self, claim_id: str) -> None:
        cid = (claim_id or "").strip()
        if not cid:
            return
        with self._lock:
            self._channels.pop(cid, None)
        if self._redis is not None:
            try:
                self._redis.delete(f"{self._redis_prefix}seq:{cid}", f"{self._redis_prefix}hist:{cid}")
            except Exception:
                pass

    def reset(self) -> None:
        with self._lock:
            self._channels.clear()

    @asynccontextmanager
    async def subscribe(self, claim_id: str):
        cid = (claim_id or "").strip()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)

        if self._redis is not None:
            ch_key = f"{self._redis_prefix}ch:{cid}"
            pubsub = None
            stop_flag = threading.Event()
            reader_thread: threading.Thread | None = None
            try:
                pubsub = self._redis.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(ch_key)
                replay = self.history(cid)

                def _pump() -> None:
                    while not stop_flag.is_set():
                        try:
                            msg = pubsub.get_message(timeout=0.15)
                        except Exception:
                            break
                        if not msg or msg.get("type") != "message":
                            continue
                        raw = msg.get("data")
                        try:
                            text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                            evt = json.loads(text)
                        except Exception:
                            continue
                        if isinstance(evt, dict) and not loop.is_closed():
                            try:
                                loop.call_soon_threadsafe(_safe_put, queue, evt)
                            except RuntimeError:
                                break

                reader_thread = threading.Thread(target=_pump, name=f"sse-redis-{cid[:8]}", daemon=True)
                reader_thread.start()
                yield replay, queue
                return
            except Exception as exc:
                logger.warning("redis pubsub subscribe degraded to local: %s", exc)
            finally:
                stop_flag.set()
                if reader_thread is not None:
                    reader_thread.join(timeout=1.0)
                if pubsub is not None:
                    try:
                        pubsub.unsubscribe(ch_key)
                    except Exception:
                        pass
                    try:
                        pubsub.close()
                    except Exception:
                        pass

        entry = (loop, queue)
        with self._lock:
            ch = self._channels.setdefault(cid, _ClaimChannel())
            ch.updated_at = time.monotonic()
            replay = list(ch.events)
            ch.subscribers.append(entry)
        try:
            yield replay, queue
        finally:
            with self._lock:
                ch_cur = self._channels.get(cid)
                if ch_cur is not None:
                    ch_cur.subscribers = [s for s in ch_cur.subscribers if s is not entry]
                    ch_cur.updated_at = time.monotonic()


AGENT_EVENT_BUS = ClaimEventBus()
