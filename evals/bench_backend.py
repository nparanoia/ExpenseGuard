"""阶段 9：50,000 条单据规模后端工程基准测试（SQL 下推、Cache-Aside Singleflight、熔断器）。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy import insert, select, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.enterprise.company_data import employee_map, load_company  # noqa: E402
from backend.enterprise.db import make_engine, session_factory  # noqa: E402
from backend.enterprise.models import Base, Claim, ClaimLine, User  # noqa: E402
from backend.enterprise.service import (  # noqa: E402
    _claim_spend_dates,
    no_invoice_quota,
    search_claims_page,
    spend_summary,
)
from backend.shared.cache import CacheClient, MemoryCacheBackend  # noqa: E402
from backend.shared.circuit_breaker import CircuitBreaker, CircuitOpenError  # noqa: E402
from backend.shared.money import format_yuan, parse_yuan  # noqa: E402


def _legacy_search_claims(db, employee_filter: str, month_filter: str, keyword: str, limit: int = 50) -> list[dict]:
    """改造前的全表读取 + Python 内存 JSON 解析与过滤。"""
    rows = db.scalars(select(Claim).order_by(Claim.created_at.desc(), Claim.id.desc())).all()
    matched = []
    for claim in rows:
        if employee_filter and claim.employee_id != employee_filter:
            continue
        snap = json.loads(claim.snapshot_json or "{}")
        dates = _claim_spend_dates(claim, snap)
        if month_filter and not any(d.startswith(month_filter) for d in dates):
            continue
        if keyword:
            hay = "\n".join(
                [claim.reason.lower()] + [str(line.get("merchant") or "").lower() for line in snap.get("lines") or []]
            )
            if keyword.lower() not in hay:
                continue
        matched.append({"id": claim.id, "total": claim.total_fen})
    return matched[:limit]


def _legacy_spend_summary(db, people: dict, month_filter: str = "") -> dict:
    """改造前的全表读取 + Python 内存 JSON 聚合。"""
    department: dict[str, int] = {}
    category: dict[str, int] = {}
    for claim in db.scalars(select(Claim)).all():
        if claim.status in {"draft", "rejected"}:
            continue
        snap = json.loads(claim.snapshot_json or "{}")
        dates = _claim_spend_dates(claim, snap)
        cm = min(d[:7] for d in dates) if dates else ""
        if month_filter and cm != month_filter:
            continue
        dname = str((people.get(claim.employee_id) or {}).get("department_name") or "未分配")
        department[dname] = department.get(dname, 0) + claim.total_fen
        for line in snap.get("lines", []):
            cat = line.get("category") or "其他"
            category[cat] = category.get(cat, 0) + parse_yuan(line["amount"])
    return {"department": department, "category": category}


def _legacy_no_invoice_quota(db, employee_id: str, target_year: str) -> int:
    """改造前的全表扫描计算年度无票已用额度。"""
    used = 0
    for claim in db.scalars(select(Claim).where(Claim.employee_id == employee_id)).all():
        if claim.status not in {"checking", "need_info", "mgr_review", "fin_review", "approved", "archived"}:
            continue
        for line in json.loads(claim.snapshot_json or "{}").get("lines", []):
            if line.get("no_invoice") and str(line.get("spent_date", "")).startswith(target_year):
                used += parse_yuan(line["amount"])
    return used


def _seed_50k(factory, people: dict, total_rows: int = 50_000) -> None:
    emp_ids = list(people.keys())
    categories = ["餐饮", "交通", "住宿", "差旅大交通", "办公", "招待", "培训/会议"]
    merchants = ["星海餐厅", "滴滴出行", "铁路12306", "如家酒店", "得力办公", "云山咖啡"]
    statuses = ["approved", "archived", "fin_review", "mgr_review", "rejected"]
    risks = ["low", "low", "low", "medium", "high"]

    claims_batch: list[dict] = []
    lines_batch: list[dict] = []
    for idx in range(total_rows):
        cid = f"bench-{idx:06d}"
        eid = emp_ids[idx % len(emp_ids)]
        did = str(people[eid].get("department_id") or "D-RD")
        month_num = (idx % 12) + 1
        day_num = (idx % 28) + 1
        s_month = f"2026-{month_num:02d}"
        s_date = f"{s_month}-{day_num:02d}"
        cat = categories[(idx // len(emp_ids)) % len(categories)]
        merch = merchants[(idx // len(emp_ids)) % len(merchants)]
        status = statuses[(idx // 3) % len(statuses)]
        risk = risks[(idx // 5) % len(risks)]
        fen = 5000 + (idx % 30) * 1000
        no_inv = idx % 10 == 0
        reason = f"{s_month} 出差{cat}费用 #{idx}"
        snap = {
            "reason": reason,
            "reason_tags": ["差旅"],
            "client_name": "",
            "reason_note": "",
            "lines": [
                {
                    "amount": format_yuan(fen),
                    "spent_date": s_date,
                    "category": cat,
                    "quantity": 1,
                    "merchant": merch,
                    "description": reason,
                    "city": "上海",
                    "no_invoice": no_inv,
                    "explanation": "偏远无票" if no_inv else "",
                    "primary_voucher": {"kind": "einvoice_xml", "item_name": cat},
                }
            ],
        }
        claims_batch.append(
            {
                "id": cid,
                "employee_id": eid,
                "department_id": did,
                "channel": "FORM",
                "status": status,
                "version": 1,
                "investigation_rounds": 0,
                "reason": reason,
                "total_fen": fen,
                "risk": risk,
                "fast_path": True,
                "no_invoice": no_inv,
                "spend_month": s_month,
                "min_spent_date": s_date,
                "max_spent_date": s_date,
                "search_text": f"{cid}\n{reason.lower()}\n{merch.lower()}\n{cat.lower()}",
                "external_ref": None,
                "snapshot_json": json.dumps(snap, ensure_ascii=False),
                "prediction_json": "{}",
                "evidence_json": "[]",
                "reject_reason": "",
                "trace_id": None,
                "tool_trace_json": "[]",
                "created_at": f"{s_date}T10:00:00+00:00",
            }
        )
        lines_batch.append(
            {
                "id": str(uuid.uuid4()),
                "claim_id": cid,
                "line_index": 0,
                "employee_id": eid,
                "department_id": did,
                "claim_status": status,
                "amount_fen": fen,
                "spent_date": s_date,
                "spend_month": s_month,
                "claim_month": s_month,
                "category": cat,
                "merchant": merch,
                "no_invoice": no_inv,
            }
        )

    with factory() as db:
        for start in range(0, total_rows, 5000):
            db.execute(insert(Claim), claims_batch[start : start + 5000])
            db.execute(insert(ClaimLine), lines_batch[start : start + 5000])
        db.commit()


def main() -> None:
    company = load_company()
    people = employee_map(company)
    with tempfile.TemporaryDirectory(prefix="eg-bench50k-") as tmp:
        db_path = Path(tmp) / "bench.sqlite"
        engine = make_engine("sqlite:///" + db_path.as_posix())
        try:
            Base.metadata.create_all(engine)
            factory = session_factory(engine)
            t_seed = time.perf_counter()
            _seed_50k(factory, people, 50_000)
            print(f"[Seed] 50,000 claims + 50,000 claim_lines seeded in {(time.perf_counter() - t_seed):.2f}s")

            fin_user = User(id="bench-fin", email="fin@bench", password_hash="x", employee_id="E003", roles="audit", name="Audit")
            target_emp = next(iter(people.keys()))
            cache = CacheClient(MemoryCacheBackend(), name="bench")

            with factory() as db:
                # 1. search_claims benchmark
                t0 = time.perf_counter()
                leg_rows = _legacy_search_claims(db, target_emp, "2026-03", "滴滴出行", limit=50)
                t_leg_search = (time.perf_counter() - t0) * 1000

                t0 = time.perf_counter()
                sql_rows, sql_total = search_claims_page(
                    db,
                    fin_user,
                    people,
                    employee=target_emp,
                    month="2026-03",
                    q="滴滴出行",
                    limit=50,
                    offset=0,
                )
                t_sql_search = (time.perf_counter() - t0) * 1000
                assert len(leg_rows) > 0 and len(leg_rows) == len(sql_rows)
                print(
                    f"[1. Search 50k] Legacy Python scan: {t_leg_search:.2f} ms (got {len(leg_rows)}) "
                    f"-> SQL Pushdown: {t_sql_search:.2f} ms (total={sql_total}, page={len(sql_rows)}) "
                    f"| Speedup={t_leg_search / max(t_sql_search, 0.01):.1f}x"
                )

                # 2. spend_summary benchmark
                t0 = time.perf_counter()
                _ = _legacy_spend_summary(db, people, "2026-03")
                t_leg_sum = (time.perf_counter() - t0) * 1000

                t0 = time.perf_counter()
                _ = spend_summary(db, people, month="2026-03", cache=cache)
                t_sql_sum_cold = (time.perf_counter() - t0) * 1000

                t0 = time.perf_counter()
                _ = spend_summary(db, people, month="2026-03", cache=cache)
                t_sql_sum_warm = (time.perf_counter() - t0) * 1000
                print(
                    f"[2. Summary 50k] Legacy Python scan: {t_leg_sum:.2f} ms "
                    f"-> SQL GROUP BY (cold): {t_sql_sum_cold:.2f} ms ({t_leg_sum / max(t_sql_sum_cold, 0.01):.1f}x) "
                    f"-> Cache-Aside (warm): {t_sql_sum_warm:.3f} ms ({t_leg_sum / max(t_sql_sum_warm, 0.001):.0f}x)"
                )

                # 3. no_invoice_quota benchmark
                t0 = time.perf_counter()
                leg_used = _legacy_no_invoice_quota(db, target_emp, "2026")
                t_leg_quota = (time.perf_counter() - t0) * 1000

                t0 = time.perf_counter()
                sql_quota = no_invoice_quota(db, company, target_emp, year="2026")
                t_sql_quota = (time.perf_counter() - t0) * 1000
                assert parse_yuan(sql_quota["used"]) == leg_used
                print(
                    f"[3. Quota SUM 50k] Legacy scan: {t_leg_quota:.2f} ms "
                    f"-> SQL SUM index: {t_sql_quota:.2f} ms "
                    f"| Speedup={t_leg_quota / max(t_sql_quota, 0.01):.1f}x"
                )

                # 4. EXPLAIN QUERY PLAN verification
                q1 = db.execute(
                    text(
                        "EXPLAIN QUERY PLAN SELECT id FROM claims "
                        "WHERE department_id='D-RD' AND spend_month='2026-03' AND status!='draft' "
                        "ORDER BY created_at DESC LIMIT 50"
                    )
                ).fetchall()
                q2 = db.execute(
                    text(
                        "EXPLAIN QUERY PLAN SELECT category, SUM(amount_fen) FROM claim_lines "
                        "WHERE department_id='D-RD' AND claim_month='2026-03' AND claim_status NOT IN ('draft','rejected') "
                        "GROUP BY category"
                    )
                ).fetchall()
                print(f"[4. EXPLAIN claims] {[row[-1] for row in q1]}")
                print(f"[4. EXPLAIN claim_lines] {[row[-1] for row in q2]}")

            # 5. Cache Singleflight (32 concurrent threads)
            sf_cache = CacheClient(MemoryCacheBackend(), name="bench-sf")
            loads = 0
            lock = threading.Lock()
            barrier = threading.Barrier(32)

            def sf_loader() -> dict:
                nonlocal loads
                time.sleep(0.03)
                with lock:
                    loads += 1
                return {"ok": True}

            def sf_worker() -> None:
                barrier.wait(timeout=5)
                sf_cache.get_or_load("cold-hot-key", 60, sf_loader)

            threads = [threading.Thread(target=sf_worker) for _ in range(32)]
            t0 = time.perf_counter()
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=10)
            sf_ms = (time.perf_counter() - t0) * 1000
            print(
                f"[5. Singleflight 32 threads] DB loader calls={loads}/32, "
                f"stats={sf_cache.stats()}, elapsed={sf_ms:.2f} ms"
            )

            # 6. Circuit Breaker fast-fail latency
            cb = CircuitBreaker("bench_llm", failure_threshold=3, recovery_timeout=30.0)
            for _ in range(3):
                cb.allow_request()
                cb.record_failure()
            t0 = time.perf_counter()
            rejected = 0
            for _ in range(100):
                try:
                    cb.allow_request()
                except CircuitOpenError:
                    rejected += 1
            cb_ms = (time.perf_counter() - t0) * 1000
            print(f"[6. CircuitBreaker Open] 100 fast-fail rejections in {cb_ms:.4f} ms ({rejected}/100 rejected)")
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
