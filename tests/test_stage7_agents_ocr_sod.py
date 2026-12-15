"""阶段 7：财务职责分离、Tool Trace 持久化与前端、离线图片/扫描件 OCR + VLM、财务分析助手、T+1 多 Agent 批量审计。"""

from __future__ import annotations

import base64
import importlib.util
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.enterprise.agents.analytics_agent import ask_finance_analytics
from backend.enterprise.agents.batch_audit import run_batch_audit
from backend.enterprise.company_data import employee_map, load_company
from backend.enterprise.models import User
from backend.enterprise.worker import _execute_job, claim_next_job, stop_worker
from backend.shared.extractors import extract_voucher
from backend.shared.extractors.image_extractor import _extract_via_vlm
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def _render_invoice_png_and_scanned_pdf(lines: list[str]) -> tuple[bytes, bytes]:
    """用 PyMuPDF 渲染标准中文清晰票据 PNG，并将纯图嵌入空白 PDF 模拟无文本层扫描件。"""
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=360)
    y = 54
    for text in lines:
        page.insert_text((42, y), text, fontname="china-s", fontsize=16)
        y += 34
    png_bytes = page.get_pixmap(dpi=180).tobytes("png")
    doc.close()

    scan_doc = pymupdf.open()
    scan_page = scan_doc.new_page(width=640, height=360)
    scan_page.insert_image(scan_page.rect, stream=png_bytes)
    scanned_pdf = scan_doc.tobytes()
    scan_doc.close()
    return png_bytes, scanned_pdf


def test_finance_sod_blocks_self_submission_and_filters_queue(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        fin_e003 = _login(client, "e003@example.com")
        fin_e004 = _login(client, "e004@example.com")
        emp = _login(client, "e012@example.com")
        mgr = _login(client, "e010@example.com")
        admin = _login(client, "admin@example.com")

        claim_payload = {
            "reason": "财务自填报销测试",
            "lines": [
                {
                    "amount": "80.00",
                    "spent_date": "2026-03-02",
                    "category": "餐饮",
                    "item_name": "餐饮服务",
                }
            ],
        }
        for token in (fin_e003, fin_e004):
            assert client.post("/api/claims", headers=_auth(token), json=claim_payload).status_code == 403
            assert client.post("/api/claims/drafts", headers=_auth(token), json=claim_payload).status_code == 403
            assert client.post("/api/claims/preview", headers=_auth(token), json=claim_payload).status_code == 403

        fid = _upload_xml(client, emp, "88770011", "80.00")
        created = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "正常员工餐饮",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "item_name": "餐饮服务",
                        "file_id": fid,
                    }
                ],
            },
        )
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        assert client.post(
            f"/api/claims/{cid}/decision",
            headers=_auth(mgr),
            json={"decision": "approve", "version": 1, "confirm": True},
        ).status_code == 200

        q_e003 = client.get("/api/finance/queue", headers=_auth(fin_e003)).json()
        q_e004 = client.get("/api/finance/queue", headers=_auth(fin_e004)).json()
        assert any(row["id"] == cid for row in q_e003)
        assert all(row["id"] != cid for row in q_e004)

        # 管理员切换财务主办为 E004 后，队列应严格跟随新主办人隔离
        assert client.post(
            "/api/admin/delegates",
            headers=_auth(admin),
            json={"level1": "E002", "finance": "E004", "finance_delegate": "E003", "confirm": True},
        ).status_code == 200
        assert all(row["id"] != cid for row in client.get("/api/finance/queue", headers=_auth(fin_e003)).json())
        assert any(row["id"] == cid for row in client.get("/api/finance/queue", headers=_auth(fin_e004)).json())


def test_tool_trace_persisted_on_claim_and_versions(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        stop_worker(enterprise)
        emp = _login(client, "e012@example.com")
        res = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "手工差旅小票待查",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "merchant": "路边餐馆",
                        "city": "上海",
                        "invoice_number": "99008811",
                        "item_name": "工作餐",
                    }
                ],
            },
        )
        assert res.status_code == 201, res.text
        cid = res.json()["id"]
        assert res.json()["status"] == "checking"

        def _fake_runner(case, judged, _company):
            case.setdefault("tool_trace", []).append(
                {
                    "tool": "query_attendance",
                    "input": {"date_filter": "2026-03-02"},
                    "output": '[{"city": "上海"}]',
                    "start_time": "2026-03-02T10:00:00Z",
                    "end_time": "2026-03-02T10:00:01Z",
                    "latency_ms": 12,
                }
            )
            return {
                "risk": "low",
                "recommendation": "人工复核",
                "summary": "已查考勤在上海，手工票号建议复核。",
                "evidence_refs": [],
                "unverified": [],
                "questions": [],
                "disambiguated": False,
                "disambiguation_evidence_ids": [],
                "semantic_findings": [],
            }

        claimed = claim_next_job(enterprise.state.factory, "test-worker")
        assert claimed is not None
        _execute_job(enterprise.state.factory, load_company(), claimed, worker_id="test-worker", runner=_fake_runner)

        detail = client.get(f"/api/claims/{cid}", headers=_auth(emp))
        assert detail.status_code == 200
        body = detail.json()
        assert body["status"] == "mgr_review"
        assert len(body["tool_trace"]) == 1
        assert body["tool_trace"][0]["tool"] == "query_attendance"
        assert body["tool_trace"][0]["latency_ms"] == 12

        versions = client.get(f"/api/claims/{cid}/versions", headers=_auth(emp))
        assert versions.status_code == 200
        assert len(versions.json()[0]["tool_trace"]) == 1


@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr_onnxruntime") is None,
    reason="rapidocr-onnxruntime not installed",
)
def test_offline_image_ocr_scanned_pdf_and_vlm_fallback(tmp_path, monkeypatch):
    png_raw, scanned_pdf = _render_invoice_png_and_scanned_pdf(
        [
            "电子发票（普通发票）",
            "发票号码：26312000000033445566",
            "开票日期：2026-03-18",
            "销售方名称：杭州西湖商务酒店",
            "价税合计（小写） ¥188.00",
        ]
    )

    img_res = extract_voucher(png_raw, filename="receipt.png")
    assert img_res is not None
    assert img_res.kind == "invoice_image"
    assert img_res.trust == "L2"
    assert img_res.extractor == "image_rapidocr"
    assert img_res.amount == "188.00"
    assert img_res.invoice_number == "26312000000033445566"

    pdf_res = extract_voucher(scanned_pdf, filename="scanned.pdf")
    assert pdf_res is not None
    assert pdf_res.kind == "invoice_pdf"
    assert pdf_res.extractor == "pdf_scanned_ocr"
    assert pdf_res.amount == "188.00"

    corrupted = extract_voucher(b"\x89PNG\r\n\x1a\nfake", filename="broken.png")
    assert corrupted is not None
    assert corrupted.confidence == "none"
    assert corrupted.extractor == "image_invalid"

    # 上传 OCR 为 188.00 的图片但表单填 288.00：绝不 Layer1 硬驳回，改为在证据链明确提示人工核对
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "hotel.png", "content_base64": base64.b64encode(png_raw).decode()},
        )
        assert up.status_code == 200
        assert up.json()["recognized"]["amount"] == "188.00"

        submitted = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "酒店住宿发票图片",
                "lines": [
                    {
                        "amount": "288.00",
                        "spent_date": "2026-03-18",
                        "category": "住宿",
                        "merchant": "西湖商务酒店",
                        "city": "上海",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert submitted.status_code == 201, submitted.text
        claim = submitted.json()
        assert claim["status"] == "checking"
        assert claim["risk"] == "medium"
        assert claim["fast_path"] is False
        pv = claim["lines"][0]["primary_voucher"]
        assert pv["ocr_amount"] == "188.00"
        assert pv["ocr_amount_mismatch"] is True
        assert any("OCR 票面与申报不一致" in line for line in claim["evidence_chain"])
        assert any("OCR 识别金额与申报金额不一致" in line for line in claim["evidence_chain"])

    # 可插拔 VLM 兜底测试（Mock HTTP 响应）
    monkeypatch.setenv("EXPENSE_VLM_API_KEY", "test-key")
    monkeypatch.setenv("EXPENSE_VLM_MODEL", "qwen-vl-plus")
    fake_resp = SimpleNamespace(
        status_code=200,
        json=lambda: {
            "choices": [
                {
                    "message": {
                        "content": '{"invoice_number":"88112233","invoice_code":"","amount":"96.50",'
                        '"issue_date":"2026-03-19","seller":"滴滴出行","item_name":"客运服务","travel_route":"虹桥 -> 陆家嘴"}'
                    }
                }
            ]
        },
    )
    vlm_out = _extract_via_vlm(b"\x89PNG\r\n\x1a\n", "image/png", http_post=lambda *_a, **_kw: fake_resp)
    assert vlm_out is not None
    assert vlm_out.extractor == "image_vlm"
    assert vlm_out.amount == "96.50"
    assert vlm_out.travel_route == "虹桥 -> 陆家嘴"


def test_finance_analytics_copilot_rbac_and_grounding(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        mgr = _login(client, "e010@example.com")
        fin = _login(client, "e003@example.com")

        fid = _upload_xml(client, emp, "88770022", "80.00")
        created = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "研发团队加班工作餐",
                "lines": [{"amount": "80.00", "spent_date": "2026-03-02", "category": "餐饮", "file_id": fid}],
            },
        )
        real_id = created.json()["id"]
        assert client.post(
            f"/api/claims/{real_id}/decision",
            headers=_auth(mgr),
            json={"decision": "approve", "version": 1, "confirm": True},
        ).status_code == 200

        assert client.post(
            "/api/finance/ask",
            headers=_auth(emp),
            json={"question": "公司花了多少钱"},
        ).status_code == 403

        mgr_res = client.post(
            "/api/finance/ask",
            headers=_auth(mgr),
            json={"question": "看看销售部花销", "department_id": "D-SALES"},
        )
        assert mgr_res.status_code == 200
        assert mgr_res.json()["scope_department"] == "D-RD"

        fin_res = client.post(
            "/api/finance/ask",
            headers=_auth(fin),
            json={"question": "总结全公司餐饮分布和风险单据"},
        )
        assert fin_res.status_code == 200, fin_res.text
        body = fin_res.json()
        assert body["scope_department"] == "ALL"
        assert len(body["tool_trace"]) >= 1

        # 代码级防幻觉：强行拦截不存在的单号
        with enterprise.state.factory() as db:
            fin_user = db.scalars(select(User).where(User.email == "e003@example.com")).first()
            assert fin_user is not None
            grounded = ask_finance_analytics(
                db,
                load_company(),
                employee_map(load_company()),
                actor=fin_user,
                question="列举重点单号",
                runner=lambda _ctx: {
                    "answer": "已锁定重点单据。",
                    "highlights": ["重点餐饮"],
                    "cited_claim_ids": [real_id, "hallucinated-claim-999"],
                },
            )
            assert grounded["cited_claim_ids"] == [real_id]


def test_batch_audit_multi_agent_parallel_degradation_and_grounding(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp_rd = _login(client, "e012@example.com")
        emp_sales = _login(client, "e020@example.com")
        fin = _login(client, "e003@example.com")
        auditor = _login(client, "auditor@example.com")
        admin = _login(client, "admin@example.com")

        c1 = client.post(
            "/api/claims",
            headers=_auth(emp_rd),
            json={
                "reason": "研发商务餐",
                "lines": [
                    {
                        "amount": "90.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "merchant": "星海高档酒楼",
                        "city": "上海",
                        "invoice_number": "77001101",
                    }
                ],
            },
        )
        c2 = client.post(
            "/api/claims",
            headers=_auth(emp_sales),
            json={
                "reason": "销售招待",
                "lines": [
                    {
                        "amount": "180.00",
                        "spent_date": "2026-03-02",
                        "category": "招待",
                        "merchant": "星海高档酒楼",
                        "city": "上海",
                        "invoice_number": "77001102",
                    }
                ],
            },
        )
        id1 = c1.json()["id"]
        id2 = c2.json()["id"]

        # 权限检查：仅 auditor 和 finance 可触发/查询
        assert client.post("/api/audit/batch-runs", headers=_auth(emp_rd), json={}).status_code == 403
        assert client.post("/api/audit/batch-runs", headers=_auth(admin), json={}).status_code == 403
        assert client.get("/api/audit/batch-runs", headers=_auth(emp_rd)).status_code == 403

        # 模拟：cross 切片正常返回含虚假 ID 线索，D-RD 切片超时异常，其余切片正常
        def _slice_runner(slice_obj: dict) -> dict:
            if slice_obj["slice_id"] == "dept:D-RD":
                raise RuntimeError("simulated slice timeout")
            if slice_obj["slice_id"] == "cross:shared_merchants":
                return {
                    "findings": [
                        {
                            "title": "跨部门同商户星海高档酒楼聚簇",
                            "severity": "high",
                            "category": "跨人同商户",
                            "department": "跨部门同商户聚类",
                            "description": "发现不同部门员工同日集中于同一酒楼消费。",
                            "claim_ids": [id1, id2, "fake-hallucinated-id"],
                        }
                    ]
                }
            return {"findings": []}

        with enterprise.state.factory() as db:
            report = run_batch_audit(
                db,
                load_company(),
                employee_map(load_company()),
                triggered_by="auditor@example.com",
                slice_runner=_slice_runner,
            )

        assert report["status"] == "partial"
        assert report["departments_scanned"] >= 2
        degraded = [s for s in report["slices"] if s["slice_id"] == "dept:D-RD"]
        assert degraded and degraded[0]["status"] == "degraded"

        cross_findings = [f for f in report["findings"] if f["title"] == "跨部门同商户星海高档酒楼聚簇"]
        assert len(cross_findings) == 1
        assert cross_findings[0]["claim_ids"] == [id1, id2]
        assert cross_findings[0]["involved_amount"] == "270.00"

        # 审计员与财务均可查询持久化的批量审计报告，且通过 API 也能触发离线跑批
        listed = client.get("/api/audit/batch-runs", headers=_auth(auditor))
        assert listed.status_code == 200
        assert any(r["id"] == report["id"] for r in listed.json())
        fetched = client.get(f"/api/audit/batch-runs/{report['id']}", headers=_auth(fin))
        assert fetched.status_code == 200
        assert fetched.json()["findings_count"] == report["findings_count"]

        triggered = client.post("/api/audit/batch-runs", headers=_auth(fin), json={"month": "2026-03"})
        assert triggered.status_code == 200
        assert triggered.json()["claims_scanned"] >= 2
