"""非阻塞 Langfuse 可观测上报与人工审批反馈闭环。"""

from __future__ import annotations

import base64
import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable
from urllib.error import URLError
from urllib.request import Request, urlopen

from backend.shared.redact import redact_obj, redact_text

logger = logging.getLogger("expenseguard.observability")

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="langfuse-pub")

# DeepSeek 公开单价估算（美元 / 1M tokens）；仅用于观测成本估算
_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek-flash": (0.14, 0.28),
    "deepseek-chat": (0.14, 0.28),
    "deepseek-reasoner": (0.55, 2.19),
}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def langfuse_configured() -> bool:
    return bool(
        os.environ.get("LANGFUSE_PUBLIC_KEY")
        and os.environ.get("LANGFUSE_SECRET_KEY")
        and os.environ.get("LANGFUSE_HOST")
    )


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    clean = (model or "").removeprefix("mock:").lower()
    in_price, out_price = _PRICE_PER_1M.get(clean, (0.0, 0.0))
    cost = (max(0, prompt_tokens) * in_price + max(0, completion_tokens) * out_price) / 1_000_000.0
    return round(cost, 8)


def _post_batch(host: str, public: str, secret: str, batch: list[dict]) -> None:
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    request = Request(
        host.rstrip("/") + "/api/public/ingestion",
        data=json.dumps({"batch": batch}, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        urlopen(request, timeout=3).close()
    except (URLError, TimeoutError, OSError) as exc:
        logger.warning("langfuse ingestion failed: %s", exc)


def _submit_batch(
    batch: list[dict],
    *,
    http_sender: Callable[[list[dict]], None] | None = None,
    block: bool = False,
) -> None:
    if http_sender is not None:
        def _send() -> None:
            try:
                http_sender(batch)
            except Exception as exc:
                logger.warning("custom observability sender failed: %s", exc)

        if block:
            _send()
        else:
            _EXECUTOR.submit(_send)
        return

    public = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
    secret = os.environ.get("LANGFUSE_SECRET_KEY", "")
    host = os.environ.get("LANGFUSE_HOST", "")
    if not public or not secret or not host:
        return
    if block:
        _post_batch(host, public, secret, batch)
    else:
        _EXECUTOR.submit(_post_batch, host, public, secret, batch)


def build_investigation_batch(
    *,
    trace_id: str,
    claim_id: str,
    model_label: str,
    round_num: int,
    rule_flags: list[str],
    summary: str,
    risk: str | None,
    status: str | None,
    disambiguated: bool,
    started_at: str,
    ended_at: str,
    latency_ms: int,
    tool_events: list[dict],
    llm_input: object = None,
    llm_output: object = None,
    usage: dict | None = None,
) -> list[dict]:
    safe_summary = redact_text(summary or "")[:1000]
    batch: list[dict] = [
        {
            "id": str(uuid.uuid4()),
            "type": "trace-create",
            "timestamp": ended_at,
            "body": {
                "id": trace_id,
                "name": "expense-investigation",
                "timestamp": started_at,
                "input": redact_obj(llm_input) if llm_input is not None else {"claim_id": claim_id},
                "output": safe_summary,
                "metadata": {
                    "claim_id": claim_id,
                    "model": model_label,
                    "round": round_num,
                    "rule_flags": rule_flags,
                    "risk": risk,
                    "status": status,
                    "disambiguated": disambiguated,
                    "latency_ms": latency_ms,
                },
            },
        }
    ]
    for event in tool_events:
        ev_start = event.get("start_time") or started_at
        ev_end = event.get("end_time") or ended_at
        ev_latency = int(event.get("latency_ms") or 0)
        batch.append(
            {
                "id": str(uuid.uuid4()),
                "type": "span-create",
                "timestamp": ev_end,
                "body": {
                    "id": str(uuid.uuid4()),
                    "traceId": trace_id,
                    "name": event.get("tool") or "tool",
                    "startTime": ev_start,
                    "endTime": ev_end,
                    "input": redact_obj(event.get("input")),
                    "output": redact_obj(event.get("output")),
                    "metadata": {"latency_ms": ev_latency},
                },
            }
        )

    prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
    completion_tokens = int((usage or {}).get("completion_tokens") or 0)
    total_tokens = int((usage or {}).get("total_tokens") or (prompt_tokens + completion_tokens))
    gen_body: dict = {
        "id": str(uuid.uuid4()),
        "traceId": trace_id,
        "name": "agent-investigation",
        "model": model_label,
        "startTime": started_at,
        "endTime": ended_at,
        "input": redact_obj(llm_input) if llm_input is not None else {"claim_id": claim_id},
        "output": redact_obj(llm_output) if llm_output is not None else safe_summary,
        "metadata": {
            "latency_ms": latency_ms,
            "estimated_cost_usd": estimate_cost_usd(model_label, prompt_tokens, completion_tokens),
        },
    }
    if total_tokens > 0:
        gen_body["usage"] = {
            "input": prompt_tokens,
            "output": completion_tokens,
            "total": total_tokens,
            "unit": "TOKENS",
        }
    batch.append(
        {
            "id": str(uuid.uuid4()),
            "type": "generation-create",
            "timestamp": ended_at,
            "body": gen_body,
        }
    )
    return batch


def publish_investigation_trace(
    *,
    claim_id: str,
    model_label: str,
    round_num: int,
    rule_flags: list[str],
    summary: str,
    risk: str | None,
    status: str | None,
    disambiguated: bool,
    started_at: str,
    ended_at: str,
    latency_ms: int,
    tool_events: list[dict],
    llm_input: object = None,
    llm_output: object = None,
    usage: dict | None = None,
    http_sender: Callable[[list[dict]], None] | None = None,
    block: bool = False,
) -> str:
    trace_id = str(uuid.uuid4())
    if not claim_id:
        return trace_id
    if http_sender is None and not langfuse_configured():
        return trace_id
    batch = build_investigation_batch(
        trace_id=trace_id,
        claim_id=claim_id,
        model_label=model_label,
        round_num=round_num,
        rule_flags=rule_flags,
        summary=summary,
        risk=risk,
        status=status,
        disambiguated=disambiguated,
        started_at=started_at,
        ended_at=ended_at,
        latency_ms=latency_ms,
        tool_events=tool_events,
        llm_input=llm_input,
        llm_output=llm_output,
        usage=usage,
    )
    _submit_batch(batch, http_sender=http_sender, block=block)
    return trace_id


def build_feedback_batch(
    *,
    trace_id: str,
    claim_id: str,
    decision: str,
    stage: str,
    actor: str,
    risk: str | None,
    model_recommendation: str,
    reason: str = "",
) -> list[dict]:
    now = utcnow_iso()
    overridden = (decision == "approve" and model_recommendation == "驳回建议") or (
        decision == "reject" and model_recommendation == "通过建议"
    )
    comment = redact_text(
        f"stage={stage}; actor={actor}; risk={risk or ''}; rec={model_recommendation}; reason={reason}"
    )[:500]
    return [
        {
            "id": str(uuid.uuid4()),
            "type": "score-create",
            "timestamp": now,
            "body": {
                "id": str(uuid.uuid4()),
                "traceId": trace_id,
                "name": "human_decision",
                "value": 1.0 if decision == "approve" else 0.0,
                "comment": comment,
                "metadata": {"claim_id": claim_id, "stage": stage, "decision": decision},
            },
        },
        {
            "id": str(uuid.uuid4()),
            "type": "score-create",
            "timestamp": now,
            "body": {
                "id": str(uuid.uuid4()),
                "traceId": trace_id,
                "name": "human_override",
                "value": 1.0 if overridden else 0.0,
                "comment": comment,
                "metadata": {"claim_id": claim_id, "stage": stage, "model_recommendation": model_recommendation},
            },
        },
    ]


def publish_human_feedback(
    *,
    trace_id: str | None,
    claim_id: str,
    decision: str,
    stage: str,
    actor: str,
    risk: str | None,
    model_recommendation: str,
    reason: str = "",
    http_sender: Callable[[list[dict]], None] | None = None,
    block: bool = False,
) -> bool:
    if not trace_id:
        return False
    if http_sender is None and not langfuse_configured():
        return False
    batch = build_feedback_batch(
        trace_id=trace_id,
        claim_id=claim_id,
        decision=decision,
        stage=stage,
        actor=actor,
        risk=risk,
        model_recommendation=model_recommendation,
        reason=reason,
    )
    _submit_batch(batch, http_sender=http_sender, block=block)
    return True
