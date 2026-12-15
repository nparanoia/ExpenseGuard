"""阶段 3：并发可恢复 Worker、非阻塞可观测与反馈闭环、分页限流安全头、前端静态回归测试。"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from backend.enterprise import service
from backend.enterprise.app import Settings as EnterpriseSettings
from backend.enterprise.app import create_app as create_enterprise
from backend.enterprise.company_data import load_company
from backend.enterprise.db import make_engine, session_factory
from backend.enterprise.models import Base, Claim, ClaimVersion, InvoiceUse, RiskJob, utcnow
from backend.enterprise.observability import (
    estimate_cost_usd,
    publish_human_feedback,
    publish_investigation_trace,
)
from backend.enterprise.worker import _execute_job, _finish_job, claim_next_job, reap_stale_jobs
from backend.personal.app import Settings as PersonalSettings
from backend.personal.app import create_app as create_personal
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml

ROOT = Path(__file__).resolve().parents[1]


def _sqlite(path: Path) -> str:
    return "sqlite:///" + path.as_posix()


def _make_claim_and_job(
    factory,
    *,
    claim_status: str = "checking",
    claim_version: int = 1,
    job_status: str = "pending",
    job_version: int = 1,
    attempts: int = 0,
    max_attempts: int = 3,
    locked_at: str | None = None,
) -> tuple[str, str]:
    claim_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    snapshot = {
        "reason": "上海加班工作餐",
        "reason_tags": ["加班餐/交通"],
        "client_name": "",
        "reason_note": "",
        "lines": [
            {
                "amount": "80.00",
                "spent_date": "2026-03-14",
                "category": "餐饮",
                "quantity": 1,
                "merchant": "澄川食堂",
                "description": "工作餐",
                "city": "上海",
                "no_invoice": False,
                "explanation": "",
                "primary_voucher": {"type": "invoice_xml", "trust": "L1", "invoice_code": "033002600111", "invoice_number": "88009999"},
                "supplements": [],
            }
        ],
    }
    case = {
        "employee_id": "E012",
        "claim_id": claim_id,
        "adapters_disabled": [],
        "claim": snapshot,
        "context": {},
        "investigation_round": 1,
        "prior_questions": [],
    }
    judged = {
        "prediction": {"status": "mgr_review", "risk": "medium", "fast_path": False, "layer1_rejected": False, "unverified": []},
        "evidence_chain": ["进入后台调查"],
        "flags": ["spacetime_conflict"],
        "model": "not_called",
    }
    with factory() as db:
        db.add(
            Claim(
                id=claim_id,
                employee_id="E012",
                channel="FORM",
                status=claim_status,
                version=claim_version,
                investigation_rounds=1,
                reason="上海加班工作餐",
                total_fen=8000,
                risk="medium",
                fast_path=False,
                no_invoice=False,
                snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                prediction_json=json.dumps(judged["prediction"], ensure_ascii=False),
                evidence_json=json.dumps(judged["evidence_chain"], ensure_ascii=False),
            )
        )
        db.add(
            ClaimVersion(
                id=str(uuid.uuid4()),
                claim_id=claim_id,
                version=claim_version,
                reason="上海加班工作餐",
                total_fen=8000,
                risk="medium",
                fast_path=False,
                no_invoice=False,
                status_at_submit=claim_status,
                snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                prediction_json=json.dumps(judged["prediction"], ensure_ascii=False),
                evidence_json=json.dumps(judged["evidence_chain"], ensure_ascii=False),
            )
        )
        db.add(
            InvoiceUse(
                id=str(uuid.uuid4()),
                invoice_code="033002600111",
                invoice_number=f"88{job_id[:6]}",
                claim_id=claim_id,
                status=claim_status,
            )
        )
        db.add(
            RiskJob(
                id=job_id,
                claim_id=claim_id,
                version=job_version,
                status=job_status,
                locked_by="crashed-worker" if job_status == "running" else None,
                locked_at=locked_at,
                attempts=attempts,
                max_attempts=max_attempts,
                case_json=json.dumps(case, ensure_ascii=False),
                judged_json=json.dumps(judged, ensure_ascii=False),
            )
        )
        db.commit()
    return claim_id, job_id


def test_atomic_job_claiming_prevents_double_execution(tmp_path):
    engine = make_engine(_sqlite(tmp_path / "jobs.sqlite"))
    Base.metadata.create_all(engine)
    factory = session_factory(engine)
    _claim_id, job_id = _make_claim_and_job(factory)

    barrier = threading.Barrier(2)
    results: list = []
    lock = threading.Lock()

    def worker_claim(wid: str) -> None:
        barrier.wait()
        claimed = claim_next_job(factory, wid)
        with lock:
            results.append(claimed)

    t1 = threading.Thread(target=worker_claim, args=("w-1",))
    t2 = threading.Thread(target=worker_claim, args=("w-2",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    claimed_list = [item for item in results if item is not None]
    assert len(claimed_list) == 1
    assert claimed_list[0].id == job_id
    assert results.count(None) == 1

    with factory() as db:
        job = db.get(RiskJob, job_id)
        assert job is not None
        assert job.status == "running"
        assert job.attempts == 1


def test_zombie_job_recovery_requeues_and_falls_back_after_max_attempts(tmp_path):
    engine = make_engine(_sqlite(tmp_path / "reap.sqlite"))
    Base.metadata.create_all(engine)
    factory = session_factory(engine)
    stale_time = (utcnow() - timedelta(seconds=180)).isoformat()

    claim_retry, job_retry = _make_claim_and_job(
        factory, job_status="running", attempts=1, max_attempts=3, locked_at=stale_time
    )
    claim_fail, job_fail = _make_claim_and_job(
        factory, job_status="running", attempts=3, max_attempts=3, locked_at=stale_time
    )

    counts = reap_stale_jobs(factory, lease_seconds=90)
    assert counts == {"requeued": 1, "failed": 1}

    with factory() as db:
        j1 = db.get(RiskJob, job_retry)
        c1 = db.get(Claim, claim_retry)
        assert j1 is not None and j1.status == "pending"
        assert j1.locked_by is None and j1.locked_at is None
        assert c1 is not None and c1.status == "checking"

        j2 = db.get(RiskJob, job_fail)
        c2 = db.get(Claim, claim_fail)
        assert j2 is not None and j2.status == "failed"
        assert c2 is not None and c2.status == "mgr_review"
        assert "多次超时或异常" in c2.evidence_json


def test_worker_persists_trace_id_and_ignores_stale_version(tmp_path):
    engine = make_engine(_sqlite(tmp_path / "worker.sqlite"))
    Base.metadata.create_all(engine)
    factory = session_factory(engine)
    company = load_company()

    claim_id, job_id = _make_claim_and_job(factory)
    claimed = claim_next_job(factory, "w-exec")
    assert claimed is not None

    def fake_runner(_case, _judged, _company):
        return {
            "risk": "medium",
            "recommendation": "人工复核",
            "summary": "已完成调查说明",
            "evidence_refs": [],
            "unverified": [],
            "questions": [],
            "disambiguated": False,
            "disambiguation_evidence_ids": [],
            "semantic_findings": [],
        }

    _execute_job(factory, company, claimed, worker_id="w-exec", runner=fake_runner)
    with factory() as db:
        claim = db.get(Claim, claim_id)
        job = db.get(RiskJob, job_id)
        ver = db.query(ClaimVersion).filter(ClaimVersion.claim_id == claim_id).one()
        assert claim is not None and claim.status == "mgr_review"
        assert claim.trace_id
        assert ver.trace_id == claim.trace_id
        assert job is not None and job.status == "done"

    # 版本过期（例如员工已撤回再重提）：旧版本 job 结果不得覆盖新版本 Claim
    stale_claim_id, stale_job_id = _make_claim_and_job(factory, claim_status="draft", claim_version=2, job_version=1)
    stale_claimed = claim_next_job(factory, "w-stale")
    assert stale_claimed is not None
    _finish_job(
        factory,
        stale_claimed,
        {"prediction": {"status": "mgr_review", "risk": "high"}, "evidence_chain": ["旧版本结果"], "model": "mock"},
        None,
        latency_ms=10,
    )
    with factory() as db:
        c = db.get(Claim, stale_claim_id)
        j = db.get(RiskJob, stale_job_id)
        assert c is not None and c.status == "draft" and c.version == 2
        assert j is not None and j.status == "done"


def test_langfuse_observability_batches_spans_generation_redaction_and_feedback(tmp_path, monkeypatch):
    sent_batches: list[list[dict]] = []

    def capture(batch: list[dict]) -> None:
        sent_batches.append(batch)

    assert estimate_cost_usd("deepseek-flash", 1000, 500) > 0

    trace_id = publish_investigation_trace(
        claim_id="claim-123",
        model_label="deepseek-flash",
        round_num=1,
        rule_flags=["spacetime_conflict"],
        summary="核对身份证110101199003076675与银行卡6222021001123456789完成",
        risk="medium",
        status="mgr_review",
        disambiguated=False,
        started_at="2026-03-14T10:00:00+00:00",
        ended_at="2026-03-14T10:00:01+00:00",
        latency_ms=1000,
        tool_events=[
            {
                "tool": "query_travel",
                "input": {"date_filter": "2026-03-14"},
                "output": "订单卡号6222021001123456789",
                "start_time": "2026-03-14T10:00:00+00:00",
                "end_time": "2026-03-14T10:00:00.200000+00:00",
                "latency_ms": 200,
            }
        ],
        llm_input={"note": "身份证110101199003076675"},
        llm_output={"summary": "测试输出"},
        usage={"prompt_tokens": 500, "completion_tokens": 200, "total_tokens": 700},
        http_sender=capture,
        block=True,
    )
    assert trace_id
    assert len(sent_batches) == 1
    batch = sent_batches[0]
    types = [ev["type"] for ev in batch]
    assert types == ["trace-create", "span-create", "generation-create"]
    serialized = json.dumps(batch, ensure_ascii=False)
    assert "110101199003076675" not in serialized
    assert "6222021001123456789" not in serialized
    assert batch[1]["body"]["endTime"]
    assert batch[1]["body"]["metadata"]["latency_ms"] == 200
    assert batch[2]["body"]["usage"]["total"] == 700
    assert batch[2]["body"]["metadata"]["estimated_cost_usd"] > 0

    fb_batches: list[list[dict]] = []
    ok = publish_human_feedback(
        trace_id=trace_id,
        claim_id="claim-123",
        decision="approve",
        stage="level1",
        actor="E010",
        risk="medium",
        model_recommendation="驳回建议",
        reason="",
        http_sender=fb_batches.append,
        block=True,
    )
    assert ok is True
    scores = {ev["body"]["name"]: ev["body"]["value"] for ev in fb_batches[0]}
    assert scores["human_decision"] == 1.0
    assert scores["human_override"] == 1.0

    # decide_claim 自动触发人工反馈闭环
    feedback_calls: list[dict] = []
    monkeypatch.setattr(service, "publish_human_feedback", lambda **kw: feedback_calls.append(kw) or True)

    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp_token = _login(client, "e012@example.com")
        mgr_token = _login(client, "e010@example.com")
        file_id = _upload_xml(client, emp_token, "88007771", "600.00")
        created = client.post(
            "/api/claims",
            headers=_auth(emp_token),
            json={
                "reason": "上海大额采购",
                "lines": [
                    {
                        "amount": "600.00",
                        "spent_date": "2026-03-14",
                        "category": "办公",
                        "merchant": "文具店",
                        "city": "上海",
                        "invoice_code": "033002600111",
                        "invoice_number": "88007771",
                        "file_id": file_id,
                    }
                ],
            },
        )
        assert created.status_code == 201
        cid = created.json()["id"]
        with enterprise.state.factory() as db:
            c = db.get(Claim, cid)
            assert c is not None
            c.status = "mgr_review"
            c.trace_id = "trace-xyz"
            db.commit()
        decided = client.post(
            f"/api/claims/{cid}/decision",
            headers=_auth(mgr_token),
            json={"decision": "approve", "version": 1, "confirm": True},
        )
        assert decided.status_code == 200
        assert len(feedback_calls) == 1
        assert feedback_calls[0]["trace_id"] == "trace-xyz"
        assert feedback_calls[0]["decision"] == "approve"


def test_pagination_security_headers_and_rate_limiting(tmp_path):
    enterprise = create_enterprise(
        EnterpriseSettings(
            database_url=_sqlite(tmp_path / "ent_ops.sqlite"),
            jwt_secret="ent-jwt-secret-with-at-least-32b",
            binding_pepper="pepper-1",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
            rate_limit_per_min=3,
        )
    )
    personal = create_personal(
        PersonalSettings(
            database_url=_sqlite(tmp_path / "per_ops.sqlite"),
            jwt_secret="per-jwt-secret-with-at-least-32b",
            personal_secret="personal-secret",
            enterprise_base_url="http://127.0.0.1:8002",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
            rate_limit_per_min=10,
        )
    )

    with TestClient(enterprise) as ent, TestClient(personal) as per:
        health = ent.get("/api/health")
        assert health.status_code == 200
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert health.headers["cache-control"] == "no-store"

        per_token = _login(per, "personal@example.com")
        page = per.get("/api/ledger?limit=1&offset=0", headers=_auth(per_token))
        assert page.status_code == 200
        assert len(page.json()) == 1
        assert int(page.headers["x-total-count"]) >= 2

        # 超过 rate_limit_per_min=3 后触发 429
        for _ in range(3):
            res = ent.post("/api/auth/login", json={"email": "e012@example.com", "password": "demo-pass-2026"})
            assert res.status_code == 200
        blocked = ent.post("/api/auth/login", json={"email": "e012@example.com", "password": "demo-pass-2026"})
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1

    # 普通分页验证（限流关闭）
    ent_plain, _ = _apps(tmp_path / "plain")
    with TestClient(ent_plain) as ent:
        emp_token = _login(ent, "e012@example.com")
        for idx, amount in enumerate(("20.00", "25.00", "30.00")):
            num = f"8800880{idx}"
            fid = _upload_xml(ent, emp_token, num, amount)
            resp = ent.post(
                "/api/claims",
                headers=_auth(emp_token),
                json={
                    "reason": f"测试工作餐{idx}",
                    "lines": [
                        {
                            "amount": amount,
                            "spent_date": f"2026-03-0{idx + 1}",
                            "category": "餐饮",
                            "merchant": "澄川食堂",
                            "city": "上海",
                            "invoice_code": "033002600111",
                            "invoice_number": num,
                            "file_id": fid,
                        }
                    ],
                },
            )
            assert resp.status_code == 201
        paged = ent.get("/api/claims?limit=2&offset=1", headers=_auth(emp_token))
        assert paged.status_code == 200
        assert len(paged.json()) == 2
        assert int(paged.headers["x-total-count"]) == 3


def _collect_frontend_src(folder: Path) -> str:
    parts = [
        path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.suffix in {".ts", ".tsx"} and path.is_file()
    ]
    return "\n".join(parts)


def test_frontend_bugfixes_static_regressions():
    ent_src = _collect_frontend_src(ROOT / "frontend" / "enterprise" / "src")
    per_src = _collect_frontend_src(ROOT / "frontend" / "personal" / "src")

    assert "Boolean(profile.employee_id)" in ent_src
    assert "profile.employee_id === claim.employee_id" in ent_src
    assert "REASON_TAGS" in ent_src
    assert "/api/files/" in ent_src
    assert "/versions" in ent_src
    assert "/api/auth/refresh" in ent_src
    assert "/api/auth/logout" in ent_src
    assert "bytes.forEach" not in ent_src

    assert "clearInterval(activePollTimer)" in per_src
    assert "/activate" in per_src
    assert "resume_report_id" in per_src
    assert "/api/auth/logout" in per_src
    assert "bytes.forEach" not in per_src
