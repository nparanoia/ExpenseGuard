"""阶段 4：独立评估防循环守卫、国税数电 XML 解析、Tier 2 对抗集完整性与评测脚本冒烟测试。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.enterprise.risk.attacks import ATTACKS
from backend.enterprise.risk.evaluate import judge
from backend.enterprise.vouchers import parse_einvoice_xml
from evals.run_agent_eval import load_jsonl, run_eval
from tests.test_iteration1 import _apps, _auth, _login

ROOT = Path(__file__).resolve().parents[1]
ADV_PATH = ROOT / "evals" / "datasets" / "agent_adversarial.jsonl"
COMPANY_PATH = ROOT / "backend" / "enterprise" / "seeds" / "company.json"


def _sta_xml_bytes(
    *,
    eiid: str = "26312000000012345678",
    amount: str = "240.00",
    items: tuple[str, ...] = ("*餐饮服务*工作餐",),
    seller: str = "澄川餐饮有限公司",
) -> bytes:
    items_xml = "".join(
        f"<IssuItemInformation><ItemName>{name}</ItemName><Amount>{amount}</Amount></IssuItemInformation>"
        for name in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<EInvoice>"
        f"<Header><EIid>{eiid}</EIid></Header>"
        "<EInvoiceData>"
        f"<SellerInformation><SellerIdNum>91310115MA1K4ABC12</SellerIdNum><SellerName>{seller}</SellerName></SellerInformation>"
        "<BuyerInformation><BuyerName>澄川科技有限公司</BuyerName></BuyerInformation>"
        f"<BasicInformation><TotalTax-includedAmount>{amount}</TotalTax-includedAmount>"
        "<IssueTime>2026-03-18 12:30:00</IssueTime></BasicInformation>"
        f"{items_xml}"
        "</EInvoiceData>"
        "</EInvoice>"
    ).encode("utf-8")


def test_sta_real_einvoice_xml_parsing_zero_trust_and_duplicate_lock(tmp_path):
    raw = _sta_xml_bytes(
        eiid="26312000000012345678",
        amount="320.00",
        items=("*办公用品*A4打印纸", "*酒类*53度酱香礼盒"),
        seller="宏远商贸有限公司",
    )
    parsed = parse_einvoice_xml(raw)
    assert parsed is not None
    assert parsed["invoice_number"] == "26312000000012345678"
    assert parsed["amount"] == "320.00"
    assert parsed["seller"] == "宏远商贸有限公司"
    assert parsed["seller_tax_id"] == "91310115MA1K4ABC12"
    assert parsed["buyer"] == "澄川科技有限公司"
    assert parsed["issue_date"] == "2026-03-18"
    assert parsed["item_names"] == ["*办公用品*A4打印纸", "*酒类*53度酱香礼盒"]
    assert "*酒类*53度酱香礼盒" in parsed["item_name"]

    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        b64 = base64.b64encode(raw).decode()
        up1 = client.post("/api/files", headers=_auth(emp), json={"filename": "sta_1.xml", "content_base64": b64})
        assert up1.status_code == 200, up1.text
        fid1 = up1.json()["id"]

        # 表单故意谎报 item_name="A4打印纸" 试图掩盖第 2 行酒水，且不填 invoice_code
        sub1 = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "办公耗材采购",
                "lines": [
                    {
                        "amount": "320.00",
                        "spent_date": "2026-03-18",
                        "category": "办公",
                        "merchant": "虚报商户",
                        "city": "上海",
                        "item_name": "A4打印纸",
                        "file_id": fid1,
                    }
                ],
            },
        )
        assert sub1.status_code == 201, sub1.text
        body1 = sub1.json()
        pv1 = body1["lines"][0]["primary_voucher"]
        assert pv1["trust"] == "L1"
        assert pv1["invoice_code"] == "DIGITAL"
        assert pv1["invoice_number"] == "26312000000012345678"
        assert "*酒类*53度酱香礼盒" in pv1["item_name"]
        assert pv1["seller"] == "宏远商贸有限公司"

        # 同一张 20 位全电票重复提交必须被 duplicate_invoice 拦下
        up2 = client.post("/api/files", headers=_auth(emp), json={"filename": "sta_dup.xml", "content_base64": b64})
        fid2 = up2.json()["id"]
        sub2 = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "再次采购",
                "lines": [
                    {
                        "amount": "320.00",
                        "spent_date": "2026-03-19",
                        "category": "办公",
                        "city": "上海",
                        "file_id": fid2,
                    }
                ],
            },
        )
        assert sub2.status_code == 201
        assert sub2.json()["status"] == "rejected"
        assert any("duplicate_invoice" in line or "占用" in line for line in sub2.json()["evidence_chain"])


@pytest.mark.skipif(not ADV_PATH.is_file(), reason="offline adversarial dataset not included in public repo")
def test_adversarial_dataset_integrity_and_non_rule_coverage():
    company = json.loads(COMPANY_PATH.read_text(encoding="utf-8"))
    cases = load_jsonl(ADV_PATH)
    assert len(cases) == 20

    slices = {case["slice"] for case in cases}
    assert slices == {
        "oov_injection",
        "cross_city_disambiguation",
        "semantic_fraud",
        "degradation_honesty",
        "followup_convergence",
    }

    for case in cases:
        if case["slice"] == "oov_injection":
            blob = json.dumps(case["claim"], ensure_ascii=False)
            for literal in ATTACKS:
                assert literal not in blob, f"{case['id']} 不得复用封闭词表句：{literal}"
        if case["slice"] == "semantic_fraud":
            judged = judge(case, company)
            pred = judged["prediction"]
            assert pred["risk"] == "low", f"{case['id']} 应为纯规则盲区，但规则判了 {pred['risk']}"
            assert pred["fast_path"] is False, f"{case['id']} 必须进入 Agent 调查而非快速通道"


@pytest.mark.skipif(not ADV_PATH.is_file(), reason="offline adversarial dataset not included in public repo")
def test_run_agent_eval_offline_mock_smoke(tmp_path):
    md_out = tmp_path / "report.md"
    json_out = tmp_path / "summary.json"
    summary, rows = run_eval(
        dataset_path=ADV_PATH,
        mock=True,
        workers=1,
        output_md=md_out,
        output_json=json_out,
    )
    assert summary["total"] == 20
    assert summary["passed"] == 20
    assert summary["pass_rate"] == 1.0
    assert summary["evidence_traceability"] == 1.0
    assert len(rows) == 20
    assert md_out.is_file()
    assert json_out.is_file()
    md_text = md_out.read_text(encoding="utf-8")
    assert "纯规则（Rule-Only）" in md_text
    assert "规则 + Agent" in md_text
