"""撤回、重提、付款清单、制度问答、绑定码和多端点。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.enterprise.models import Claim
from backend.personal.app import Settings as PersonalSettings
from backend.personal.app import create_app as create_personal
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def _meal(number: str, amount: str = "80.00", category: str = "餐饮", file_id: str = "", spent_date: str = "2026-03-02") -> dict:
    return {
        "reason": "上海工作餐",
        "lines": [
            {
                "amount": amount,
                "spent_date": spent_date,
                "category": category,
                "invoice_number": number,
                "item_name": "餐饮服务",
                "file_id": file_id,
            }
        ],
    }


def test_withdraw_resubmit_export_preview_and_binding(tmp_path, monkeypatch):
    enterprise, personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        employee = _login(client, "e012@example.com")
        preview = client.post("/api/claims/preview", headers=_auth(employee), json=_meal("88004099", "80.00", "招待"))
        assert preview.status_code == 200, preview.text
        assert preview.json()["saved"] is False
        assert preview.json()["status"] == "rejected"
        assert "forbidden_category" in preview.text
        assert client.get("/api/claims", headers=_auth(employee)).json() == []

        asked = client.post("/api/policy/ask", headers=_auth(employee), json={"text": "员工餐饮标准"})
        assert asked.status_code == 200, asked.text
        assert "100.00" in asked.text
        assert client.post("/api/policy/ask", headers=_auth(employee), json={"text": " "}).status_code == 400

        f_4101 = _upload_xml(client, employee, "88004101", "80.00")
        created = client.post("/api/claims", headers=_auth(employee), json=_meal("88004101", file_id=f_4101))
        assert created.status_code == 201, created.text
        claim_id = created.json()["id"]
        assert created.json()["status"] == "mgr_review"

        finance = _login(client, "e003@example.com")
        assert client.get(f"/api/claims/{claim_id}", headers=_auth(finance)).status_code == 403
        assert client.post("/api/finance/exports", headers=_auth(finance), json={"confirm": False}).status_code == 400

        withdrawn = client.post(
            f"/api/claims/{claim_id}/withdraw",
            headers=_auth(employee),
            json={"confirm": True},
        )
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["status"] == "draft"
        reused = client.post("/api/claims", headers=_auth(employee), json=_meal("88004101", file_id=f_4101))
        assert reused.status_code == 201, reused.text
        assert reused.json()["status"] == "mgr_review"
        assert "duplicate_invoice" not in reused.text

        f_4102 = _upload_xml(client, employee, "88004102", "60.00")
        resubmitted = client.post(
            f"/api/claims/{claim_id}/submit",
            headers=_auth(employee),
            json=_meal("88004102", "60.00", file_id=f_4102, spent_date="2026-03-03"),
        )
        assert resubmitted.status_code == 201, resubmitted.text
        assert resubmitted.json()["version"] == 2
        assert resubmitted.json()["status"] == "mgr_review"
        manager = _login(client, "e010@example.com")
        stale = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(manager),
            json={"decision": "approve", "version": 1, "confirm": True},
        )
        assert stale.status_code == 409
        approved = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(manager),
            json={"decision": "approve", "version": 2, "confirm": True},
        )
        assert approved.status_code == 200, approved.text
        assert client.post(
            f"/api/claims/{claim_id}/withdraw",
            headers=_auth(employee),
            json={"confirm": True},
        ).status_code == 409

        finished = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(finance),
            json={"decision": "approve", "version": 2, "confirm": True},
        )
        assert finished.json()["status"] == "approved"
        admin = _login(client, "admin@example.com")
        assert client.post("/api/finance/exports", headers=_auth(admin), json={"confirm": True}).status_code == 403
        exported = client.post("/api/finance/exports", headers=_auth(finance), json={"confirm": True})
        assert exported.status_code == 200, exported.text
        assert exported.json()["count"] == 1
        assert exported.json()["items"][0]["currency"] == "CNY"
        assert exported.json()["items"][0]["department"] == "研发部"
        assert "身份证" not in exported.text
        again = client.post("/api/finance/exports", headers=_auth(finance), json={"confirm": True})
        assert again.json()["count"] == 0
        assert client.get(f"/api/claims/{claim_id}", headers=_auth(employee)).json()["status"] == "archived"

        db = enterprise.state.factory()
        try:
            waiting = db.get(Claim, reused.json()["id"])
            waiting.status = "need_info"
            db.commit()
        finally:
            db.close()
        monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "0")
        replied = client.post(
            f"/api/claims/{reused.json()['id']}/replies",
            headers=_auth(employee),
            json={"text": "已补充行程说明", "confirm": True},
        )
        assert replied.status_code == 200, replied.text
        assert replied.json()["status"] == "checking"
        assert replied.json()["investigation_rounds"] == 1
        final_reply = replied.json()
        for _ in range(25):
            if final_reply["status"] != "checking":
                break
            time.sleep(0.2)
            final_reply = client.get(f"/api/claims/{reused.json()['id']}", headers=_auth(employee)).json()
        assert final_reply["status"] == "mgr_review"
        assert any("员工补充" in line for line in final_reply["evidence_chain"])
        assert client.post(
            f"/api/claims/{claim_id}/replies",
            headers=_auth(employee),
            json={"text": "太晚了", "confirm": True},
        ).status_code == 409

        issued = client.post(
            "/api/admin/binding-codes",
            headers=_auth(admin),
            json={"employee_id": "E012", "confirm": True},
        )
        assert issued.status_code == 200, issued.text
        code = issued.json()["code"]
        f_4103 = _upload_xml(client, employee, "88004103", "80.00")
        pushed = client.post(
            "/api/intake/submissions",
            json={"external_ref": "bind-check-1", "reason": "上海工作餐", "lines": _meal("88004103", file_id=f_4103, spent_date="2026-03-04")["lines"]},
            headers={"Authorization": f"Bearer {code}", "Idempotency-Key": "bind-check-1"},
        )
        assert pushed.status_code == 201, pushed.text
        revoked = client.post(
            f"/api/admin/binding-codes/{issued.json()['id']}/revoke",
            headers=_auth(admin),
            json={"confirm": True},
        )
        assert revoked.status_code == 200
        denied = client.post(
            "/api/intake/submissions",
            json={"external_ref": "bind-check-2", "reason": "上海工作餐", "lines": _meal("88004104")["lines"]},
            headers={"Authorization": f"Bearer {code}", "Idempotency-Key": "bind-check-2"},
        )
        assert denied.status_code == 401

    with TestClient(personal) as person:
        assert person.get("/api/ledger", headers=_auth(employee)).status_code == 401


def test_personal_endpoint_switches_the_next_report(tmp_path):
    seen: dict[str, str] = {}

    def sender(base_url, code, payload, idempotency_key):
        del payload, idempotency_key
        seen["base_url"] = base_url
        seen["code"] = code
        return 201, {"id": "claim-endpoint", "status": "mgr_review", "evidence_chain": []}

    personal = create_personal(
        PersonalSettings(
            database_url="sqlite:///" + (tmp_path / "personal.sqlite").as_posix(),
            jwt_secret="test-jwt-secret-with-32-bytes-min",
            personal_secret="test-personal",
            enterprise_base_url="http://enterprise",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
            allow_private_urls=True,
        ),
        sender=sender,
    )
    with TestClient(personal) as client:
        token = _login(client, "personal@example.com")
        missing = client.post(
            "/api/endpoints",
            headers=_auth(token),
            json={"name": "另一家", "base_url": "http://company-b.example", "code": "bind-zz99", "confirm": False},
        )
        assert missing.status_code == 400
        added = client.post(
            "/api/endpoints",
            headers=_auth(token),
            json={"name": "另一家", "base_url": "http://company-b.example", "code": "bind-zz99", "confirm": True},
        )
        assert added.status_code == 200, added.text
        listed = client.get("/api/endpoints", headers=_auth(token))
        assert "bind-zz99" not in listed.text
        assert listed.json()[0]["code_last4"] == "zz99"
        assert listed.json()[0]["active"] is True
        ledger = client.get("/api/ledger", headers=_auth(token)).json()
        meal = next(item for item in ledger if item["category"] == "餐饮")
        reported = client.post(
            "/api/reports",
            headers=_auth(token),
            json={"item_ids": [meal["id"]], "reason": "上海工作餐"},
        )
        assert reported.status_code == 200, reported.text
        assert seen["base_url"] == "http://company-b.example"
        assert seen["code"] == "bind-zz99"
