"""阶段 10：Agent 技术深度测试（Hybrid RAG、Human-in-the-Loop 情景记忆、Investigator+Critic 双 Agent、SSE 流）。"""

from __future__ import annotations

import json
import threading
import time

from fastapi.testclient import TestClient

from backend.enterprise.agents import investigate
from backend.enterprise.agents.critic import CriticVerdict, should_trigger_critic
from backend.enterprise.agents.event_bus import ClaimEventBus
from backend.enterprise.company_data import load_company
from backend.enterprise.memory import (
    SEED_PRECEDENTS,
    retrieve_similar_memories,
    seed_episodic_memories,
)
from backend.enterprise.models import Claim, ClaimLine, EpisodicMemory
from backend.enterprise.policy_ask import ask_policy
from backend.enterprise.risk.evaluate import judge
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def test_hybrid_rag_policy_retrieval_paraphrases():
    company = load_company()

    coffee = ask_policy("请客户喝咖啡能报销吗", company)
    assert coffee["retrieval_mode"] == "hybrid_bm25_vector_rrf"
    assert coffee["excerpts"]
    assert any("招待" in item["excerpt"] or "差旅" in item["section"] for item in coffee["citations"])

    lost = ask_policy("出差丢票了没拿到发票怎么办", company)
    assert lost["excerpts"]
    assert any("无票" in item["section"] or "无票" in item["excerpt"] for item in lost["citations"])

    split = ask_policy("把大额消费分成多张小票分开开票行吗", company)
    assert split["excerpts"]
    assert any("拆" in item["excerpt"] or "诚信" in item["section"] for item in split["citations"])

    refund = ask_policy("高铁退票手续费能报吗", company)
    assert refund["excerpts"]
    assert any("退票" in item["excerpt"] for item in refund["citations"])

    unrelated = ask_policy("火星移民宇宙飞船门票报销", company)
    assert unrelated["excerpts"] == []
    assert unrelated["citations"] == []


def test_episodic_memory_human_override_and_rbac(monkeypatch, tmp_path):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    enterprise, _ = _apps(tmp_path)

    with TestClient(enterprise) as client:
        with enterprise.state.factory() as db:
            # 幂等写入内置判例
            assert seed_episodic_memories(db) == 0
            assert db.query(EpisodicMemory).count() >= len(SEED_PRECEDENTS)

        e012 = _login(client, "e012@example.com")
        mgr_rd = _login(client, "e010@example.com")
        adm = _login(client, "admin@example.com")

        # E012 提交一笔带高风险标记的单据并人工审批，触发沉淀 override 情景记忆
        fid = _upload_xml(client, e012, "88990011", "380.00", item_name="*办公用品*无线键盘", merchant="得力旗舰店")
        resp = client.post(
            "/api/claims",
            headers=_auth(e012),
            json={
                "reason": "研发临时异地支援住宿",
                "lines": [
                    {
                        "amount": "380.00",
                        "spent_date": "2026-03-14",
                        "category": "住宿",
                        "merchant": "云栖宾馆",
                        "city": "杭州",
                        "invoice_code": "033002600111",
                        "invoice_number": "88990011",
                        "file_id": fid,
                    }
                ],
            },
        )
        assert resp.status_code == 201
        claim_id = resp.json()["id"]

        # 模拟模型原建议“驳回建议”，但经理经核查后人工纠偏批准（human_override）
        with enterprise.state.factory() as db:
            claim = db.get(Claim, claim_id)
            assert claim is not None
            claim.status = "mgr_review"
            claim.risk = "medium"
            pred = json.loads(claim.prediction_json or "{}")
            pred["recommendation"] = "驳回建议"
            pred["flags"] = ["spacetime_conflict"]
            claim.prediction_json = json.dumps(pred, ensure_ascii=False)
            db.query(ClaimLine).filter(ClaimLine.claim_id == claim_id).update({"claim_status": "mgr_review"})
            db.commit()

        dec = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(mgr_rd),
            json={"decision": "approve", "reason": "核实确为紧急赴杭州支持客户", "version": 1, "confirm": True},
        )
        assert dec.status_code == 200

        # 验证已写入 human_override 记忆并能被类似杭州住宿单召回
        with enterprise.state.factory() as db:
            recalled = retrieve_similar_memories(
                db,
                query_text="杭州 住宿 云栖宾馆 紧急支持",
                department_id="D-RD",
                category="住宿",
                rule_flags=["spacetime_conflict"],
                top_k=3,
            )
            assert any(item["is_override"] and "紧急赴杭州支持客户" in item["lesson"] for item in recalled)

        # 验证 /api/memories RBAC：admin 403，manager 仅看本部门
        assert client.get("/api/memories", headers=_auth(adm)).status_code == 403
        mem_resp = client.get("/api/memories", headers=_auth(mgr_rd))
        assert mem_resp.status_code == 200
        mems = mem_resp.json()
        assert any(m["claim_id"] == claim_id and m["is_override"] for m in mems)


def test_investigator_critic_revision_loop_and_escalation():
    company = load_company()

    # 低风险单不触发 Critic
    low_case = {
        "employee_id": "E012",
        "claim_id": "c-low-01",
        "adapters_disabled": [],
        "claim": {"reason": "加班打车", "lines": [{"amount": "45.00", "category": "交通", "city": "上海"}]},
    }
    low_judged = {"prediction": {"risk": "low"}, "flags": []}
    low_report = investigate.InvestigationReport(
        risk="low",
        recommendation="通过建议",
        summary="正常市内加班打车",
        disambiguated=False,
    )
    assert should_trigger_critic(low_case, low_judged, low_report) == (False, "")

    # 跨城消歧高敏单：第 1 轮 Investigator 漏调工具 + 伪造 ID，触发 Critic 退回修订，第 2 轮补查通过
    disambig_case = {
        "employee_id": "E012",
        "claim_id": "c-dis-rev-01",
        "adapters_disabled": [],
        "claim": {
            "reason": "杭州客户现场支持住宿",
            "reason_tags": ["异地出差"],
            "lines": [
                {
                    "amount": "360.00",
                    "spent_date": "2026-03-14",
                    "category": "住宿",
                    "quantity": 1,
                    "merchant": "西溪云栖酒店",
                    "city": "杭州",
                    "no_invoice": False,
                    "primary_voucher": {"id": "v-rev-01", "kind": "einvoice_xml", "trust": "L1", "stated_amount": "360.00"},
                }
            ],
        },
        "context": {
            "history": [],
            "occupied_invoices": [],
            "invoice_verify": [],
            "receipt_similarity": [],
            "attendance": [{"id": "att-1", "date": "2026-03-14", "city": "上海"}],
            "travel_orders": [{"id": "tr-hz-01", "city": "杭州", "start": "2026-03-14", "end": "2026-03-15"}],
            "calendar": [{"id": "cal-hz-01", "date": "2026-03-14", "city": "杭州"}],
            "crm_lookup": None,
        },
    }
    judged = judge(disambig_case, company)
    calls = 0

    def mock_investigator(case: dict, _judged: dict, _company: dict | None):
        nonlocal calls
        calls += 1
        if calls == 1:
            # 第 1 轮故意不写工具记录，导致 deterministic Critic 拦截并触发 revise
            return {
                "risk": "low",
                "recommendation": "通过建议",
                "summary": "初判可消歧",
                "disambiguated": True,
                "disambiguation_evidence_ids": ["tr-hz-01"],
                "evidence_refs": ["tr-hz-01"],
            }
        # 第 2 轮收到 CRITIC_FEEDBACK 后补齐工具轨迹与证据
        assert "critic_feedback" in case
        case.setdefault("tool_trace", []).append({"tool": "query_travel", "input": {}, "output": "tr-hz-01", "latency_ms": 1})
        return {
            "risk": "low",
            "recommendation": "通过建议",
            "summary": "已补充差旅订单核查并确认下午赴杭州出差",
            "disambiguated": True,
            "disambiguation_evidence_ids": ["tr-hz-01"],
            "evidence_refs": ["tr-hz-01", "cal-hz-01"],
        }

    def mock_critic(_case, _judged, _report, det_issues, det_missing):
        return CriticVerdict(
            approved=False if (det_issues or det_missing) else True,
            recommended_action="revise" if (det_issues or det_missing) else "accept",
            issues=det_issues,
            missing_checks=det_missing,
            comment="请补充 query_travel 后再做消歧结论",
        )

    res = investigate.apply_investigation(
        disambig_case,
        judged,
        company=company,
        runner=mock_investigator,
        critic_runner=mock_critic,
        enable_critic=True,
    )
    assert calls == 2
    assert res["disambiguated"] is True
    assert res["prediction"]["risk"] == "low"
    assert res["critic"]["approved"] is True
    assert any(step["tool"] == "critic_review" for step in res["tool_trace"])
    assert any("质检 Critic 复核通过" in line for line in res["evidence_chain"])


def test_sse_stream_endpoint_and_event_bus(monkeypatch, tmp_path):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    bus = ClaimEventBus()
    e1 = bus.publish("claim-x", "agent_started", {"round": 1})
    e2 = bus.publish("claim-x", "tool_call", {"tool": "query_travel", "secret": "token=sk-12345678"})
    assert e1 is not None and e2 is not None
    assert len(bus.history("claim-x")) == 2

    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        e012 = _login(client, "e012@example.com")
        e020 = _login(client, "e020@example.com")

        # 1) 已完成规则分流单据的 SSE：立即返回 snapshot + completed 并结束流
        fid = _upload_xml(client, e012, "88990022", "80.00", item_name="餐饮服务", merchant="星海餐厅")
        c_resp = client.post(
            "/api/claims",
            headers=_auth(e012),
            json={
                "reason": "工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-10",
                        "category": "餐饮",
                        "merchant": "星海餐厅",
                        "city": "上海",
                        "invoice_code": "033002600111",
                        "invoice_number": "88990022",
                        "file_id": fid,
                    }
                ],
            },
        )
        assert c_resp.status_code == 201
        cid = c_resp.json()["id"]

        # RBAC 越权拦截：非同部门 E020 不能订阅
        assert client.get(f"/api/claims/{cid}/stream", headers=_auth(e020)).status_code == 403

        with client.stream("GET", f"/api/claims/{cid}/stream", headers=_auth(e012)) as stream_resp:
            assert stream_resp.status_code == 200
            assert "text/event-stream" in stream_resp.headers.get("content-type", "")
            raw = "".join(stream_resp.iter_text())
            assert "event: snapshot" in raw
            assert "event: completed" in raw

        # 2) checking 中单据的实时 SSE：异步线程推送 tool_call -> completed，前端实时收到
        with enterprise.state.factory() as db:
            row = db.get(Claim, cid)
            assert row is not None
            row.status = "checking"
            db.commit()

        from backend.enterprise.agents.event_bus import AGENT_EVENT_BUS

        AGENT_EVENT_BUS.clear(cid)

        def push_events():
            time.sleep(0.15)
            AGENT_EVENT_BUS.publish(cid, "tool_call", {"tool": "query_similar_cases"})
            time.sleep(0.05)
            AGENT_EVENT_BUS.publish(cid, "completed", {"status": "mgr_review", "risk": "low"})

        t = threading.Thread(target=push_events, daemon=True)
        t.start()
        with client.stream("GET", f"/api/claims/{cid}/stream", headers=_auth(e012)) as live_resp:
            assert live_resp.status_code == 200
            body = "".join(live_resp.iter_text())
            assert "event: snapshot" in body
            assert "event: tool_call" in body
            assert "query_similar_cases" in body
            assert "event: completed" in body
        t.join(timeout=5)
