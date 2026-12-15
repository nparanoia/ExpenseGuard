"""完整页面依赖的草稿、驳回原因、导入和角色入口。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def test_draft_reject_reason_import_and_admin_pages(tmp_path):
    enterprise, personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        employee = _login(client, "e012@example.com")
        drafted = client.post(
            "/api/claims/drafts",
            headers=_auth(employee),
            json={
                "reason": "草稿午餐",
                "lines": [
                    {
                        "amount": "30.00",
                        "spent_date": "2026-03-18",
                        "category": "餐饮",
                        "invoice_number": "88008101",
                        "item_name": "餐饮服务",
                    }
                ],
            },
        )
        assert drafted.status_code == 200, drafted.text
        assert drafted.json()["status"] == "draft"
        manager = _login(client, "e010@example.com")
        assert all(item["id"] != drafted.json()["id"] for item in client.get("/api/approvals", headers=_auth(manager)).json())

        file_id = _upload_xml(client, employee, "88008102", "80.00")
        submitted = client.post(
            "/api/claims",
            headers=_auth(employee),
            json={
                "reason": "上海工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "88008102",
                        "item_name": "餐饮服务",
                        "file_id": file_id,
                    }
                ],
            },
        )
        claim_id = submitted.json()["id"]
        rejected = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(manager),
            json={"decision": "reject", "reason": "缺少参会说明", "version": 1, "confirm": True},
        )
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["reject_reason"] == "缺少参会说明"
        assert "需确认业务知情" not in rejected.json()["summary"]
        assert client.get("/api/finance/queue", headers=_auth(employee)).status_code == 403
        assert client.get("/api/admin/employees", headers=_auth(employee)).status_code == 403
        admin = _login(client, "admin@example.com")
        assert client.get("/api/admin/delegates", headers=_auth(admin)).json()["finance"] == "E003"
        assert client.get(f"/api/claims/{claim_id}", headers=_auth(admin)).status_code == 403

    with TestClient(personal) as person:
        token = _login(person, "personal@example.com")
        imported = person.post("/api/imports", headers=_auth(token), json={"source": "einvoice", "confirm": True})
        assert imported.status_code == 200, imported.text
        assert imported.json()[0]["trust"] == "L1"
        assert imported.json()[0]["source_label"] == "数电归集"
        again = person.post("/api/imports", headers=_auth(token), json={"source": "einvoice", "confirm": True})
        assert again.json() == []
