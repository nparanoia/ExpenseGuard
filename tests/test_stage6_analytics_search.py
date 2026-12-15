"""阶段 6A：多条件报单检索、月度开销趋势与按团队/员工下钻测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def _create_claim(
    client: TestClient,
    token: str,
    *,
    reason: str,
    amount: str,
    spent_date: str,
    category: str,
    merchant: str,
    city: str,
    invoice_number: str,
    item_name: str = "餐饮服务",
    tags: list[str] | None = None,
) -> dict:
    fid = _upload_xml(
        client,
        token,
        invoice_number,
        amount,
        item_name=item_name,
        merchant=merchant,
    )
    resp = client.post(
        "/api/claims",
        headers=_auth(token),
        json={
            "reason": reason,
            "reason_tags": tags or [],
            "lines": [
                {
                    "amount": amount,
                    "spent_date": spent_date,
                    "category": category,
                    "merchant": merchant,
                    "city": city,
                    "invoice_code": "033002600111",
                    "invoice_number": invoice_number,
                    "file_id": fid,
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_multi_condition_search_rbac_and_filters(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        e012 = _login(client, "e012@example.com")  # D-RD
        e020 = _login(client, "e020@example.com")  # D-SALES
        mgr_rd = _login(client, "e010@example.com")  # D-RD 经理
        fin = _login(client, "e003@example.com")
        aud = _login(client, "auditor@example.com")
        adm = _login(client, "admin@example.com")

        # E012 提交 2 月与 3 月单据；其中 1 张经经理通过进入财务阶段
        c1 = _create_claim(
            client,
            e012,
            reason="二月客户端联调餐",
            amount="80.00",
            spent_date="2026-02-18",
            category="餐饮",
            merchant="星海餐厅",
            city="上海",
            invoice_number="88600101",
            tags=["加班餐/交通"],
        )
        assert c1["status"] == "mgr_review"
        c2 = _create_claim(
            client,
            e012,
            reason="三月项目外采鼠标",
            amount="180.00",
            spent_date="2026-03-10",
            category="办公",
            merchant="得力专卖",
            city="上海",
            invoice_number="88600102",
            item_name="无线鼠标",
            tags=["日常办公采购"],
        )
        assert c2["status"] == "mgr_review"
        # E012 保存一份草稿，经理不应看到
        draft_fid = _upload_xml(client, e012, "88600103", "50.00")
        draft_resp = client.post(
            "/api/claims/drafts",
            headers=_auth(e012),
            json={
                "reason": "个人未提交草稿",
                "lines": [
                    {
                        "amount": "50.00",
                        "spent_date": "2026-03-19",
                        "category": "餐饮",
                        "merchant": "食堂",
                        "city": "上海",
                        "invoice_number": "88600103",
                        "file_id": draft_fid,
                    }
                ],
            },
        )
        assert draft_resp.status_code == 201 or draft_resp.status_code == 200

        # E020（销售部）提交一张单
        c_sales = _create_claim(
            client,
            e020,
            reason="三月深圳客户沟通交通",
            amount="120.00",
            spent_date="2026-03-12",
            category="交通",
            merchant="滴滴出行",
            city="深圳",
            invoice_number="88600201",
            item_name="客运服务",
        )
        assert c_sales["status"] == "mgr_review"

        # 经理将 c1 批到 fin_review
        dec = client.post(
            f"/api/claims/{c1['id']}/decision",
            headers=_auth(mgr_rd),
            json={"decision": "approve", "version": 1, "confirm": True},
        )
        assert dec.status_code == 200 and dec.json()["status"] == "fin_review"

        # 1. 管理员禁止查业务报单
        assert client.get("/api/claims/search", headers=_auth(adm)).status_code == 403

        # 2. 研发经理只看到 D-RD 下属非 draft 单（看不到销售部 c_sales，也看不到草稿）
        rd_res = client.get("/api/claims/search", headers=_auth(mgr_rd))
        assert rd_res.status_code == 200
        rd_ids = {item["id"] for item in rd_res.json()}
        assert {c1["id"], c2["id"]}.issubset(rd_ids)
        assert c_sales["id"] not in rd_ids
        assert draft_resp.json()["id"] not in rd_ids

        # 3. 财务只能检索 fin_review/approved/archived，不能泄漏 mgr_review 或 draft
        fin_res = client.get("/api/claims/search", headers=_auth(fin))
        assert fin_res.status_code == 200
        fin_ids = {item["id"] for item in fin_res.json()}
        assert c1["id"] in fin_ids
        assert c2["id"] not in fin_ids

        # 4. 审计全局检索：验证多条件组合（部门、关键词、月份、金额区间、分页与 X-Total-Count）
        aud_month = client.get(
            "/api/claims/search",
            headers=_auth(aud),
            params={"department_id": "D-RD", "month": "2026-03", "q": "鼠标", "min_amount": "100.00"},
        )
        assert aud_month.status_code == 200
        assert [item["id"] for item in aud_month.json()] == [c2["id"]]
        assert aud_month.json()[0]["department_id"] == "D-RD"
        assert aud_month.json()[0]["employee_name"]

        aud_sales = client.get(
            "/api/claims/search",
            headers=_auth(aud),
            params={"q": "滴滴", "since": "2026-03-01", "until": "2026-03-31"},
        )
        assert aud_sales.status_code == 200
        assert [item["id"] for item in aud_sales.json()] == [c_sales["id"]]

        paged = client.get(
            "/api/claims/search",
            headers=_auth(aud),
            params={"limit": 1, "offset": 1},
        )
        assert paged.status_code == 200
        assert len(paged.json()) == 1
        assert int(paged.headers["x-total-count"]) >= 4

        # 5. 非法月份/日期返回 400
        assert client.get("/api/claims/search", headers=_auth(aud), params={"month": "2026-13"}).status_code == 400
        assert client.get("/api/claims/search", headers=_auth(aud), params={"since": "20260301"}).status_code == 400


def test_monthly_spend_trends_and_team_member_drilldown(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        e012 = _login(client, "e012@example.com")
        e020 = _login(client, "e020@example.com")
        mgr_rd = _login(client, "e010@example.com")
        fin = _login(client, "e003@example.com")

        _create_claim(
            client,
            e012,
            reason="2月工作餐",
            amount="80.00",
            spent_date="2026-02-10",
            category="餐饮",
            merchant="食堂",
            city="上海",
            invoice_number="88700101",
        )
        _create_claim(
            client,
            e012,
            reason="3月办公采购",
            amount="220.00",
            spent_date="2026-03-11",
            category="办公",
            merchant="京东",
            city="上海",
            invoice_number="88700102",
            item_name="键盘",
        )
        _create_claim(
            client,
            e020,
            reason="3月销售差旅交通",
            amount="150.00",
            spent_date="2026-03-15",
            category="交通",
            merchant="机场大巴",
            city="深圳",
            invoice_number="88700201",
            item_name="交通服务",
        )

        # 全公司月度与按团队汇总
        full = client.get("/api/finance/summary", headers=_auth(fin))
        assert full.status_code == 200
        body = full.json()
        monthly = {m["month"]: m for m in body["monthly"]}
        assert monthly["2026-02"]["amount"] == "80.00"
        assert monthly["2026-03"]["amount"] == "370.00"
        assert body["available_months"] == ["2026-02", "2026-03"]

        teams = {t["department_id"]: t for t in body["teams"]}
        assert teams["D-RD"]["total"] == "300.00"
        assert teams["D-RD"]["members"][0]["employee_id"] == "E012"
        assert teams["D-RD"]["members"][0]["total"] == "300.00"
        assert teams["D-RD"]["members"][0]["claim_count"] == 2
        assert teams["D-SALES"]["total"] == "150.00"

        # 按月份筛选时，明细与团队下钻只看该月，但 monthly 趋势仍保留全局对比
        march = client.get("/api/finance/summary", headers=_auth(fin), params={"month": "2026-03"})
        assert march.status_code == 200
        march_teams = {t["department_id"]: t for t in march.json()["teams"]}
        assert march_teams["D-RD"]["total"] == "220.00"
        assert len(march.json()["monthly"]) == 2

        # 团队领导 /api/team/summary 自动锁定自己所在部门 D-RD，看不到 D-SALES
        team_res = client.get("/api/team/summary", headers=_auth(mgr_rd))
        assert team_res.status_code == 200
        assert [t["department_id"] for t in team_res.json()["teams"]] == ["D-RD"]
        assert client.get("/api/team/summary", headers=_auth(e012)).status_code == 403
