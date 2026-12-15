"""轻量级 Prometheus 指标注册表、路由归一化与跨服务 TraceID 上下文。"""

from __future__ import annotations

import re
import threading
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field

TRACE_ID_CTX: ContextVar[str] = ContextVar("expenseguard_trace_id", default="")

_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_UUID_RE = re.compile(
    r"^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32})$"
)

_CLAIMS_STATIC_SEGMENTS = frozenset({"search", "drafts", "preview"})
_DYNAMIC_ID_PARENTS = frozenset(
    {
        "/api/claims",
        "/api/files",
        "/api/reports",
        "/api/audit/batch-runs",
        "/api/intake/submissions",
        "/api/admin/binding-codes",
        "/api/admin/adapters",
    }
)

DEFAULT_LATENCY_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)


def sanitize_trace_id(raw: str | None) -> str:
    """校验并清洗透传的 X-Trace-Id，防止日志注入或异常超长头。"""
    cleaned = (raw or "").strip()
    if _TRACE_ID_RE.fullmatch(cleaned):
        return cleaned
    return ""


def new_trace_id() -> str:
    """生成 32 位十六进制 TraceID。"""
    return uuid.uuid4().hex


def get_trace_id() -> str:
    """读取当前协程/线程上下文中的 TraceID。"""
    return TRACE_ID_CTX.get()


def set_trace_id(value: str) -> Token[str]:
    """设置当前上下文的 TraceID 并返回 Token 以便恢复。"""
    return TRACE_ID_CTX.set(value)


def reset_trace_id(token: Token[str]) -> None:
    """恢复之前的 TraceID 上下文。"""
    TRACE_ID_CTX.reset(token)


def normalize_route(path: str) -> str:
    """将动态路径参数归一化为 `:id`，防止 Prometheus label 基数爆炸。"""
    clean = (path or "/").split("?", 1)[0]
    if len(clean) > 1 and clean.endswith("/"):
        clean = clean.rstrip("/")
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return "/"
    out: list[str] = []
    for idx, seg in enumerate(parts):
        if _UUID_RE.fullmatch(seg):
            out.append(":id")
            continue
        parent = "/" + "/".join(parts[:idx])
        if parent in _DYNAMIC_ID_PARENTS:
            if parent == "/api/claims" and seg in _CLAIMS_STATIC_SEGMENTS:
                out.append(seg)
            else:
                out.append(":id")
        else:
            out.append(seg)
    return "/" + "/".join(out)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels_key(labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not labels:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in labels.items()))


def _format_labels(items: tuple[tuple[str, str], ...], extra: tuple[str, str] | None = None) -> str:
    pairs = list(items)
    if extra is not None:
        pairs.append(extra)
    if not pairs:
        return ""
    body = ",".join(f'{k}="{_escape_label(v)}"' for k, v in pairs)
    return "{" + body + "}"


@dataclass
class _HistogramSeries:
    bounds: tuple[float, ...]
    counts: list[int] = field(default_factory=list)
    sum: float = 0.0
    count: int = 0


class MetricsRegistry:
    """线程安全、零外部依赖的 Prometheus 0.0.4 文本指标注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._help: dict[str, str] = {}
        self._types: dict[str, str] = {}
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
        self._gauges: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
        self._histograms: dict[str, dict[tuple[tuple[str, str], ...], _HistogramSeries]] = {}

    def reset(self) -> None:
        with self._lock:
            self._help.clear()
            self._types.clear()
            self._counters.clear()
            self._gauges.clear()
            self._histograms.clear()

    def inc_counter(
        self,
        name: str,
        amount: float = 1.0,
        labels: dict[str, str] | None = None,
        help_text: str = "",
    ) -> None:
        key = _labels_key(labels)
        with self._lock:
            if help_text and name not in self._help:
                self._help[name] = help_text
            self._types[name] = "counter"
            bucket = self._counters.setdefault(name, {})
            bucket[key] = float(bucket.get(key, 0.0)) + float(amount)

    def set_gauge(
        self,
        name: str,
        value: float,
        labels: dict[str, str] | None = None,
        help_text: str = "",
    ) -> None:
        key = _labels_key(labels)
        with self._lock:
            if help_text and name not in self._help:
                self._help[name] = help_text
            self._types[name] = "gauge"
            bucket = self._gauges.setdefault(name, {})
            bucket[key] = float(value)

    def observe_histogram(
        self,
        name: str,
        value: float,
        labels: dict[str, str] | None = None,
        buckets: tuple[float, ...] = DEFAULT_LATENCY_BUCKETS,
        help_text: str = "",
    ) -> None:
        key = _labels_key(labels)
        val = float(value)
        sorted_bounds = tuple(sorted(float(b) for b in buckets))
        with self._lock:
            if help_text and name not in self._help:
                self._help[name] = help_text
            self._types[name] = "histogram"
            series = self._histograms.setdefault(name, {})
            entry = series.get(key)
            if entry is None:
                entry = _HistogramSeries(
                    bounds=sorted_bounds,
                    counts=[0 for _ in sorted_bounds],
                )
                series[key] = entry
            for idx, bound in enumerate(entry.bounds):
                if val <= bound:
                    entry.counts[idx] += 1
            entry.sum += val
            entry.count += 1

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            all_names = sorted(set(self._counters) | set(self._gauges) | set(self._histograms))
            for name in all_names:
                help_text = self._help.get(name, name)
                metric_type = self._types.get(name, "untyped")
                lines.append(f"# HELP {name} {help_text}")
                lines.append(f"# TYPE {name} {metric_type}")
                if name in self._counters:
                    for lbls, val in sorted(self._counters[name].items()):
                        lines.append(f"{name}{_format_labels(lbls)} {val:g}")
                elif name in self._gauges:
                    for lbls, val in sorted(self._gauges[name].items()):
                        lines.append(f"{name}{_format_labels(lbls)} {val:g}")
                elif name in self._histograms:
                    for lbls, entry in sorted(self._histograms[name].items()):
                        for bound, cnt in zip(entry.bounds, entry.counts, strict=True):
                            lines.append(
                                f"{name}_bucket{_format_labels(lbls, ('le', f'{bound:g}'))} {cnt}"
                            )
                        lines.append(f"{name}_bucket{_format_labels(lbls, ('le', '+Inf'))} {entry.count}")
                        lines.append(f"{name}_sum{_format_labels(lbls)} {entry.sum:.6f}")
                        lines.append(f"{name}_count{_format_labels(lbls)} {entry.count}")
        return "\n".join(lines) + ("\n" if lines else "")


METRICS = MetricsRegistry()
