"""阶段 7B：真实发票通用版式强化、矢量转曲 OFD OCR、退票/红字风控拦截与出租车机打票识别。"""

from __future__ import annotations

import base64
import importlib.util
import io
import re
import xml.etree.ElementTree as ET
import zipfile

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.shared.extractors import extract_fields_from_text, extract_voucher
from tests.test_iteration1 import _apps, _auth, _login


def _pdf_with_lines(lines: list[str]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=520)
    y = 48
    for text in lines:
        page.insert_text((40, y), text, fontname="china-s", fontsize=12)
        y += 24
    raw = doc.tobytes()
    doc.close()
    return raw


def _build_vector_only_ofd_from_lines(lines: list[str]) -> bytes:
    """借助 PyMuPDF 将文本转成纯矢量路径再拼装标准 OFD，模拟无 TextCode 的转曲 OFD 发票。"""
    doc = pymupdf.open()
    page = doc.new_page(width=360, height=220)
    page.draw_rect(pymupdf.Rect(8, 8, 352, 212), color=(0.74, 0.35, 0.33), width=0.5)
    y = 42
    for text in lines:
        page.insert_text((20, y), text, fontname="china-s", fontsize=12)
        y += 34
    svg_text = page.get_svg_image(text_as_path=1)
    doc.close()

    svg_root = ET.fromstring(svg_text)
    defs_paths: dict[str, str] = {}
    for elem in svg_root.iter():
        if elem.tag.split("}")[-1] == "path" and elem.attrib.get("id") and elem.attrib.get("d"):
            defs_paths[elem.attrib["id"]] = elem.attrib["d"]

    path_nodes: list[str] = [
        '<ofd:PathObject ID="8" Boundary="0 0 360 220" Stroke="true" LineWidth="0.5" DrawParam="15">'
        "<ofd:AbbreviatedData>M 8 8 L 352 8 L 352 212 L 8 212 C</ofd:AbbreviatedData>"
        "</ofd:PathObject>"
    ]
    idx = 10
    for elem in svg_root.iter():
        tag = elem.tag.split("}")[-1]
        if tag != "use":
            continue
        href = next((v for k, v in elem.attrib.items() if k.endswith("href")), "")
        d = defs_paths.get(href.lstrip("#"), "").strip()
        if not d:
            continue
        tf = elem.attrib.get("transform") or ""
        ctm_attr = ""
        m = re.match(r"matrix\(([^)]+)\)", tf.replace(",", " "))
        if m:
            ctm_attr = f' CTM="{m.group(1).strip()}"'
        x = elem.attrib.get("x") or "0"
        y = elem.attrib.get("y") or "0"
        ofd_d = " ".join(
            "B" if tok == "C" else ("C" if tok == "Z" else tok)
            for tok in re.sub(r"([MLHVCQZmlhvcqz])", r" \1 ", d).split()
        )
        path_nodes.append(
            f'<ofd:PathObject ID="{idx}" Boundary="{x} {y} 360 220" Fill="true" Stroke="false" DrawParam="31"{ctm_attr}>'
            f"<ofd:AbbreviatedData>{ofd_d}</ofd:AbbreviatedData>"
            "</ofd:PathObject>"
        )
        idx += 1

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "OFD.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:OFD xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:DocBody><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody></ofd:OFD>",
        )
        zf.writestr(
            "Doc_0/Document.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:Document xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:CommonData><ofd:DocumentRes>DocumentRes.xml</ofd:DocumentRes></ofd:CommonData>"
            "</ofd:Document>",
        )
        zf.writestr(
            "Doc_0/DocumentRes.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:Res xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:DrawParams>"
            '<ofd:DrawParam ID="15"><ofd:StrokeColor Value="190 89 84"/></ofd:DrawParam>'
            '<ofd:DrawParam ID="31"><ofd:FillColor Value="0 0 0"/></ofd:DrawParam>'
            "</ofd:DrawParams></ofd:Res>",
        )
        zf.writestr(
            "Doc_0/Pages/Page_0/Content.xml",
            '<?xml version="1.0" encoding="UTF-8"?><ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">'
            "<ofd:Area><ofd:PhysicalBox>0 0 360 220</ofd:PhysicalBox></ofd:Area>"
            "<ofd:Content><ofd:Layer><ofd:PageBlock ID=\"3\">"
            + "".join(path_nodes)
            + "</ofd:PageBlock></ofd:Layer></ofd:Content></ofd:Page>",
        )
    return buf.getvalue()


def test_spaced_vat_pdf_extracts_total_instead_of_tax_and_reads_vertical_seller():
    pdf_bytes = _pdf_with_lines(
        [
            "电子发票（普通发票）",
            "发票号码 : 26112000000012345678",
            "开票日期 : 2026年12月14日",
            "销 售 方 信 息",
            "名 称： 某网约车出行科技有限公司",
            "*交通运输服务*客运服 481.14 1 481.14 3% 14.43",
            "*交通运输服务*客运服 -125.31 3% -3.76",
            "合 计 355.83¥ 10.67¥",
            "出行人 有效身份证件号 出行日期 出发地 到达地",
            "价 税 合 计 （ 大 写 ） （ 小 写 ） 366.50¥叁佰陆拾陆圆伍角整",
        ]
    )
    res = extract_voucher(pdf_bytes, filename="spaced_vat.pdf")
    assert res is not None
    assert res.amount == "366.50"
    assert res.seller == "某网约车出行科技有限公司"
    assert res.invoice_number == "26112000000012345678"
    assert "出发地" not in res.travel_route
    assert "达地" not in res.travel_route


@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr_onnxruntime") is None,
    reason="rapidocr-onnxruntime not installed",
)
def test_vector_only_ofd_renders_svg_and_extracts_via_ocr():
    ofd_raw = _build_vector_only_ofd_from_lines(
        [
            "电子发票（普通发票）",
            "发票号码：26120000000099887766",
            "开票日期：2026年12月14日",
            "价税合计（小写） ¥10.43",
        ]
    )
    res = extract_voucher(ofd_raw, filename="vector_only.ofd")
    assert res is not None
    assert res.kind == "einvoice_ofd"
    assert res.trust == "L1"
    assert res.extractor == "ofd_vector_ocr"
    assert res.amount == "10.43"
    assert res.invoice_number == "26120000000099887766"


def test_railway_route_ride_date_and_refund_fee_risk_controls(tmp_path):
    normal_rail = _pdf_with_lines(
        [
            "电子发票（铁路电子客票）",
            "开票日期:2026年12月14日",
            "发票号码:26139120372006535332",
            "石家庄站",
            "北京西站",
            "G6736",
            "2026年06月21日",
            "18:03开",
            "06车无座",
            "票价:",
            "￥155.00",
        ]
    )
    ex_normal = extract_voucher(normal_rail, filename="rail_normal.pdf")
    assert ex_normal is not None
    assert ex_normal.amount == "155.00"
    assert ex_normal.travel_route == "石家庄站 -> 北京西站"
    assert ex_normal.ride_date == "2026-06-21"
    assert ex_normal.issue_date == "2026-12-14"
    assert ex_normal.to_recognize_fields()["spent_date"] == "2026-06-21"
    assert ex_normal.is_refund_fee is False

    refund_rail = _pdf_with_lines(
        [
            "电子发票（铁路电子客票）",
            "开票日期:2026年12月14日",
            "发票号码:26119221152000939044",
            "北京西站",
            "石家庄站",
            "D101",
            "2026年08月07日",
            "15:52开",
            "退票费:",
            "二等卧",
            "退票",
            "￥22.00",
        ]
    )
    ex_refund = extract_voucher(refund_rail, filename="rail_refund.pdf")
    assert ex_refund is not None
    assert ex_refund.amount == "22.00"
    assert ex_refund.is_refund_fee is True
    assert ex_refund.item_name == "铁路退票费"

    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "refund.pdf", "content_base64": base64.b64encode(refund_rail).decode()},
        )
        assert up.status_code == 200
        sub = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "因公临时取消行程铁路退票费",
                "reason_tags": ["异地出差"],
                "lines": [
                    {
                        "amount": "22.00",
                        "spent_date": "2026-08-07",
                        "category": "差旅大交通",
                        "merchant": "中国铁路",
                        "city": "北京",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert sub.status_code == 201, sub.text
        claim = sub.json()
        assert claim["fast_path"] is False
        assert claim["status"] == "checking"
        assert claim["risk"] == "medium"
        assert claim["lines"][0]["primary_voucher"]["is_refund_fee"] is True
        assert any("退票/改签费票据" in line for line in claim["evidence_chain"])


def test_red_invoice_xml_and_pdf_hard_rejected_at_layer1(tmp_path):
    red_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<EInvoice><Header><EIid>26319999000011223344</EIid></Header>"
        "<EInvoiceData><SellerInformation><SellerName>测试商户</SellerName></SellerInformation>"
        "<BasicInformation><TotalTax-includedAmount>-155.00</TotalTax-includedAmount>"
        "<IssueTime>2026-03-18</IssueTime></BasicInformation>"
        "<IssuItemInformation><ItemName>*运输服务*客票</ItemName></IssuItemInformation>"
        "</EInvoiceData></EInvoice>"
    ).encode("utf-8")
    ex_xml = extract_voucher(red_xml, filename="red.xml")
    assert ex_xml is not None
    assert ex_xml.is_red_invoice is True
    assert ex_xml.amount == "-155.00"

    red_pdf = _pdf_with_lines(
        [
            "红字电子发票（普通发票）",
            "发票号码：26319999000055667788",
            "开票日期：2026-03-18",
            "价税合计（小写） ¥-155.00",
        ]
    )
    ex_pdf = extract_voucher(red_pdf, filename="red.pdf")
    assert ex_pdf is not None
    assert ex_pdf.is_red_invoice is True

    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        up = client.post(
            "/api/files",
            headers=_auth(emp),
            json={"filename": "red.xml", "content_base64": base64.b64encode(red_xml).decode()},
        )
        sub = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "误传红字冲销票测试",
                "lines": [
                    {
                        "amount": "155.00",
                        "spent_date": "2026-03-18",
                        "category": "差旅大交通",
                        "file_id": up.json()["id"],
                    }
                ],
            },
        )
        assert sub.status_code == 201
        assert sub.json()["status"] == "rejected"
        assert any("red_invoice" in line for line in sub.json()["evidence_chain"])


def test_paper_taxi_receipt_ignores_unit_price_and_extracts_fare():
    raw_text = (
        "国家税务总局\n发票代码133041840519\n发票号码\n16853463\n车号 FT5199\n"
        "日期\n2020-01-02\n单价\n3.30元\n里程\n8.6km\n金额\n+1元\n30.00元"
    )
    fields = extract_fields_from_text(raw_text)
    assert fields["amount"] == "30.00"
    assert fields["invoice_code"] == "133041840519"
    assert fields["invoice_number"] == "16853463"
    assert fields["item_name"] == "出租车客运服务"
