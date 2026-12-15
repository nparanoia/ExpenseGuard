"""并发可恢复的后台调查任务执行器。支持原子认领、租约过期回收、重试兜底与结构化日志。"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.enterprise.agents.investigate import apply_investigation
from backend.enterprise.models import Claim, ClaimVersion, InvoiceUse, RiskJob, utcnow
from backend.enterprise.policy import effective_company
from backend.enterprise.service import sync_claim_line_status
from backend.shared.cache import CacheClient
from backend.shared.metrics import get_trace_id, reset_trace_id, sanitize_trace_id, set_trace_id

logger = logging.getLogger("expenseguard.worker")


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    claim_id: str
    version: int
    attempts: int
    max_attempts: int
    case: dict
    judged: dict


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _fallback_claim_to_mgr_review(db: Session, claim_id: str, expected_version: int, message: str) -> None:
    claim = db.get(Claim, claim_id)
    if claim is None or claim.status != "checking" or claim.version != expected_version:
        return
    claim.status = "mgr_review"
    chain = json.loads(claim.evidence_json or "[]")
    chain.append(message)
    claim.evidence_json = json.dumps(chain, ensure_ascii=False)
    for row in db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all():
        row.status = "mgr_review"
    sync_claim_line_status(db, claim.id, "mgr_review")
    ver = db.scalars(
        select(ClaimVersion).where(
            ClaimVersion.claim_id == claim.id,
            ClaimVersion.version == claim.version,
        )
    ).first()
    if ver is not None:
        ver.evidence_json = claim.evidence_json


def _to_claimed_job(job: RiskJob) -> ClaimedJob:
    return ClaimedJob(
        id=job.id,
        claim_id=job.claim_id,
        version=int(job.version or 1),
        attempts=int(job.attempts or 0),
        max_attempts=int(job.max_attempts or 3),
        case=json.loads(job.case_json),
        judged=json.loads(job.judged_json),
    )


def claim_next_job(factory, worker_id: str) -> ClaimedJob | None:
    """原子认领一条 pending 调查任务；PostgreSQL 用 SKIP LOCKED，SQLite 用条件 UPDATE。"""
    db = factory()
    try:
        dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
        now_iso = utcnow().isoformat()

        if dialect in {"postgresql", "mysql"}:
            job = db.scalars(
                select(RiskJob)
                .where(RiskJob.status == "pending")
                .order_by(RiskJob.created_at.asc(), RiskJob.id.asc())
                .with_for_update(skip_locked=True)
                .limit(1)
            ).first()
            if job is None:
                return None
            job.status = "running"
            job.locked_by = worker_id
            job.locked_at = now_iso
            job.attempts = int(job.attempts or 0) + 1
            job.updated_at = now_iso
            claimed = _to_claimed_job(job)
            db.commit()
            return claimed

        for _ in range(5):
            candidate_id = db.scalars(
                select(RiskJob.id)
                .where(RiskJob.status == "pending")
                .order_by(RiskJob.created_at.asc(), RiskJob.id.asc())
                .limit(1)
            ).first()
            if candidate_id is None:
                return None
            res = db.execute(
                update(RiskJob)
                .where(RiskJob.id == candidate_id, RiskJob.status == "pending")
                .values(
                    status="running",
                    locked_by=worker_id,
                    locked_at=now_iso,
                    attempts=RiskJob.attempts + 1,
                    updated_at=now_iso,
                )
            )
            db.commit()
            if res.rowcount == 1:
                job = db.get(RiskJob, candidate_id)
                if job is None:
                    return None
                return _to_claimed_job(job)
        return None
    except Exception:
        logger.exception("claim_next_job failed worker_id=%s", worker_id)
        db.rollback()
        return None
    finally:
        db.close()


def reap_stale_jobs(
    factory,
    *,
    lease_seconds: int = 90,
    now: datetime | None = None,
    cache: CacheClient | None = None,
) -> dict[str, int]:
    """回收租约超时的僵尸 running 任务：未达重试上限重回 pending，否则失败并兜底转经理审批。"""
    current = now or utcnow()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff = current - timedelta(seconds=lease_seconds)
    now_iso = current.isoformat()
    requeued = 0
    failed = 0

    db = factory()
    try:
        running_jobs = db.scalars(select(RiskJob).where(RiskJob.status == "running")).all()
        for job in running_jobs:
            locked_dt = _parse_iso(job.locked_at)
            if locked_dt is not None and locked_dt >= cutoff:
                continue
            attempts = int(job.attempts or 0)
            max_attempts = int(job.max_attempts or 3)
            if attempts < max_attempts:
                job.status = "pending"
                job.locked_by = None
                job.locked_at = None
                job.last_error = "worker lease expired; requeued"
                job.updated_at = now_iso
                requeued += 1
                logger.warning(
                    "requeued stale risk job job_id=%s claim_id=%s version=%s attempts=%s",
                    job.id,
                    job.claim_id,
                    job.version,
                    attempts,
                )
            else:
                job.status = "failed"
                job.locked_by = None
                job.locked_at = None
                job.last_error = "max attempts exceeded after worker crash/timeout"
                job.updated_at = now_iso
                _fallback_claim_to_mgr_review(
                    db,
                    job.claim_id,
                    int(job.version or 1),
                    "后台调查多次超时或异常，已转经理人工审批。",
                )
                failed += 1
                logger.error(
                    "failed stale risk job after max attempts job_id=%s claim_id=%s version=%s attempts=%s",
                    job.id,
                    job.claim_id,
                    job.version,
                    attempts,
                )
        if requeued or failed:
            db.commit()
            if failed and cache is not None:
                cache.delete_prefix("summary:")
    except Exception:
        logger.exception("reap_stale_jobs failed")
        db.rollback()
    finally:
        db.close()
    return {"requeued": requeued, "failed": failed}


def _load_effective_company(factory, base_company: dict, *, cache: CacheClient | None = None) -> dict:
    db = factory()
    try:
        return effective_company(base_company, db, cache=cache)
    except Exception:
        logger.exception("load effective_company failed; falling back to base_company")
        return base_company
    finally:
        db.close()


def _finish_job(
    factory,
    claimed: ClaimedJob,
    result: dict | None,
    error: str | None,
    latency_ms: int,
    *,
    cache: CacheClient | None = None,
) -> None:
    now_iso = utcnow().isoformat()
    db = factory()
    try:
        claim = db.get(Claim, claimed.claim_id)
        job = db.get(RiskJob, claimed.id)
        if claim is not None and claim.status == "checking" and claim.version == claimed.version:
            if result is None:
                _fallback_claim_to_mgr_review(
                    db,
                    claimed.claim_id,
                    claimed.version,
                    error or "调查任务失败，已转经理审批。",
                )
            else:
                prediction = result["prediction"]
                claim.status = prediction["status"]
                claim.risk = prediction["risk"]
                claim.fast_path = False
                claim.prediction_json = json.dumps(prediction, ensure_ascii=False)
                claim.evidence_json = json.dumps(result["evidence_chain"], ensure_ascii=False)
                claim.tool_trace_json = json.dumps(result.get("tool_trace") or [], ensure_ascii=False)
                if result.get("trace_id"):
                    claim.trace_id = str(result["trace_id"])
                for row in db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all():
                    if claim.status == "rejected":
                        db.delete(row)
                    else:
                        row.status = claim.status
                sync_claim_line_status(db, claim.id, claim.status)
                ver = db.scalars(
                    select(ClaimVersion).where(
                        ClaimVersion.claim_id == claim.id,
                        ClaimVersion.version == claim.version,
                    )
                ).first()
                if ver is not None:
                    ver.risk = claim.risk
                    ver.fast_path = claim.fast_path
                    ver.prediction_json = claim.prediction_json
                    ver.evidence_json = claim.evidence_json
                    ver.tool_trace_json = claim.tool_trace_json
                    if claim.trace_id:
                        ver.trace_id = claim.trace_id
        elif claim is not None and (claim.status != "checking" or claim.version != claimed.version):
            logger.info(
                "skipping stale job result job_id=%s claim_id=%s job_version=%s current_version=%s current_status=%s",
                claimed.id,
                claimed.claim_id,
                claimed.version,
                claim.version,
                claim.status,
            )

        if job is not None:
            job.status = "done"
            job.locked_by = None
            job.updated_at = now_iso
        db.commit()
        if cache is not None:
            cache.delete_prefix("summary:")
        logger.info(
            "finished risk job trace_id=%s job_id=%s claim_id=%s version=%s attempts=%s model=%s status=%s latency_ms=%s",
            get_trace_id(),
            claimed.id,
            claimed.claim_id,
            claimed.version,
            claimed.attempts,
            (result or {}).get("model", "failed"),
            claim.status if claim is not None else "missing",
            latency_ms,
        )
    except Exception:
        logger.exception("finish_job failed job_id=%s claim_id=%s", claimed.id, claimed.claim_id)
        db.rollback()
    finally:
        db.close()


def _fail_or_requeue_job(
    factory,
    claimed: ClaimedJob,
    exc: Exception,
    latency_ms: int,
    *,
    cache: CacheClient | None = None,
) -> None:
    now_iso = utcnow().isoformat()
    err_text = f"{type(exc).__name__}: {exc}"[:500]
    db = factory()
    try:
        job = db.get(RiskJob, claimed.id)
        if job is not None:
            if claimed.attempts < claimed.max_attempts:
                job.status = "pending"
                job.locked_by = None
                job.locked_at = None
                job.last_error = err_text
                job.updated_at = now_iso
            else:
                job.status = "failed"
                job.locked_by = None
                job.locked_at = None
                job.last_error = err_text
                job.updated_at = now_iso
                _fallback_claim_to_mgr_review(
                    db,
                    claimed.claim_id,
                    claimed.version,
                    "调查任务执行异常且已达最大重试次数，已转经理人工审批。",
                )
        db.commit()
        if claimed.attempts >= claimed.max_attempts and cache is not None:
            cache.delete_prefix("summary:")
        logger.error(
            "risk job error job_id=%s claim_id=%s version=%s attempts=%s latency_ms=%s error=%s",
            claimed.id,
            claimed.claim_id,
            claimed.version,
            claimed.attempts,
            latency_ms,
            err_text,
        )
    except Exception:
        logger.exception("fail_or_requeue_job failed job_id=%s claim_id=%s", claimed.id, claimed.claim_id)
        db.rollback()
    finally:
        db.close()


def _execute_job(
    factory,
    company: dict,
    claimed: ClaimedJob,
    *,
    worker_id: str,
    runner=None,
    cache: CacheClient | None = None,
) -> None:
    t0 = time.monotonic()
    req_trace = sanitize_trace_id(str(claimed.case.get("request_trace_id") or ""))
    token = set_trace_id(req_trace) if req_trace else None
    try:
        current_company = _load_effective_company(factory, company, cache=cache)
        try:
            result = apply_investigation(claimed.case, claimed.judged, company=current_company, runner=runner)
        except Exception as exc:
            logger.exception(
                "unexpected worker exception trace_id=%s worker_id=%s job_id=%s claim_id=%s",
                get_trace_id(),
                worker_id,
                claimed.id,
                claimed.claim_id,
            )
            _fail_or_requeue_job(factory, claimed, exc, int((time.monotonic() - t0) * 1000), cache=cache)
            return
        latency_ms = int((time.monotonic() - t0) * 1000)
        _finish_job(factory, claimed, result, None, latency_ms, cache=cache)
    finally:
        if token is not None:
            reset_trace_id(token)


def start_worker(
    app,
    factory,
    company,
    *,
    max_workers: int = 4,
    lease_seconds: int = 90,
    poll_interval: float = 0.2,
    runner=None,
    cache: CacheClient | None = None,
) -> None:
    stop = threading.Event()
    pool_size = max(1, int(max_workers))
    executor = ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="risk-exec")
    thread = threading.Thread(
        target=_loop,
        args=(factory, company, stop, executor, pool_size, lease_seconds, poll_interval, runner, cache),
        name="risk-dispatcher",
        daemon=True,
    )
    app.state.worker_stop = stop
    app.state.worker_thread = thread
    app.state.worker_executor = executor
    thread.start()


def stop_worker(app) -> None:
    stop = getattr(app.state, "worker_stop", None)
    thread = getattr(app.state, "worker_thread", None)
    executor = getattr(app.state, "worker_executor", None)
    if stop is not None:
        stop.set()
    if thread is not None:
        thread.join(timeout=2)
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)


def _loop(
    factory,
    company: dict,
    stop: threading.Event,
    executor: ThreadPoolExecutor,
    max_workers: int,
    lease_seconds: int,
    poll_interval: float,
    runner,
    cache: CacheClient | None = None,
) -> None:
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    in_flight: set[Future] = set()
    reap_stale_jobs(factory, lease_seconds=lease_seconds, cache=cache)
    last_reap = time.monotonic()

    while not stop.is_set():
        done = {fut for fut in in_flight if fut.done()}
        if done:
            in_flight.difference_update(done)

        if time.monotonic() - last_reap >= 5.0:
            reap_stale_jobs(factory, lease_seconds=lease_seconds, cache=cache)
            last_reap = time.monotonic()

        dispatched = False
        while not stop.is_set() and len(in_flight) < max_workers:
            claimed = claim_next_job(factory, worker_id)
            if claimed is None:
                break
            dispatched = True
            fut = executor.submit(
                _execute_job,
                factory,
                company,
                claimed,
                worker_id=worker_id,
                runner=runner,
                cache=cache,
            )
            in_flight.add(fut)

        if not dispatched:
            stop.wait(poll_interval)


def run_worker_forever(
    database_url: str | None = None,
    *,
    max_workers: int = 4,
    lease_seconds: int = 90,
    poll_interval: float = 0.25,
    redis_url: str | None = None,
) -> None:
    """独立进程运行调查 Worker（适合 WORKER_MODE=external 多副本部署）。"""
    from backend.enterprise.agents.event_bus import AGENT_EVENT_BUS
    from backend.enterprise.company_data import load_company
    from backend.enterprise.db import make_engine, session_factory
    from backend.enterprise.models import Base
    from backend.shared.cache import build_cache
    from backend.shared.env import load_local_env
    from backend.shared.schema import safe_create_all

    load_local_env()
    resolved_url = (database_url or os.environ.get("ENTERPRISE_DATABASE_URL") or "sqlite:///./data/enterprise.sqlite")
    resolved_workers = int(os.environ.get("WORKER_MAX_WORKERS", str(max_workers)))
    resolved_lease = int(os.environ.get("WORKER_LEASE_SECONDS", str(lease_seconds)))
    resolved_redis = (redis_url if redis_url is not None else os.environ.get("REDIS_URL", "")).strip()

    engine = make_engine(resolved_url)
    for attempt in range(1, 11):
        try:
            safe_create_all(engine, Base.metadata)
            break
        except Exception as exc:
            if attempt >= 10:
                raise
            logger.warning("worker waiting for database (%s/10): %s", attempt, type(exc).__name__)
            time.sleep(1.5)
    factory = session_factory(engine)
    company = load_company()
    cache = build_cache(resolved_redis, name="enterprise-worker")
    if resolved_redis:
        AGENT_EVENT_BUS.configure_redis(resolved_redis)

    stop = threading.Event()

    def _handle_stop(_signum, _frame) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "starting external risk worker pool=%s lease=%ss cache=%s db=%s",
        resolved_workers,
        resolved_lease,
        cache.backend.backend_name,
        resolved_url.split("@")[-1],
    )
    pool_size = max(1, resolved_workers)
    with ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="risk-exec") as executor:
        _loop(factory, company, stop, executor, pool_size, resolved_lease, poll_interval, None, cache=cache)
    logger.info("external risk worker stopped cleanly")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    run_worker_forever()
