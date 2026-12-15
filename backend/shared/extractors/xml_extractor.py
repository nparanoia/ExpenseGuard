"""国税总局数电 XML 发票解析与安全校验（零信任 L1 抽取器）。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date

from backend.shared.extractors.protocol import ExtractedVoucher, VoucherExtractorError
from backend.shared.money import format_yuan, parse_yuan


def reject_unsafe_xml(raw: bytes) -> None:
    """拒绝含 DTD 或实体声明的 XML（防 XXE / Billion Laughs）。"""
    lower = raw.lower()
    if b"<!doctype" in lower or b"<!entity" in lower:
        raise VoucherExtractorError("XML 包含不安全的 DTD 或实体声明")


def parse_einvoice_xml(raw: bytes) -> dict | None:
    """解析国税总局或兼容结构化 XML 电子发票，缺失关键字段返回 None。"""
    reject_unsafe_xml(raw)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None

    fields: dict[str, str] = {}
    item_names: list[str] = []
    tag_map = {
        "invoicenumber": "invoice_number",
        "fphm": "invoice_number",
        "number": "invoice_number",
        "eiid": "invoice_number",
        "einvoicenumber": "invoice_number",
        "invoicecode": "invoice_code",
        "fpdm": "invoice_code",
        "code": "invoice_code",
        "totaltaxincludedamount": "amount",
        "taxinclusivetotalamount": "amount",
        "totalamount": "amount",
        "amount": "amount",
        "jshj": "amount",
        "sellername": "seller",
        "seller": "seller",
        "xsfmc": "seller",
        "selleridnum": "seller_tax_id",
        "xsfnsrsbh": "seller_tax_id",
        "buyername": "buyer",
        "gmfmc": "buyer",
        "issuetime": "issue_date",
        "issuedate": "issue_date",
        "kprq": "issue_date",
        "invoicedate": "issue_date",
    }
    item_tags = {"itemname", "goodsname", "hwmxxmmc"}
    for elem in root.iter():
        local = re.sub(r"[-_]", "", elem.tag.split("}")[-1].lower())
        text = (elem.text or "").strip()
        if not text:
            continue
        if local in item_tags:
            if text not in item_names:
                item_names.append(text)
            continue
        target = tag_map.get(local)
        if target and target not in fields:
            fields[target] = text

    invoice_number = fields.get("invoice_number", "").strip()
    amount_raw = fields.get("amount", "").strip()
    if not invoice_number or not amount_raw:
        return None
    try:
        fen = parse_yuan(amount_raw)
    except ValueError:
        return None
    if fen == 0:
        return None

    joined_items = "；".join(item_names)[:200]
    raw_lower = raw.decode("utf-8", errors="ignore")
    is_red_invoice = fen < 0 or any(k in raw_lower for k in ("红字", "销项负数", "冲红"))
    is_refund_fee = any(k in joined_items for k in ("退票", "改签"))

    issue_date_raw = fields.get("issue_date", "").strip()[:10]
    try:
        date.fromisoformat(issue_date_raw)
    except ValueError:
        issue_date_raw = ""

    return {
        "invoice_number": invoice_number,
        "invoice_code": fields.get("invoice_code", "").strip(),
        "amount": format_yuan(fen),
        "item_name": joined_items,
        "item_names": item_names,
        "seller": fields.get("seller", "").strip(),
        "seller_tax_id": fields.get("seller_tax_id", "").strip(),
        "buyer": fields.get("buyer", "").strip(),
        "issue_date": issue_date_raw,
        "is_refund_fee": is_refund_fee,
        "is_red_invoice": is_red_invoice,
    }


class XmlVoucherExtractor:
    """XML 电子发票抽取器。"""

    media_types: tuple[str, ...] = ("application/xml", "text/xml")

    def extract(self, raw: bytes, filename: str = "") -> ExtractedVoucher | None:
        del filename
        parsed = parse_einvoice_xml(raw)
        if parsed is None:
            return None
        invoice_number = str(parsed["invoice_number"])
        default_code = "DIGITAL" if len(invoice_number) == 20 else ""
        return ExtractedVoucher(
            format="xml",
            kind="einvoice_xml",
            trust="L1",
            invoice_number=invoice_number,
            invoice_code=str(parsed["invoice_code"]) or default_code,
            amount=str(parsed["amount"]),
            issue_date=str(parsed["issue_date"]),
            seller=str(parsed["seller"]),
            seller_tax_id=str(parsed["seller_tax_id"]),
            buyer=str(parsed["buyer"]),
            item_name=str(parsed["item_name"]),
            item_names=tuple(str(item) for item in parsed["item_names"]),
            is_refund_fee=bool(parsed.get("is_refund_fee")),
            is_red_invoice=bool(parsed.get("is_red_invoice")),
            confidence="high",
            extractor="einvoice_xml",
        )
