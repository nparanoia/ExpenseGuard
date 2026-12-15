"""阶段 6B：差旅大交通类别/标签扩展、共享 XML/OFD/PDF 凭证抽取、防篡改与个人识票自动回填。"""

from __future__ import annotations

import base64
import io
import zipfile

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.shared.categories import CATEGORIES, REASON_TAGS
from backend.shared.extractors import VoucherExtractorError, detect_media_type, extract_voucher
from tests.test_iteration1 import _apps, _auth, _login
from tests.test_stage4_eval import _sta_xml_bytes


def _build_ofd_bytes(
    *,
    embedded_xml: bytes | None = None,
    page_text_lines: tuple[str, ...] = (),
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "OFD.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:OFD xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:DocBody><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody></ofd:OFD>",
        )
        zf.writestr(
            "Doc_0/Document.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:Document xmlns:ofd="http://www.ofdspec.org/2016"/>',
        )
        if embedded_xml is not None:
            zf.writestr("Doc_0/Attachs/eInvoice.xml", embedded_xml)
        if page_text_lines:
            nodes = "".join(f"<ofd:TextCode>{line}</ofd:TextCode>" for line in page_text_lines)
            zf.writestr(
                "Doc_0/Pages/Page_0/Content.xml",
                '<?xml version="1.0" encoding="UTF-8"?><ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">'
                f"<ofd:Content><ofd:Layer>{nodes}</ofd:Layer></ofd:Content></ofd:Page>",
            )
    return buf.getvalue()


def _build_chinese_pdf(lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    for line in lines:
        page.insert_text((48, y), line, fontname="china-s", fontsize=11)
        y += 22
    raw = doc.tobytes()
    doc.close()
    return raw


def test_categories_reason_tags_and_intercity_travel_passes_layer1(tmp_path):
    assert "差旅大交通" in CATEGORIES
    assert "培训/会议" in REASON_TAGS
    assert "通讯/快递" in REASON_TAGS

    enterprise, _ = _apps(tmp_path)
    rail_xml = _sta_xml_bytes(
        eiid="26312000000099887766",
        amount="680.00",
        items=("*运输服务*铁路电子客票",),
        seller="中国铁路上海局集团有限公司",
    )
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "rail_ticket.xml", "content_base64": base64.b64encode(rail_xml).decode()},
        )
        assert up.status_code == 200, up.text
        rec = up.json()["recognized"]
        assert rec["amount"] == "680.00"
        assert rec["invoice_number"] == "26312000000099887766"

        # 680.00 远超员工日常市内交通 150.00/天，但选“差旅大交通”（员工每次限额 1200.00）可通过 Layer 1
        resp = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "赴京参加技术峰会高铁往返",
                "reason_tags": ["异地出差", "培训/会议"],
                "lines": [
                    {
                        "amount": "680.00",
                        "spent_date": "2026-03-18",
                        "category": "差旅大交通",
                        "merchant": "中国铁路",
                        "city": "北京",
                        "item_name": "高铁客票",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert resp.status_code == 201, resp.text
        claim = resp.json()
        assert claim["status"] != "rejected", claim
        assert claim["reject_reason"] == ""
        assert claim["reason_tags"] == ["异地出差", "培训/会议"]


def test_ofd_archive_l1_extraction_and_zip_bomb_rejection(tmp_path):
    xml_payload = _sta_xml_bytes(
        eiid="26312000000055443322",
        amount="553.00",
        items=("*运输服务*高铁二等座",),
        seller="中国铁路北京局集团有限公司",
    )
    ofd_with_xml = _build_ofd_bytes(embedded_xml=xml_payload)
    assert detect_media_type("ticket.ofd", ofd_with_xml) == "application/ofd"

    ofd_page_only = _build_ofd_bytes(
        page_text_lines=(
            "电子发票（铁路电子客票）",
            "发票号码：26312000000077665544",
            "开票日期：2026年03月17日",
            "销售方名称：中国铁路上海局集团有限公司",
            "上海虹桥站 -> 北京南站",
            "*运输服务*铁路旅客运输服务",
            "价税合计（小写）¥553.00",
        )
    )
    extracted_page = extract_voucher(ofd_page_only, filename="page_only.ofd")
    assert extracted_page is not None
    assert extracted_page.kind == "einvoice_ofd"
    assert extracted_page.trust == "L1"
    assert extracted_page.invoice_number == "26312000000077665544"
    assert extracted_page.amount == "553.00"
    assert extracted_page.issue_date == "2026-03-17"
    assert "上海虹桥站 -> 北京南站" in extracted_page.travel_route

    # 反压缩炸弹与路径穿越防护
    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("OFD.xml", "<OFD/>")
        zf.writestr("../escape.xml", "<evil/>")
    with pytest.raises(VoucherExtractorError):
        detect_media_type("evil.ofd", bad_zip.getvalue())

    many_zip = io.BytesIO()
    with zipfile.ZipFile(many_zip, "w") as zf:
        zf.writestr("OFD.xml", "<OFD/>")
        for idx in range(205):
            zf.writestr(f"Doc_0/f_{idx}.txt", "x")
    with pytest.raises(VoucherExtractorError):
        detect_media_type("bomb.ofd", many_zip.getvalue())

    # 上传 OFD 至企业端，裁定为 einvoice_ofd + L1 且返回预填字段
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "rail.ofd", "content_base64": base64.b64encode(ofd_with_xml).decode()},
        )
        assert up.status_code == 200, up.text
        assert up.json()["media_type"] == "application/ofd"
        assert up.json()["recognized"]["amount"] == "553.00"

        sub = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "客户现场支持差旅交通",
                "reason_tags": ["异地出差"],
                "lines": [
                    {
                        "amount": "553.00",
                        "spent_date": "2026-03-18",
                        "category": "差旅大交通",
                        "merchant": "中国铁路",
                        "city": "北京",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert sub.status_code == 201, sub.text
        pv = sub.json()["lines"][0]["primary_voucher"]
        assert pv["kind"] == "einvoice_ofd"
        assert pv["trust"] == "L1"
        assert pv["invoice_number"] == "26312000000055443322"


def test_pdf_text_extraction_didi_route_and_tamper_rejection(tmp_path):
    didi_pdf = _build_chinese_pdf(
        [
            "滴滴出行电子行程单",
            "发票号码：26312000000011223344",
            "开票日期：2026-03-18",
            "销售方名称：滴滴出行科技有限公司",
            "起点：上海虹桥站",
            "终点：张江科学城",
            "项目名称：网约车客运服务",
            "合计金额：¥68.50",
        ]
    )
    extracted = extract_voucher(didi_pdf, filename="didi_itinerary.pdf")
    assert extracted is not None
    assert extracted.kind == "invoice_pdf"
    assert extracted.trust == "L2"
    assert extracted.amount == "68.50"
    assert extracted.invoice_number == "26312000000011223344"
    assert extracted.issue_date == "2026-03-18"
    assert "滴滴出行" in extracted.seller
    assert extracted.travel_route == "上海虹桥站 -> 张江科学城"

    # 机票 PDF：票面 680.00，但员工故意篡改表单申报为 880.00，必须被 Layer 1 拦截
    flight_pdf = _build_chinese_pdf(
        [
            "航空运输电子客票行程单",
            "发票号码：26312000000066554433",
            "开票日期：2026年03月18日",
            "销售方名称：中国东方航空股份有限公司",
            "上海虹桥机场 -> 北京首都机场",
            "*航空运输服务*国内客票",
            "价税合计（小写） ¥680.00",
        ]
    )
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "flight.pdf", "content_base64": base64.b64encode(flight_pdf).decode()},
        )
        assert up.status_code == 200, up.text
        rec = up.json()["recognized"]
        assert rec["amount"] == "680.00"
        assert "上海虹桥机场 -> 北京首都机场" in rec["travel_route"]

        tampered = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "差旅机票",
                "reason_tags": ["异地出差"],
                "lines": [
                    {
                        "amount": "880.00",
                        "spent_date": "2026-03-18",
                        "category": "差旅大交通",
                        "merchant": "东方航空",
                        "city": "北京",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert tampered.status_code == 201, tampered.text
        claim = tampered.json()
        assert claim["status"] == "rejected"
        assert any("amount_mismatch" in line for line in claim["evidence_chain"])
        pv = claim["lines"][0]["primary_voucher"]
        assert pv["kind"] == "invoice_pdf"
        assert pv["trust"] == "L2"
        assert pv["pdf_amount_mismatch"] is True
        assert pv["travel_route"] == "上海虹桥机场 -> 北京首都机场"


def test_personal_recognize_prefills_xml_ofd_pdf_and_returns_empty_for_png(tmp_path):
    _, personal = _apps(tmp_path)
    xml_raw = _sta_xml_bytes(eiid="26312000000044556677", amount="215.00", seller="全季酒店（上海）")
    ofd_raw = _build_ofd_bytes(embedded_xml=xml_raw)
    pdf_raw = _build_chinese_pdf(
        [
            "北京滴滴出行行程单",
            "开票日期：2026-03-19",
            "起点：北京南站",
            "终点：中关村软件园",
            "总金额：¥54.20",
        ]
    )
    png_raw = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-bytes"

    with TestClient(personal) as client:
        tok = _login(client, "personal@example.com")

        res_xml = client.post(
            "/api/ledger/recognize",
            headers=_auth(tok),
            json={"filename": "hotel.xml", "content_base64": base64.b64encode(xml_raw).decode()},
        )
        assert res_xml.status_code == 200, res_xml.text
        body_xml = res_xml.json()
        assert body_xml["trust"] == "L1"
        assert body_xml["fields"]["amount"] == "215.00"
        assert body_xml["fields"]["invoice_number"] == "26312000000044556677"
        assert body_xml["fields"]["merchant"] == "全季酒店（上海）"

        res_ofd = client.post(
            "/api/ledger/recognize",
            headers=_auth(tok),
            json={"filename": "hotel.ofd", "content_base64": base64.b64encode(ofd_raw).decode()},
        )
        assert res_ofd.status_code == 200, res_ofd.text
        assert res_ofd.json()["trust"] == "L1"
        assert res_ofd.json()["fields"]["amount"] == "215.00"

        res_pdf = client.post(
            "/api/ledger/recognize",
            headers=_auth(tok),
            json={"filename": "taxi.pdf", "content_base64": base64.b64encode(pdf_raw).decode()},
        )
        assert res_pdf.status_code == 200, res_pdf.text
        body_pdf = res_pdf.json()
        assert body_pdf["trust"] == "L2"
        assert body_pdf["fields"]["amount"] == "54.20"
        assert body_pdf["fields"]["travel_route"] == "北京南站 -> 中关村软件园"

        res_png = client.post(
            "/api/ledger/recognize",
            headers=_auth(tok),
            json={"filename": "paper_scan.png", "content_base64": base64.b64encode(png_raw).decode()},
        )
        assert res_png.status_code == 200, res_png.text
        body_png = res_png.json()
        assert body_png["trust"] == "L2"
        assert body_png["confidence"] == "none"
        assert body_png["fields"]["amount"] == ""
        assert body_png["fields"]["invoice_number"] == ""
