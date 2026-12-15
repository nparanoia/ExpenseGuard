"""阶段 1A：安全底座（Argon2 盐/JWT 域/Refresh 轮换/中文脱敏/SSRF/防抢占）与核心 Bug 回归测试。"""

from __future__ import annotations

import socket

from fastapi.testclient import TestClient

from backend.enterprise.app import Settings as EnterpriseSettings
from backend.enterprise.app import create_app as create_enterprise
from backend.enterprise.security import hash_password, verify_password
from backend.personal.app import Settings as PersonalSettings
from backend.personal.app import create_app as create_personal
from backend.shared.redact import redact_obj, redact_text
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def _sqlite(path) -> str:
    return "sqlite:///" + path.as_posix()


def test_argon2_salts_are_unique_and_corrupted_hash_does_not_crash():
    h1 = hash_password("same-password-123")
    h2 = hash_password("same-password-123")
    assert h1 != h2
    assert verify_password("same-password-123", h1) is True
    assert verify_password("same-password-123", h2) is True
    assert verify_password("same-password-123", "not-a-valid-argon2-hash") is False


def test_jwt_issuer_and_audience_isolation_even_with_shared_secret(tmp_path):
    shared_secret = "shared-secret-value-at-least-32-bytes"
    enterprise = create_enterprise(
        EnterpriseSettings(
            database_url=_sqlite(tmp_path / "enterprise.sqlite"),
            jwt_secret=shared_secret,
            binding_pepper="test-pepper",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
        )
    )
    personal = create_personal(
        PersonalSettings(
            database_url=_sqlite(tmp_path / "personal.sqlite"),
            jwt_secret=shared_secret,
            personal_secret="test-personal",
            enterprise_base_url="http://127.0.0.1:8002",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
        )
    )
    with TestClient(enterprise) as ent, TestClient(personal) as per:
        ent_token = _login(ent, "e012@example.com")
        per_token = _login(per, "personal@example.com")
        assert per.get("/api/ledger", headers=_auth(ent_token)).status_code == 401
        assert ent.get("/api/claims", headers=_auth(per_token)).status_code == 401


def test_refresh_rotation_replay_protection_and_logout(tmp_path):
    enterprise, personal = _apps(tmp_path)
    for app, email in ((enterprise, "e012@example.com"), (personal, "personal@example.com")):
        with TestClient(app) as client:
            login_resp = client.post("/api/auth/login", json={"email": email, "password": "demo-pass-2026"})
            assert login_resp.status_code == 200
            r1 = login_resp.json()["refresh_token"]
            assert r1

            refreshed = client.post("/api/auth/refresh", json={"refresh_token": r1})
            assert refreshed.status_code == 200
            r2 = refreshed.json()["refresh_token"]
            assert refreshed.json()["token"]
            assert r2 != r1

            # 重放已轮换过的旧令牌 r1：触发重放保护，401 且连带作废 r2
            replay = client.post("/api/auth/refresh", json={"refresh_token": r1})
            assert replay.status_code == 401
            compromised = client.post("/api/auth/refresh", json={"refresh_token": r2})
            assert compromised.status_code == 401

            # 再次登录并显式登出
            login2 = client.post("/api/auth/login", json={"email": email, "password": "demo-pass-2026"})
            r3 = login2.json()["refresh_token"]
            out = client.post("/api/auth/logout", json={"refresh_token": r3})
            assert out.status_code == 200
            assert client.post("/api/auth/refresh", json={"refresh_token": r3}).status_code == 401


def test_chinese_adjacent_pii_redaction():
    raw = "报销人身份证110101199003076675与银行卡6222021001123456789，无空格"
    redacted = redact_text(raw)
    assert "110101199003076675" not in redacted
    assert "6222021001123456789" not in redacted
    assert "[身份证已隐去]" in redacted
    assert "[卡号已隐去]" in redacted

    obj = redact_obj({"summary": raw, "nested": [raw]})
    assert "110101199003076675" not in obj["summary"]
    assert "6222021001123456789" not in obj["nested"][0]


def test_personal_register_validation_and_ssrf_blocking(tmp_path):
    def fake_resolver(host, port):
        if host == "rebind.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", port))]
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        raise socket.gaierror("unknown host")

    personal = create_personal(
        PersonalSettings(
            database_url=_sqlite(tmp_path / "personal.sqlite"),
            jwt_secret="test-jwt-secret-with-32-bytes-min",
            personal_secret="test-personal",
            enterprise_base_url="https://corp.example.com",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
            allow_private_urls=False,
        ),
        url_resolver=fake_resolver,
    )
    with TestClient(personal) as client:
        assert client.post("/api/auth/register", json={"email": "bad-email", "password": "password123"}).status_code == 400
        assert client.post("/api/auth/register", json={"email": "new@example.com", "password": "short"}).status_code == 400
        ok_reg = client.post("/api/auth/register", json={"email": "new@example.com", "password": "password123"})
        assert ok_reg.status_code == 200
        assert ok_reg.json()["refresh_token"]

        token = _login(client, "personal@example.com")
        for bad_url in (
            "http://127.0.0.1:8002",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.1:8002",
            "http://localhost:8002",
            "file:///etc/passwd",
            "http://user:pass@public.example.com",
            "http://rebind.example.com:8002",
        ):
            r = client.put("/api/binding", headers=_auth(token), json={"base_url": bad_url, "code": "bind-1"})
            assert r.status_code == 400, f"expected 400 for {bad_url}, got {r.status_code}"

        good = client.put(
            "/api/binding",
            headers=_auth(token),
            json={"base_url": "https://public.example.com", "code": "bind-1"},
        )
        assert good.status_code == 200

    # 即使在本地演示打开 allow_private_urls=True 时，云元数据链路本地地址仍必须被拦截
    personal_dev = create_personal(
        PersonalSettings(
            database_url=_sqlite(tmp_path / "personal_dev.sqlite"),
            jwt_secret="test-jwt-secret-with-32-bytes-min",
            personal_secret="test-personal",
            enterprise_base_url="http://127.0.0.1:8002",
            demo_password="demo-pass-2026",
            demo_binding_code="dev-bind-E012",
            allow_private_urls=True,
        )
    )
    with TestClient(personal_dev) as client:
        token = _login(client, "personal@example.com")
        meta = client.put(
            "/api/binding",
            headers=_auth(token),
            json={"base_url": "http://169.254.169.254/latest/meta-data", "code": "bind-1"},
        )
        assert meta.status_code == 400


def test_cross_employee_external_ref_hijack_is_blocked(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        admin = _login(client, "admin@example.com")
        code_a = "dev-bind-E012"
        code_b = client.post(
            "/api/admin/binding-codes",
            headers=_auth(admin),
            json={"employee_id": "E013", "confirm": True},
        ).json()["code"]

        first = client.post(
            "/api/intake/submissions",
            headers={"Authorization": f"Bearer {code_a}", "Idempotency-Key": "k-a-1"},
            json={
                "external_ref": "shared-ext-ref",
                "reason": "使用作废票先被驳回",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "VOID-001",
                        "item_name": "餐饮服务",
                    }
                ],
            },
        )
        assert first.status_code == 201
        assert first.json()["status"] == "rejected"

        hijack = client.post(
            "/api/intake/submissions",
            headers={"Authorization": f"Bearer {code_b}", "Idempotency-Key": "k-b-1"},
            json={
                "external_ref": "shared-ext-ref",
                "reason": "他人试图覆盖",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "88009123",
                        "item_name": "餐饮服务",
                    }
                ],
            },
        )
        assert hijack.status_code == 409

        # 原单据未被他人篡改
        emp_a = _login(client, "e012@example.com")
        claim_a = client.get(f"/api/claims/{first.json()['id']}", headers=_auth(emp_a)).json()
        assert claim_a["employee_id"] == "E012"
        assert claim_a["reason"] == "使用作废票先被驳回"


def test_delegates_take_effect_immediately_in_approvals_and_decision(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        admin = _login(client, "admin@example.com")
        updated = client.post(
            "/api/admin/delegates",
            headers=_auth(admin),
            json={"level1": "E002", "finance": "E004", "finance_delegate": "E003", "confirm": True},
        )
        assert updated.status_code == 200

        emp = _login(client, "e012@example.com")
        file_id = _upload_xml(client, emp, "88009201", "80.00")
        created = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "上海工作餐",
                "lines": [
                    {
                        "amount": "80.00",
                        "spent_date": "2026-03-02",
                        "category": "餐饮",
                        "invoice_number": "88009201",
                        "item_name": "餐饮服务",
                        "file_id": file_id,
                    }
                ],
            },
        )
        claim_id = created.json()["id"]

        mgr = _login(client, "e010@example.com")
        assert client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(mgr),
            json={"decision": "approve", "version": 1, "confirm": True},
        ).status_code == 200

        old_fin = _login(client, "e003@example.com")
        new_fin = _login(client, "e004@example.com")
        assert all(c["id"] != claim_id for c in client.get("/api/approvals", headers=_auth(old_fin)).json())
        assert any(c["id"] == claim_id for c in client.get("/api/approvals", headers=_auth(new_fin)).json())
        assert (
            client.post(
                f"/api/claims/{claim_id}/decision",
                headers=_auth(old_fin),
                json={"decision": "approve", "version": 1, "confirm": True},
            ).status_code
            == 403
        )
        fin_ok = client.post(
            f"/api/claims/{claim_id}/decision",
            headers=_auth(new_fin),
            json={"decision": "approve", "version": 1, "confirm": True},
        )
        assert fin_ok.status_code == 200
        assert fin_ok.json()["status"] == "approved"


def test_boundary_inputs_never_500_summary_excludes_rejected_and_audit_actors(tmp_path):
    enterprise, _personal = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        for bad_amount in ("Infinity", "-Infinity", "NaN"):
            r = client.post(
                "/api/claims",
                headers=_auth(emp),
                json={
                    "reason": "非法金额",
                    "lines": [
                        {
                            "amount": bad_amount,
                            "spent_date": "2026-03-02",
                            "category": "餐饮",
                            "invoice_number": "88009301",
                        }
                    ],
                },
            )
            assert r.status_code == 400

        for bad_date in ("2026/03/02", "2026-02-30", "not-a-date"):
            r = client.post(
                "/api/claims",
                headers=_auth(emp),
                json={
                    "reason": "非法日期",
                    "lines": [
                        {
                            "amount": "50.00",
                            "spent_date": bad_date,
                            "category": "餐饮",
                            "invoice_number": "88009302",
                        }
                    ],
                },
            )
            assert r.status_code == 400

        # 单内两条明细填相同发票号，应被 Layer 1 拦截而非撞 DB 唯一索引 500
        dup_same_claim = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "同单重复发票",
                "lines": [
                    {"amount": "40.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009303"},
                    {"amount": "40.00", "spent_date": "2026-03-02", "category": "餐饮", "invoice_number": "88009303"},
                ],
            },
        )
        assert dup_same_claim.status_code == 201
        assert dup_same_claim.json()["status"] == "rejected"
        assert any("duplicate_invoice" in line for line in dup_same_claim.json()["evidence_chain"])

        # 财务费用分布应排除 rejected 单据
        fin = _login(client, "e003@example.com")
        summary = client.get("/api/finance/summary", headers=_auth(fin)).json()
        assert summary["department"] == []

        # 管理员开关数据源、发放绑定码、解锁登录均有真实操作人审计记录
        admin = _login(client, "admin@example.com")
        assert (
            client.post(
                "/api/admin/adapters/crm",
                headers=_auth(admin),
                json={"enabled": False, "confirm": True},
            ).status_code
            == 200
        )
        issued = client.post(
            "/api/admin/binding-codes",
            headers=_auth(admin),
            json={"employee_id": "E012", "confirm": True},
        )
        assert issued.status_code == 200
        auditor = _login(client, "auditor@example.com")
        logs = client.get("/api/audit", headers=_auth(auditor), params={"actor": "admin@example.com"}).json()
        actions = {row["action"] for row in logs}
        assert "adapter_toggle" in actions
        assert "issue_binding" in actions


def test_personal_endpoint_switch_does_not_misroute_old_report_poll(tmp_path):
    calls: list[tuple[str, str, str]] = []

    def sender(base_url, code, payload, idempotency_key):
        del payload, idempotency_key
        calls.append(("send", base_url, code))
        return 201, {"id": "claim-from-a", "status": "checking", "evidence_chain": []}

    def status_reader(base_url, code, claim_id):
        calls.append(("poll", base_url, f"{code}:{claim_id}"))
        return 200, {"id": claim_id, "status": "mgr_review", "evidence_chain": []}

    personal = create_personal(
        PersonalSettings(
            database_url=_sqlite(tmp_path / "personal.sqlite"),
            jwt_secret="test-jwt-secret-with-32-bytes-min",
            personal_secret="test-personal",
            enterprise_base_url="http://company-a.example",
            demo_password="demo-pass-2026",
            demo_binding_code="bind-comp-a",
            allow_private_urls=True,
        ),
        sender=sender,
        status_reader=status_reader,
    )
    with TestClient(personal) as client:
        token = _login(client, "personal@example.com")
        ledger = client.get("/api/ledger", headers=_auth(token)).json()
        meal = next(item for item in ledger if item["category"] == "餐饮")

        reported = client.post(
            "/api/reports",
            headers=_auth(token),
            json={"item_ids": [meal["id"]], "reason": "A公司报销"},
        )
        assert reported.status_code == 200
        report_id = reported.json()["report_id"]

        # 切换到公司 B
        added = client.post(
            "/api/endpoints",
            headers=_auth(token),
            json={"name": "公司B", "base_url": "http://company-b.example", "code": "bind-comp-b", "confirm": True},
        )
        assert added.status_code == 200

        # 轮询公司 A 的旧上报，依然应该发往公司 A 和旧绑定码
        polled = client.get(f"/api/reports/{report_id}", headers=_auth(token))
        assert polled.status_code == 200
        assert calls[-1] == ("poll", "http://company-a.example", "bind-comp-a:claim-from-a")
