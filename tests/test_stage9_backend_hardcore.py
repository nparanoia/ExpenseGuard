"""阶段 9：后端工程深度测试（SQL 查询下推、Cache-Aside + Singleflight、三态熔断器、Prometheus 与跨服务 TraceID）。"""

from __future__ import annotations

import threading
import time
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.enterprise.agents import analytics_agent, investigate
from backend.enterprise.models import User
from backend.shared.cache import CacheClient, MemoryCacheBackend
from backend.shared.circuit_breaker import CircuitBreaker, CircuitOpenError, llm_circuit_breaker
from backend.shared.metrics import METRICS
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def _submit_xml_claim(
    client: TestClient,
    token: str,
    *,
    reason: str,
    amount: str,
    spent_date: str,
    category: str,
    merchant: str,
    invoice_number: str,
) -> dict:
    fid = _upload_xml(client, token, invoice_number, amount, item_name="服务费", merchant=merchant)
    resp = client.post(
        "/api/claims",
        headers=_auth(token),
        json={
            "reason": reason,
            "lines": [
                {
                    "amount": amount,
                    "spent_date": spent_date,
                    "category": category,
                    "merchant": merchant,
                    "city": "上海",
                    "invoice_code": "033002600111",
                    "invoice_number": invoice_number,
                    "file_id": fid,
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_sql_pushdown_indexes_and_explain_query_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        e012 = _login(client, "e012@example.com")
        e020 = _login(client, "e020@example.com")
        fin = _login(client, "e003@example.com")

        c1 = _submit_xml_claim(
            client,
            e012,
            reason="二月加班餐饮",
            amount="80.00",
            spent_date="2026-02-15",
            category="餐饮",
            merchant="星海餐厅",
            invoice_number="88910001",
        )
        c2 = _submit_xml_claim(
            client,
            e020,
            reason="三月客户拜访打车",
            amount="120.00",
            spent_date="2026-03-11",
            category="交通",
            merchant="滴滴出行",
            invoice_number="88910002",
        )
        no_inv = client.post(
            "/api/claims",
            headers=_auth(e012),
            json={
                "reason": "三月偏远区无票补贴交通",
                "lines": [
                    {
                        "amount": "25.00",
                        "spent_date": "2026-03-14",
                        "category": "交通",
                        "merchant": "乡间客运",
                        "city": "上海",
                        "no_invoice": True,
                        "explanation": "偏远地区无法开票",
                    }
                ],
            },
        )
        assert no_inv.status_code == 201, no_inv.text

        # 验证无票额度 SQL SUM 下推准确计入 25.00
        q_resp = client.get("/api/quota?year=2026", headers=_auth(e012))
        assert q_resp.status_code == 200
        assert q_resp.json()["used"] == "25.00"

        # 验证 /api/claims 与 /api/claims/search SQL 分页 + X-Total-Count + 多条件过滤
        mine_p1 = client.get("/api/claims?limit=1&offset=0", headers=_auth(e012))
        assert mine_p1.status_code == 200
        assert mine_p1.headers.get("X-Total-Count") == "2"
        assert len(mine_p1.json()) == 1

        mgr_rd = _login(client, "e010@example.com")
        s_resp = client.get("/api/claims/search?month=2026-02&q=星海餐厅", headers=_auth(mgr_rd))
        assert s_resp.status_code == 200
        assert s_resp.headers.get("X-Total-Count") == "1"
        assert s_resp.json()[0]["id"] == c1["id"]

        # 验证 spend_summary SQL GROUP BY 聚合结果准确
        sum_resp = client.get("/api/finance/summary?month=2026-03", headers=_auth(fin))
        assert sum_resp.status_code == 200
        body = sum_resp.json()
        assert body["available_months"] == ["2026-02", "2026-03"]
        dept_map = {item["name"]: item["amount"] for item in body["department"]}
        assert dept_map.get("研发部") == "25.00"
        assert dept_map.get("销售部") == "120.00"
        assert {item["department_id"] for item in body["teams"]} == {"D-RD", "D-SALES"}
        assert c2["id"]  # keep lint clean

        # 检查 SQLite EXPLAIN QUERY PLAN 使用复合索引而非全表扫描
        with enterprise.state.factory() as db:
            p1 = db.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM claims "
                    "WHERE department_id = 'D-RD' AND spend_month = '2026-03' AND status != 'draft'"
                )
            ).fetchall()
            p2 = db.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT COALESCE(SUM(amount_fen), 0) FROM claim_lines "
                    "WHERE employee_id = 'E012' AND no_invoice = 1 AND claim_status IN ('mgr_review') "
                    "AND spent_date LIKE '2026%'"
                )
            ).fetchall()
            p1_text = " ".join(str(row[-1]) for row in p1)
            p2_text = " ".join(str(row[-1]) for row in p2)
            assert "USING INDEX" in p1_text or "USING COVERING INDEX" in p1_text, p1_text
            assert "USING INDEX" in p2_text or "USING COVERING INDEX" in p2_text, p2_text


def test_cache_singleflight_and_write_invalidation(monkeypatch, tmp_path):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    cache = CacheClient(MemoryCacheBackend(), name="unit-sf")
    loader_calls = 0
    counter_lock = threading.Lock()
    barrier = threading.Barrier(20)

    def slow_loader() -> dict:
        nonlocal loader_calls
        time.sleep(0.05)
        with counter_lock:
            loader_calls += 1
        return {"value": 42}

    results: list[dict] = []
    res_lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=5)
        val = cache.get_or_load("hot:key", 60, slow_loader)
        with res_lock:
            results.append(val)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(results) == 20
    assert all(r["value"] == 42 for r in results)
    assert loader_calls == 1
    assert cache.stats()["singleflight_waits"] >= 1

    # 端到端集成测试：Cache-Aside 命中 + 写入精准失效
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        e012 = _login(client, "e012@example.com")
        fin = _login(client, "e003@example.com")
        adm = _login(client, "admin@example.com")

        # 连续两次读取财务汇总 -> 第 1 次 miss，第 2 次 hit
        r1 = client.get("/api/finance/summary", headers=_auth(fin))
        assert r1.status_code == 200
        stats_after_1 = enterprise.state.cache.stats()
        r2 = client.get("/api/finance/summary", headers=_auth(fin))
        assert r2.status_code == 200
        stats_after_2 = enterprise.state.cache.stats()
        assert stats_after_2["hits"] > stats_after_1["hits"]
        assert stats_after_2["misses"] == stats_after_1["misses"]

        # 提交一笔新单据 -> summary 缓存立即失效，重查拿到新金额
        _submit_xml_claim(
            client,
            e012,
            reason="缓存失效测试餐",
            amount="90.00",
            spent_date="2026-03-18",
            category="餐饮",
            merchant="测试食堂",
            invoice_number="88920001",
        )
        r3 = client.get("/api/finance/summary", headers=_auth(fin))
        assert r3.status_code == 200
        dept_map = {item["name"]: item["amount"] for item in r3.json()["department"]}
        assert dept_map.get("研发部") == "90.00"

        # 修改制度 -> policy:effective 缓存失效，立即读到新阈值
        pol = client.get("/api/admin/policy", headers=_auth(adm)).json()
        pol["rules"]["investigation_threshold"] = "2500.00"
        pol["confirm"] = True
        upd = client.post("/api/admin/policy", headers=_auth(adm), json=pol)
        assert upd.status_code == 200
        pol2 = client.get("/api/admin/policy", headers=_auth(adm)).json()
        assert pol2["rules"]["investigation_threshold"] == "2500.00"


def test_circuit_breaker_and_agent_fast_fail(monkeypatch, tmp_path):
    now = 100.0

    def clock() -> float:
        return now

    cb = CircuitBreaker("test_llm", failure_threshold=3, recovery_timeout=10.0, clock=clock)
    assert cb.state == "closed"

    for _ in range(3):
        cb.allow_request()
        cb.record_failure()
    assert cb.state == "open"

    try:
        cb.allow_request()
        raise AssertionError("expected CircuitOpenError")
    except CircuitOpenError:
        pass

    # 时间推移超过 recovery_timeout -> 进入 half_open，成功后恢复 closed
    now += 11.0
    assert cb.state == "half_open"
    cb.allow_request()
    cb.record_success()
    assert cb.state == "closed"

    # 验证 Agent 在熔断器 Open 时 0ms 快速降级（不调用底层模型）
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-test-key")
    llm_calls = 0

    async def failing_run(*_args, **_kwargs):
        nonlocal llm_calls
        llm_calls += 1
        raise TimeoutError("simulated upstream timeout")

    monkeypatch.setattr(investigate, "_run", failing_run)

    agent_cb = CircuitBreaker("isolated_agent_cb", failure_threshold=2, recovery_timeout=60.0)
    base_case = {
        "employee_id": "E012",
        "claim_id": "c-cb-test",
        "adapters_disabled": [],
        "claim": {"reason": "加班餐", "lines": []},
        "context": {},
        "investigation_round": 1,
    }
    for _ in range(2):
        judged = {
            "prediction": {"layer1_rejected": False, "fast_path": False, "risk": "medium", "status": "mgr_review"},
            "evidence_chain": [],
            "flags": ["spacetime_conflict"],
        }
        res = investigate.apply_investigation(dict(base_case), judged, breaker=agent_cb)
        assert res["model"] == "failed"

    assert llm_calls == 2
    assert agent_cb.state == "open"

    judged_open = {
        "prediction": {"layer1_rejected": False, "fast_path": False, "risk": "medium", "status": "mgr_review"},
        "evidence_chain": [],
        "flags": ["spacetime_conflict"],
    }
    res_open = investigate.apply_investigation(dict(base_case), judged_open, breaker=agent_cb)
    assert res_open["model"] == "circuit_open"
    assert llm_calls == 2  # 没有再次发起真实调用
    assert "熔断保护生效" in res_open["evidence_chain"][-1]

    # analytics_agent 共享同一 open 熔断器时也直接走 fallback（model == "circuit_open"）
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise):
        with enterprise.state.factory() as db:
            fin_user = User(id="u-fin", email="fin@x", password_hash="x", employee_id="E003", roles="finance", name="Fin")
            out = analytics_agent.ask_finance_analytics(
                db,
                enterprise.state.company,
                enterprise.state.people,
                actor=fin_user,
                question="各部门花费如何？",
                breaker=agent_cb,
            )
            assert out["model"] == "circuit_open"


def test_trace_id_propagation_and_prometheus_metrics(tmp_path):
    METRICS.reset()
    llm_circuit_breaker().reset()
    enterprise, personal = _apps(tmp_path)

    with TestClient(enterprise) as ent_client:
        custom_tid = "trace-stage9-e2e-12345"
        h1 = ent_client.get("/api/health", headers={"X-Trace-Id": custom_tid})
        assert h1.status_code == 200
        assert h1.headers.get("X-Trace-Id") == custom_tid

        # 访问两个不同 UUID 单号，验证 Prometheus route 归一化避免基数爆炸
        tok = _login(ent_client, "e012@example.com")
        u1 = str(uuid.uuid4())
        u2 = str(uuid.uuid4())
        ent_client.get(f"/api/claims/{u1}", headers=_auth(tok))
        ent_client.get(f"/api/claims/{u2}", headers=_auth(tok))

        ready = ent_client.get("/api/ready")
        assert ready.status_code == 200
        ready_json = ready.json()
        assert "cache" in ready_json
        assert "circuit_breakers" in ready_json

        metrics_resp = ent_client.get("/metrics")
        assert metrics_resp.status_code == 200
        text_body = metrics_resp.text
        assert "http_requests_total{" in text_body
        assert 'route="/api/claims/:id"' in text_body
        assert u1 not in text_body
        assert u2 not in text_body
        assert "http_request_duration_seconds_bucket{" in text_body
        assert "cache_events_total{" in text_body
        assert "circuit_breaker_state{" in text_body

    # 验证个人端响应也注入了 X-Trace-Id 并暴露 /metrics
    with TestClient(personal) as per_client:
        p1 = per_client.get("/api/health", headers={"X-Trace-Id": "per-trace-abc-999"})
        assert p1.status_code == 200
        assert p1.headers.get("X-Trace-Id") == "per-trace-abc-999"
        pm = per_client.get("/metrics")
        assert pm.status_code == 200
        assert 'service="personal"' in pm.text
