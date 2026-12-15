"""阶段 1B：零信任 XML 凭证、文件鉴权与防篡改、不可变版本快照、结构化事由、按日限额与动态制度问答。"""

from __future__ import annotations

import base64
import time

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.enterprise.models import Department, Employee
from tests.test_iteration1 import _apps, _auth, _einvoice_xml_bytes, _login, _upload_xml


def test_zero_trust_voucher_classification_and_xml_tamper_detection(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")

        # 1. 纯手填发票号（无真实电子票据）-> 零信任降为 L3，禁走快速通道
        manual = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "手填票号工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "88009401",
                        "item_name": "餐饮服务",
                    }
                ],
            },
        )
        assert manual.status_code == 201, manual.text
        assert manual.json()["fast_path"] is False
        assert manual.json()["status"] == "checking"
        assert manual.json()["lines"][0]["primary_voucher"]["trust"] == "L3"

        # 2. 真实数电 XML 且金额一致 -> L1 + 快速通道
        xml_id = _upload_xml(client, emp, "88009402", "80.00")
        ok_xml = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "数电工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-03",
                        "category": "餐饮",
                        "invoice_number": "88009402",
                        "file_id": xml_id,
                    }
                ],
            },
        )
        assert ok_xml.status_code == 201, ok_xml.text
        assert ok_xml.json()["fast_path"] is True
        assert ok_xml.json()["status"] == "mgr_review"
        assert ok_xml.json()["lines"][0]["primary_voucher"]["trust"] == "L1"

        # 3. XML 票面金额 80.00 与申报金额 90.00 不符 -> Layer 1 拦截 amount_mismatch
        xml_mismatch_id = _upload_xml(client, emp, "88009403", "80.00")
        tampered = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "篡改申报金额",
                "lines": [
                    {
                        "amount": "90.00",
                        "spent_date": "2026-03-04",
                        "category": "餐饮",
                        "invoice_number": "88009403",
                        "file_id": xml_mismatch_id,
                    }
                ],
            },
        )
        assert tampered.status_code == 201, tampered.text
        assert tampered.json()["status"] == "rejected"
        assert any("amount_mismatch" in line for line in tampered.json()["evidence_chain"])

        # 4. XXE 实体/DTD 注入 XML -> 400 拦截
        xxe_b64 = base64.b64encode(b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><Invoice/>').decode()
        xxe_resp = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "xxe.xml", "content_base64": xxe_b64},
        )
        assert xxe_resp.status_code == 400

        # 5. 伪装成 .xml 的纯文本不能白嫖 L1
        fake_xml_b64 = base64.b64encode(b"this is just plain text pretending to be xml").decode()
        fake_up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "fake.xml", "content_base64": fake_xml_b64},
        )
        assert fake_up.status_code == 200
        assert fake_up.json()["media_type"] == "text/plain"
        fake_claim = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "伪装XML",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-05",
                        "category": "餐饮",
                        "invoice_number": "88009404",
                        "file_id": fake_up.json()["id"],
                    }
                ],
            },
        )
        assert fake_claim.json()["fast_path"] is False
        assert fake_claim.json()["lines"][0]["primary_voucher"]["trust"] == "L3"

        # 6. 真实 PDF 附件 + 发票号 -> L2 + 可走快速通道
        pdf_b64 = base64.b64encode(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n").decode()
        pdf_up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "receipt.pdf", "content_base64": pdf_b64},
        )
        assert pdf_up.status_code == 200
        pdf_claim = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "PDF行程单",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-06",
                        "category": "餐饮",
                        "invoice_number": "88009405",
                        "file_id": pdf_up.json()["id"],
                    }
                ],
            },
        )
        assert pdf_claim.status_code == 201
        assert pdf_claim.json()["lines"][0]["primary_voucher"]["trust"] == "L2"
        assert pdf_claim.json()["fast_path"] is True


def test_file_download_authorization_and_sha256_integrity(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        raw_xml = _einvoice_xml_bytes("88009450", "80.00")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "88009450.xml", "content_base64": base64.b64encode(raw_xml).decode()},
        )
        file_id = up.json()["id"]
        client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "上海工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "88009450",
                        "file_id": file_id,
                    }
                ],
            },
        )

        # 本人、直属经理、审计可读
        for email in ("e012@example.com", "e010@example.com", "auditor@example.com"):
            tok = _login(client, email)
            dl = client.get(f"/api/files/{file_id}", headers=_auth(tok))
            assert dl.status_code == 200
            assert dl.content == raw_xml
            assert dl.headers["X-File-SHA256"] == up.json()["sha256"]

        # 管理员、外部门员工禁止读取
        for email in ("admin@example.com", "e020@example.com"):
            tok = _login(client, email)
            assert client.get(f"/api/files/{file_id}", headers=_auth(tok)).status_code == 403

        # 磁盘文件被篡改后触发 SHA-256 校验报警 409
        (tmp_path / "enterprise-uploads" / file_id).write_bytes(b"corrupted-bytes")
        assert client.get(f"/api/files/{file_id}", headers=_auth(emp)).status_code == 409


def test_personal_client_uploads_real_xml_via_intake_files_to_reach_l1(tmp_path):
    enterprise, personal = _apps(tmp_path)
    with TestClient(enterprise), TestClient(personal) as person:
        token = _login(person, "personal@example.com")
        raw_xml = _einvoice_xml_bytes("88009501", "80.00")
        rec = person.post(
            "/api/ledger/recognize",
            headers=_auth(token),
            json={"filename": "einvoice.xml", "content_base64": base64.b64encode(raw_xml).decode()},
        )
        assert rec.status_code == 200
        item = person.post(
            "/api/ledger",
            headers=_auth(token),
            json={
                "amount": "80.00",
                "spent_date": "2026-03-02",
                "category": "餐饮",
                "merchant": "星海餐厅",
                "note": "加班工作餐",
                "invoice_number": "88009501",
                "item_name": "餐饮服务",
                "source": "ocr",
                "attachment": rec.json()["attachment"],
                "attachment_filename": "einvoice.xml",
            },
        )
        assert item.status_code == 200

        reported = person.post(
            "/api/reports",
            headers=_auth(token),
            json={"item_ids": [item.json()["id"]], "reason_tags": ["加班餐/交通"]},
        )
        assert reported.status_code == 200, reported.text
        ent_claim = reported.json()["enterprise"]
        assert ent_claim["status"] == "mgr_review"
        assert ent_claim["fast_path"] is True
        assert ent_claim["reason_tags"] == ["加班餐/交通"]
        assert ent_claim["lines"][0]["primary_voucher"]["trust"] == "L1"


def test_immutable_claim_versions_preserve_rejected_and_approved_snapshots(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        mgr = _login(client, "e010@example.com")
        fin = _login(client, "e003@example.com")
        admin = _login(client, "admin@example.com")

        f1 = _upload_xml(client, emp, "88009601", "80.00")
        c1 = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "第一版餐饮",
                "lines": [
                    {"amount": "80.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009601", "file_id": f1}
                ],
            },
        ).json()
        claim_id = c1["id"]
        client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(mgr),
            json={"decision": "reject", "reason": "金额有误", "version": 1, "confirm": True},
        )

        f2 = _upload_xml(client, emp, "88009602", "60.00")
        c2 = client.post(
            f"/api/claims/{claim_id}/submit",
            headers=_auth(emp),
            json={
                "reason": "第二版餐饮",
                "lines": [
                    {"amount": "60.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009602", "file_id": f2}
                ],
            },
        ).json()
        assert c2["version"] == 2
        client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(mgr),
            json={"decision": "approve", "version": 2, "confirm": True},
        )
        client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(fin),
            json={"decision": "approve", "version": 2, "confirm": True},
        )

        assert client.get(f"/api/claims/{claim_id}/versions", headers=_auth(admin)).status_code == 403
        versions = client.get(f"/api/claims/{claim_id}/versions", headers=_auth(emp)).json()
        assert len(versions) == 2
        assert versions[0]["version"] == 1
        assert versions[0]["total"] == "80.00"
        assert versions[0]["approvals"][0]["decision"] == "reject"
        assert versions[0]["approvals"][0]["reason"] == "金额有误"
        assert versions[1]["version"] == 2
        assert versions[1]["total"] == "60.00"
        assert [a["stage"] for a in versions[1]["approvals"]] == ["level1", "level2"]


def test_structured_reason_tags_and_client_name_trigger_entertainment_check(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        mgr = _login(client, "e010@example.com")
        bad_tag = client.post(
            "/api/claims",
            headers=_auth(mgr),
            json={
                "reason_tags": ["不存在的标签"],
                "lines": [{"amount": "80.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009701"}],
            },
        )
        assert bad_tag.status_code == 400

        f_xml = _upload_xml(client, mgr, "88009702", "500.00", item_name="餐饮服务")
        created = client.post(
            "/api/claims",
            headers=_auth(mgr),
            json={
                "reason": "",
                "reason_tags": ["客户招待"],
                "client_name": "虚构客户",
                "lines": [
                    {
                        "amount": "500.00",
                        "spent_date": "2026-03-02",
                        "category": "招待",
                        "invoice_number": "88009702",
                        "file_id": f_xml,
                    }
                ],
            },
        )
        assert created.status_code == 201, created.text
        claim_id = created.json()["id"]
        assert created.json()["status"] == "checking"
        assert created.json()["client_name"] == "虚构客户"

        final = created.json()
        for _ in range(25):
            if final["status"] != "checking":
                break
            time.sleep(0.2)
            final = client.get(f"/api/claims/{claim_id}", headers=_auth(mgr)).json()
        assert final["risk"] == "high"
        assert any("虚构招待" in line for line in final["evidence_chain"])


def test_per_day_aggregate_limit_and_dynamic_year_no_invoice_quota(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")

        # 1. 同单同日两条 60.00 餐饮（单条<=100，合起来 120>100）-> 拦截 over_standard
        f1 = _upload_xml(client, emp, "88009801", "60.00")
        f2 = _upload_xml(client, emp, "88009802", "60.00")
        same_claim = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "同日两餐",
                "lines": [
                    {"amount": "60.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009801", "file_id": f1},
                    {"amount": "60.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009802", "file_id": f2},
                ],
            },
        )
        assert same_claim.json()["status"] == "rejected"
        assert any("over_standard" in line for line in same_claim.json()["evidence_chain"])

        # 2. 跨单同日累计超 100 -> 第二单拦截 over_standard
        f3 = _upload_xml(client, emp, "88009803", "60.00")
        f4 = _upload_xml(client, emp, "88009804", "50.00")
        first = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "午餐",
                "lines": [
                    {"amount": "60.00", "spent_date": "2026-03-05", "category": "餐饮", "invoice_number": "88009803", "file_id": f3}
                ],
            },
        )
        assert first.json()["status"] == "mgr_review"
        second = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "晚餐",
                "lines": [
                    {"amount": "50.00", "spent_date": "2026-03-05", "category": "餐饮", "invoice_number": "88009804", "file_id": f4}
                ],
            },
        )
        assert second.json()["status"] == "rejected"
        assert any("over_standard" in line for line in second.json()["evidence_chain"])

        # 3. 2025 年无票单据按自然年分桶，不占用 2026 年额度
        ni_2025 = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "2025年加班打车",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2025-12-20",
                        "category": "交通",
                        "no_invoice": True,
                        "explanation": "去年临时打车，主管知情",
                    }
                ],
            },
        )
        assert ni_2025.status_code == 201
        q2025 = client.get("/api/quota", headers=_auth(emp), params={"year": "2025"}).json()
        q2026 = client.get("/api/quota", headers=_auth(emp), params={"year": "2026"}).json()
        assert q2025["used"] == "80.00"
        assert q2026["used"] == "0.00"


def test_org_tables_seeded_and_policy_ask_reflects_updated_policy(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        db = enterprise.state.factory()
        try:
            assert db.scalar(select(func.count()).select_from(Department)) == 5
            assert db.scalar(select(func.count()).select_from(Employee)) == 50
        finally:
            db.close()

        admin = _login(client, "admin@example.com")
        policy = client.get("/api/admin/policy", headers=_auth(admin)).json()
        policy["confirm"] = True
        policy["standards"]["员工"]["餐饮"] = "55.00"
        assert client.post("/api/admin/policy", headers=_auth(admin), json=policy).status_code == 200

        emp = _login(client, "e012@example.com")
        asked = client.post("/api/policy/ask", headers=_auth(emp), json={"text": "员工餐饮标准"})
        assert asked.status_code == 200
        assert "55.00" in asked.text
        assert "100.00" not in asked.text
