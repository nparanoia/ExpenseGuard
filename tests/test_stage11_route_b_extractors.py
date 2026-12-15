"""阶段 11（路线 B）：中文大写金额解析与多票种通用版式提取单元测试。"""

from __future__ import annotations

from backend.enterprise.agents.investigate import InvestigationReport
from backend.enterprise.agents.merge import merge_investigation
from backend.enterprise.company_data import load_company
from backend.enterprise.risk.evaluate import judge
from backend.shared.extractors.text_parser import extract_fields_from_text, parse_cn_uppercase_yuan


def test_parse_cn_uppercase_yuan_variants():
    assert parse_cn_uppercase_yuan("贰元") == "2.00"
    assert parse_cn_uppercase_yuan("伍元整") == "5.00"
    assert parse_cn_uppercase_yuan("拾元") == "10.00"
    assert parse_cn_uppercase_yuan("壹拾元") == "10.00"
    assert parse_cn_uppercase_yuan("伍拾元整") == "50.00"
    assert parse_cn_uppercase_yuan("壹佰元") == "100.00"
    assert parse_cn_uppercase_yuan("贰佰叁拾肆元伍角陆分") == "234.56"
    assert parse_cn_uppercase_yuan("壹仟零伍元整") == "1005.00"
    assert parse_cn_uppercase_yuan("零元整") == ""
    assert parse_cn_uppercase_yuan("第一天") == ""


def test_extract_scid_multi_type_layouts():
    # 1. 定额发票（中文大写金额 + 分行 12 位代码 / 8 位号码）
    quota_text = "\n".join(
        [
            "众安在线财产保险股份有限公司定额发票",
            "发票联",
            "01875172",
            "壹拾元",
            "131001960801",
        ]
    )
    q_fields = extract_fields_from_text(quota_text)
    assert q_fields["amount"] == "10.00"
    assert q_fields["invoice_code"] == "131001960801"
    assert q_fields["invoice_number"] == "01875172"
    assert q_fields["item_name"] == "定额发票"

    # 2. 纸质火车票（￥98.0元 + 非相邻站名）
    rail_text = "\n".join(
        [
            "中国铁路祝您旅途愉快",
            "万州北站",
            "￥98.0元",
            "C6473",
            "2021年04月02日",
            "06车07D号",
            "二等座",
            "重庆北站",
        ]
    )
    r_fields = extract_fields_from_text(rail_text)
    assert r_fields["amount"] == "98.00"
    assert r_fields["issue_date"] == "2021-04-02"
    assert r_fields["travel_route"] == "万州北站 -> 重庆北站"
    assert r_fields["item_name"] == "铁路旅客运输服务"

    # 3. 航空电子客票行程单（CNY 金额）
    air_text = "\n".join(
        [
            "FLIGHT",
            "电子客票号码8986330317476",
            "T2南宁-吴圩",
            "CNY 1440.00",
            "2021-05-21",
        ]
    )
    a_fields = extract_fields_from_text(air_text)
    assert a_fields["amount"] == "1440.00"
    assert a_fields["issue_date"] == "2021-05-21"
    assert a_fields["item_name"] == "航空客运服务"

    # 4. 过路费发票（43.00 + 入口/出口）
    toll_text = "\n".join(
        [
            "发票联",
            "入口：重庆彭水东站",
            "出口：黔江北",
            "2021/04/09",
            "金额：43.00",
            "150922000628",
            "00050031",
        ]
    )
    t_fields = extract_fields_from_text(toll_text)
    assert t_fields["amount"] == "43.00"
    assert t_fields["invoice_code"] == "150922000628"
    assert t_fields["invoice_number"] == "00050031"
    assert t_fields["item_name"] == "高速公路通行费"

    # 5. 公路客运汽车票（无小数点整数元 + 12位代码）
    bus_text = "\n".join(
        [
            "奉节县汽车客运公司客运专用发票",
            "51元",
            "2020-12-30",
            "150362010308",
        ]
    )
    b_fields = extract_fields_from_text(bus_text)
    assert b_fields["amount"] == "51.00"
    assert b_fields["invoice_code"] == "150362010308"
    assert b_fields["issue_date"] == "2020-12-30"
    assert b_fields["item_name"] == "公路客运服务"

    # 6. 纸质出租车票（忽略单价 2.40，不把日期 20210305 当成 8 位发票号）
    taxi_text = "\n".join(
        [
            "机打发票",
            "单价：2.40",
            "日期：20210305",
            "52.00元",
            "150001993910",
            "20698168",
        ]
    )
    tx_fields = extract_fields_from_text(taxi_text)
    assert tx_fields["amount"] == "52.00"
    assert tx_fields["invoice_code"] == "150001993910"
    assert tx_fields["invoice_number"] == "20698168"


def _ocr_case(
    *,
    spent_date: str = "2026-03-18",
    city: str = "上海",
    ocr_amount_mismatch: bool = False,
    ocr_number_mismatch: bool = False,
    travel_orders: list[dict] | None = None,
    attendance: list[dict] | None = None,
) -> dict:
    return {
        "employee_id": "E012",
        "claim_id": "claim-ocr-test",
        "adapters_disabled": [],
        "claim": {
            "reason": "市内拜访客户端交通",
            "reason_tags": ["加班餐/交通"],
            "client_name": "",
            "reason_note": "",
            "lines": [
                {
                    "amount": "88.00",
                    "spent_date": spent_date,
                    "spent_at": None,
                    "category": "交通",
                    "quantity": 1,
                    "merchant": "合规出租车",
                    "description": "打车",
                    "city": city,
                    "no_invoice": False,
                    "explanation": "",
                    "primary_voucher": {
                        "id": "v-ocr-001",
                        "kind": "invoice_image",
                        "trust": "L2",
                        "invoice_code": "131001960801",
                        "invoice_number": "01875172",
                        "stated_amount": "88.00",
                        "ocr_amount": "10.00" if ocr_amount_mismatch else "88.00",
                        "ocr_amount_mismatch": ocr_amount_mismatch,
                        "ocr_number_mismatch": ocr_number_mismatch,
                        "item_name": "定额发票",
                    },
                }
            ],
        },
        "context": {
            "history": [],
            "occupied_invoices": [],
            "invoice_verify": [
                {"id": "iv-001", "invoice_code": "131001960801", "invoice_number": "01875172", "result": "valid", "amount": "88.00"}
            ],
            "attendance": attendance or [],
            "travel_orders": travel_orders or [],
            "calendar": [],
            "receipt_similarity": [],
            "crm_lookup": None,
        },
    }


def test_ocr_mismatch_triggers_layer2_and_blocks_fast_path():
    company = load_company()

    # 1. 普通日期下 OCR 金额不一致 -> 触发 Layer 2 ocr_mismatch，risk=medium，禁用 fast_path（且不 Layer 1 秒拒）
    amt_case = _ocr_case(ocr_amount_mismatch=True)
    amt_res = judge(amt_case, company)
    assert amt_res["prediction"]["layer1_rule"] is None
    assert "ocr_mismatch" in amt_res["flags"]
    assert amt_res["prediction"]["risk"] == "medium"
    assert amt_res["prediction"]["fast_path"] is False
    assert any("OCR 票面与申报不一致" in step for step in amt_res["evidence_chain"])

    # 2. 普通日期下 OCR 票号不一致 -> 同样触发 ocr_mismatch，risk=medium，禁用 fast_path
    num_case = _ocr_case(ocr_number_mismatch=True)
    num_res = judge(num_case, company)
    assert num_res["prediction"]["layer1_rule"] is None
    assert "ocr_mismatch" in num_res["flags"]
    assert num_res["prediction"]["risk"] == "medium"
    assert num_res["prediction"]["fast_path"] is False

    # 3. 票面 OCR 一致的合规照片 -> risk=low，正常走 fast_path=True
    clean_case = _ocr_case(ocr_amount_mismatch=False, ocr_number_mismatch=False)
    clean_res = judge(clean_case, company)
    assert clean_res["prediction"]["layer1_rule"] is None
    assert "ocr_mismatch" not in clean_res["flags"]
    assert clean_res["prediction"]["risk"] == "low"
    assert clean_res["prediction"]["fast_path"] is True

    # 4. 若同时存在跨城时空冲突与 ocr_mismatch，即使跨城部分消歧，merge 后仍至少保留 medium 风险
    combo_case = _ocr_case(
        spent_date="2026-03-14",
        city="杭州",
        ocr_amount_mismatch=True,
        attendance=[{"id": "att-1", "date": "2026-03-14", "city": "上海"}],
        travel_orders=[{"id": "tr-1", "city": "杭州", "start": "2026-03-14", "end": "2026-03-15"}],
    )
    combo_judged = judge(combo_case, company)
    assert {"ocr_mismatch", "spacetime_conflict"} <= set(combo_judged["flags"])
    assert combo_judged["prediction"]["risk"] == "high"

    report = InvestigationReport(
        risk="low",
        recommendation="人工复核",
        summary="跨城出差有真实差旅订单 tr-1 支撑，但 OCR 金额与申报不一致需核对原图。",
        evidence_refs=["v-ocr-001", "tr-1"],
        disambiguated=True,
        disambiguation_evidence_ids=["tr-1"],
    )
    merged = merge_investigation(combo_case, combo_judged, report, model_label="test")
    assert merged["disambiguated"] is True
    assert merged["prediction"]["risk"] == "medium"
