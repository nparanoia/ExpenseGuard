"""本地高并发、防双花与 Worker 故障恢复基准脚本（无需多机集群即可验证并发安全与性能基线）。

默认使用隔离临时 SQLite（WAL 模式），也可设置 BENCH_DATABASE_URL 指向 PostgreSQL 运行对比压测。
用法：python evals/bench_concurrency.py
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import base64  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.enterprise.app import Settings, create_app  # noqa: E402
from backend.enterprise.models import RiskJob  # noqa: E402
from backend.enterprise.worker import claim_next_job, reap_stale_jobs  # noqa: E402


def _xml_bytes(invoice_number: str, amount: str = "80.00") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<EInvoice>"
        f"<Header><EIid>{invoice_number}</EIid></Header>"
        "<EInvoiceData>"
        "<SellerInformation><SellerName>测试科技餐馆</SellerName></SellerInformation>"
        f"<BasicInformation><TotalTax-includedAmount>{amount}</TotalTax-includedAmount>"
        "<IssueTime>2026-03-18 12:00:00</IssueTime></BasicInformation>"
        "<IssuItemInformation><ItemName>*餐饮服务*工作餐</ItemName></IssuItemInformation>"
        "</EInvoiceData></EInvoice>"
    ).encode("utf-8")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def run_benchmark() -> dict:
    os.environ["EXPENSE_MODEL_ENABLED"] = "0"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        db_url = os.environ.get("BENCH_DATABASE_URL", f"sqlite:///{tmp_path / 'bench.sqlite'}")
        app = create_app(
            Settings(
                database_url=db_url,
                jwt_secret="bench-jwt-secret-change-me-at-least-32b",
                binding_pepper="bench-pepper",
                demo_password="demo-pass-2026",
                demo_binding_code="bench-bind",
                uploads_dir=str(tmp_path / "uploads"),
                worker_mode="external",
                rate_limit_per_min=0,
            )
        )

        try:
            with TestClient(app) as boot:
                login = boot.post("/api/auth/login", json={"email": "e012@example.com", "password": "demo-pass-2026"})
                assert login.status_code == 200, login.text
                token = login.json()["token"]
                headers = {"Authorization": f"Bearer {token}"}

                # 1. 预上传 100 份唯一 XML 凭证，再以 16 并发线程压测 /api/claims（L1 快速通道吞吐与尾延迟）
                file_ids: list[str] = []
                for idx in range(100):
                    inv_num = f"263188880000{idx:08d}"
                    b64 = base64.b64encode(_xml_bytes(inv_num, "80.00")).decode()
                    up = boot.post("/api/files", headers=headers, json={"filename": f"b_{idx}.xml", "content_base64": b64})
                    assert up.status_code == 200, up.text
                    file_ids.append(up.json()["id"])

                def _submit_one(idx: int) -> tuple[int, bool, float]:
                    fid = file_ids[idx]
                    cli = TestClient(app)
                    t0 = time.perf_counter()
                    resp = cli.post(
                        "/api/claims",
                        headers=headers,
                        json={
                            "reason": f"并发压测单-{idx}",
                            "lines": [
                                {
                                    "amount": "80.00",
                                    "spent_date": f"2026-{(idx % 3) + 1:02d}-{(idx % 25) + 1:02d}",
                                    "category": "办公",
                                    "merchant": "标准供应商",
                                    "city": "上海",
                                    "file_id": fid,
                                }
                            ],
                        },
                    )
                    ms = (time.perf_counter() - t0) * 1000.0
                    body = resp.json() if resp.status_code == 201 else {}
                    return resp.status_code, bool(body.get("fast_path")), ms

                t_start = time.perf_counter()
                with ThreadPoolExecutor(max_workers=16) as pool:
                    sub_results = list(pool.map(_submit_one, range(100)))
                elapsed_s = time.perf_counter() - t_start
                latencies = sorted(r[2] for r in sub_results)
                ok_201 = sum(1 for r in sub_results if r[0] == 201)
                fast_count = sum(1 for r in sub_results if r[1])

                # 2. 20 线程 Barrier 同步抢占同一张 20 位发票号（并发防双花一致性验证）
                shared_inv = "26319999000000000001"
                shared_b64 = base64.b64encode(_xml_bytes(shared_inv, "80.00")).decode()
                race_fids = []
                for idx in range(20):
                    up = boot.post(
                        "/api/files", headers=headers, json={"filename": f"race_{idx}.xml", "content_base64": shared_b64}
                    )
                    assert up.status_code == 200
                    race_fids.append(up.json()["id"])

                barrier = threading.Barrier(20)

                def _race_submit(idx: int) -> tuple[int, str, str]:
                    cli = TestClient(app)
                    barrier.wait(timeout=10)
                    resp = cli.post(
                        "/api/claims",
                        headers=headers,
                        json={
                            "reason": f"并发防双花测试-{idx}",
                            "lines": [
                                {
                                    "amount": "80.00",
                                    "spent_date": "2026-04-10",
                                    "category": "办公",
                                    "merchant": "并发餐厅",
                                    "file_id": race_fids[idx],
                                }
                            ],
                        },
                    )
                    body = resp.json() if resp.status_code == 201 else {}
                    chain = " | ".join(body.get("evidence_chain") or [])
                    return resp.status_code, str(body.get("status") or ""), chain

                with ThreadPoolExecutor(max_workers=20) as pool:
                    race_results = list(pool.map(_race_submit, range(20)))
                race_accepted = sum(1 for st, status, _ch in race_results if st == 201 and status == "mgr_review")
                race_dup_layer1 = sum(
                    1 for st, status, ch in race_results if st == 201 and status == "rejected" and "duplicate_invoice" in ch
                )
                race_dup_409_db = sum(1 for st, _status, _ch in race_results if st == 409)

                # 3. 双 Worker 竞态认领 20 个调查任务 + 5 个僵尸租约故障回收
                factory = app.state.factory
                with factory() as db:
                    for idx in range(20):
                        db.add(
                            RiskJob(
                                id=f"bench-job-{idx}",
                                claim_id=f"bench-claim-{idx}",
                                version=1,
                                status="pending",
                                attempts=0,
                                max_attempts=3,
                                case_json="{}",
                                judged_json="{}",
                            )
                        )
                    stale_at = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
                    for idx in range(5):
                        db.add(
                            RiskJob(
                                id=f"stale-job-{idx}",
                                claim_id=f"stale-claim-{idx}",
                                version=1,
                                status="running",
                                locked_by="crashed-worker",
                                locked_at=stale_at,
                                attempts=1,
                                max_attempts=3,
                                case_json="{}",
                                judged_json="{}",
                            )
                        )
                    db.commit()

                claimed_lists: dict[str, list[str]] = {"w1": [], "w2": []}
                w_barrier = threading.Barrier(2)

                def _worker_claim(worker_name: str) -> None:
                    w_barrier.wait(timeout=10)
                    while True:
                        job = claim_next_job(factory, worker_name)
                        if job is None:
                            break
                        claimed_lists[worker_name].append(job.id)

                t1 = threading.Thread(target=_worker_claim, args=("w1",))
                t2 = threading.Thread(target=_worker_claim, args=("w2",))
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)

                all_claimed = claimed_lists["w1"] + claimed_lists["w2"]
                unique_claimed = set(all_claimed)
                reaped = reap_stale_jobs(factory, lease_seconds=90)
        finally:
            try:
                app.state.factory.kw["bind"].dispose()
            except Exception:
                pass

        return {
            "db_backend": "postgresql" if db_url.startswith("postgresql") else "sqlite-wal",
            "throughput": {
                "requests": 100,
                "threads": 16,
                "ok_201": ok_201,
                "fast_path_count": fast_count,
                "elapsed_s": round(elapsed_s, 3),
                "qps": round(ok_201 / max(elapsed_s, 0.001), 1),
                "p50_ms": round(statistics.median(latencies), 2),
                "p95_ms": round(_percentile(latencies, 95), 2),
                "p99_ms": round(_percentile(latencies, 99), 2),
            },
            "duplicate_race": {
                "concurrent_threads": 20,
                "accepted_mgr_review": race_accepted,
                "blocked_layer1_duplicate": race_dup_layer1,
                "blocked_409_db_constraint": race_dup_409_db,
                "double_spend_prevented": race_accepted == 1 and (race_dup_layer1 + race_dup_409_db) == 19,
            },
            "worker_recovery": {
                "pending_jobs": 20,
                "claimed_total": len(all_claimed),
                "claimed_unique": len(unique_claimed),
                "zero_duplicate_claims": len(all_claimed) == 20 and len(unique_claimed) == 20,
                "stale_jobs_seeded": 5,
                "stale_requeued": reaped["requeued"],
                "zero_lost_jobs": reaped["requeued"] == 5,
            },
        }


if __name__ == "__main__":
    report = run_benchmark()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    assert report["throughput"]["ok_201"] == 100
    assert report["duplicate_race"]["double_spend_prevented"] is True
    assert report["worker_recovery"]["zero_duplicate_claims"] is True
    assert report["worker_recovery"]["zero_lost_jobs"] is True
