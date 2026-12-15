"""零信任电子凭证检测、数电 XML / OFD / PDF 解析与可信等级（L1/L2/L3）裁定。"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from backend.enterprise.models import StoredFile
from backend.shared.extractors import (
    ExtractedVoucher,
    VoucherExtractorError,
    detect_media_type,
    extract_voucher,
    parse_einvoice_xml,
)
from backend.shared.money import parse_yuan
from backend.shared.storage import StorageBackend

VoucherError = VoucherExtractorError


def _read_verified_bytes(stored: StoredFile, uploads_dir: Path, storage: StorageBackend | None = None) -> bytes:
    raw: bytes
    if storage is not None:
        loaded = storage.get_bytes(stored.id)
        if loaded is None:
            raise VoucherError("附件文件不存在")
        raw = loaded
    else:
        path = uploads_dir / stored.id
        if not path.is_file():
            raise VoucherError("附件文件不存在")
        raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != stored.sha256:
        raise VoucherError("附件完整性校验失败")
    return raw


def _build_structured_l1_voucher(
    *,
    kind: str,
    line,
    stored: StoredFile,
    extracted: ExtractedVoucher,
    declared_number: str,
    declared_code: str,
) -> dict:
    doc_number = extracted.invoice_number
    number_mismatch = bool(declared_number and doc_number and declared_number != doc_number)
    effective_number = declared_number or doc_number
    default_code = "DIGITAL" if len(effective_number) == 20 else "033002600111"
    effective_code = declared_code or extracted.invoice_code or default_code
    amount_mismatch = parse_yuan(extracted.amount) != parse_yuan(line.amount)
    payload = {
        "id": f"v-{uuid.uuid4().hex[:12]}",
        "kind": kind,
        "trust": "L1",
        "invoice_code": effective_code,
        "invoice_number": effective_number,
        "file_id": stored.id,
        "sha256": stored.sha256,
        "stated_amount": line.amount,
        "xml_amount": extracted.amount,
        "xml_amount_mismatch": amount_mismatch,
        "xml_number_mismatch": number_mismatch,
        "item_name": extracted.item_name or line.item_name.strip() or "未命名项目",
        "xml_item_names": list(extracted.item_names),
        "seller": extracted.seller or line.merchant,
        "seller_tax_id": extracted.seller_tax_id,
        "buyer": extracted.buyer,
        "issue_date": extracted.issue_date,
        "is_refund_fee": extracted.is_refund_fee,
        "is_red_invoice": extracted.is_red_invoice,
        "extractor": extracted.extractor,
        "filename": stored.filename,
    }
    if extracted.travel_route:
        payload["travel_route"] = extracted.travel_route
    return payload


def _manual_or_text_fallback(
    *,
    line,
    stored: StoredFile | None,
    declared_number: str,
    declared_code: str,
) -> dict:
    if declared_number:
        return {
            "id": f"v-{uuid.uuid4().hex[:12]}",
            "kind": "manual_invoice",
            "trust": "L3",
            "invoice_code": declared_code or "033002600111",
            "invoice_number": declared_number,
            "file_id": stored.id if stored else "",
            "sha256": stored.sha256 if stored else uuid.uuid4().hex,
            "stated_amount": line.amount,
            "item_name": line.item_name.strip() or "未命名项目",
            "seller": line.merchant,
            "filename": "" if stored is None else stored.filename,
        }
    assert stored is not None
    return {
        "id": f"v-{uuid.uuid4().hex[:12]}",
        "kind": "text_attachment",
        "trust": "L3",
        "invoice_code": None,
        "invoice_number": None,
        "file_id": stored.id,
        "sha256": stored.sha256,
        "stated_amount": line.amount,
        "item_name": line.item_name.strip() or "未命名项目",
        "seller": line.merchant,
        "filename": stored.filename,
    }


def build_zero_trust_voucher(
    line,
    stored: StoredFile | None,
    uploads_dir: Path,
    *,
    storage: StorageBackend | None = None,
) -> dict | None:
    """完全由企业服务端根据上传实体文件与发票信息独立裁定凭证种类与可信等级。"""
    if line.no_invoice:
        return {
            "id": f"v-{uuid.uuid4().hex[:12]}",
            "kind": "statement",
            "trust": "L3",
            "invoice_code": None,
            "invoice_number": None,
            "file_id": stored.id if stored else "",
            "sha256": stored.sha256 if stored else uuid.uuid4().hex,
            "stated_amount": line.amount,
            "item_name": "无票说明",
            "seller": line.merchant,
            "filename": "" if stored is None else stored.filename,
        }

    declared_number = line.invoice_number.strip()
    declared_code = line.invoice_code.strip()

    if stored is not None and stored.media_type in {"application/xml", "application/ofd"}:
        raw = _read_verified_bytes(stored, uploads_dir, storage=storage)
        extracted = extract_voucher(raw, media_type=stored.media_type, filename=stored.filename)
        if stored.media_type == "application/xml":
            if extracted is not None and extracted.invoice_number and extracted.amount:
                return _build_structured_l1_voucher(
                    kind="einvoice_xml",
                    line=line,
                    stored=stored,
                    extracted=extracted,
                    declared_number=declared_number,
                    declared_code=declared_code,
                )
            return _manual_or_text_fallback(
                line=line,
                stored=stored,
                declared_number=declared_number,
                declared_code=declared_code,
            )

        # OFD 容器是国标版式电子发票，有效解压即定为 einvoice_ofd (L1)；若含金额/票号则同步防篡改比对。
        if extracted is not None and extracted.invoice_number and extracted.amount:
            return _build_structured_l1_voucher(
                kind="einvoice_ofd",
                line=line,
                stored=stored,
                extracted=extracted,
                declared_number=declared_number,
                declared_code=declared_code,
            )
        effective_number = declared_number or (extracted.invoice_number if extracted else "")
        default_code = "DIGITAL" if len(effective_number) == 20 else ("033002600111" if effective_number else "")
        effective_code = declared_code or (extracted.invoice_code if extracted else "") or default_code
        amount_mismatch = bool(
            extracted is not None and extracted.amount and parse_yuan(extracted.amount) != parse_yuan(line.amount)
        )
        ofd_payload = {
            "id": f"v-{uuid.uuid4().hex[:12]}",
            "kind": "einvoice_ofd",
            "trust": "L1",
            "invoice_code": effective_code or None,
            "invoice_number": effective_number or None,
            "file_id": stored.id,
            "sha256": stored.sha256,
            "stated_amount": line.amount,
            "xml_amount": extracted.amount if extracted else "",
            "xml_amount_mismatch": amount_mismatch,
            "xml_number_mismatch": False,
            "item_name": (extracted.item_name if extracted else "") or line.item_name.strip() or "未命名项目",
            "seller": (extracted.seller if extracted else "") or line.merchant,
            "issue_date": extracted.issue_date if extracted else "",
            "is_refund_fee": extracted.is_refund_fee if extracted else False,
            "is_red_invoice": extracted.is_red_invoice if extracted else False,
            "extractor": extracted.extractor if extracted else "ofd_archive",
            "filename": stored.filename,
        }
        if extracted is not None and extracted.travel_route:
            ofd_payload["travel_route"] = extracted.travel_route
        return ofd_payload

    if stored is not None and (
        stored.media_type == "application/pdf" or stored.media_type.startswith("image/")
    ):
        raw = _read_verified_bytes(stored, uploads_dir, storage=storage)
        if stored.media_type == "application/pdf":
            extracted = extract_voucher(raw, media_type="application/pdf", filename=stored.filename)
            pdf_number = extracted.invoice_number if extracted else ""
            pdf_amount = extracted.amount if extracted else ""
            number_mismatch = bool(declared_number and pdf_number and declared_number != pdf_number)
            amount_mismatch = bool(pdf_amount and parse_yuan(pdf_amount) != parse_yuan(line.amount))
            effective_number = declared_number or pdf_number
            default_code = "DIGITAL" if len(effective_number) == 20 else ("033002600111" if effective_number else "")
            effective_code = declared_code or (extracted.invoice_code if extracted else "") or default_code
            pdf_payload = {
                "id": f"v-{uuid.uuid4().hex[:12]}",
                "kind": "invoice_pdf",
                "trust": "L2",
                "invoice_code": effective_code or None,
                "invoice_number": effective_number or None,
                "file_id": stored.id,
                "sha256": stored.sha256,
                "stated_amount": line.amount,
                "pdf_amount": pdf_amount,
                "pdf_amount_mismatch": amount_mismatch,
                "pdf_number_mismatch": number_mismatch,
                "item_name": (extracted.item_name if extracted else "") or line.item_name.strip() or "未命名项目",
                "seller": (extracted.seller if extracted else "") or line.merchant,
                "issue_date": extracted.issue_date if extracted else "",
                "is_refund_fee": extracted.is_refund_fee if extracted else False,
                "is_red_invoice": extracted.is_red_invoice if extracted else False,
                "extractor": extracted.extractor if extracted else "pdf_unreadable",
                "filename": stored.filename,
            }
            if extracted is not None and extracted.travel_route:
                pdf_payload["travel_route"] = extracted.travel_route
            return pdf_payload

        extracted = extract_voucher(raw, media_type=stored.media_type, filename=stored.filename)
        ocr_number = extracted.invoice_number if extracted else ""
        ocr_amount = extracted.amount if extracted else ""
        ocr_amount_mismatch = bool(ocr_amount and parse_yuan(ocr_amount) != parse_yuan(line.amount))
        ocr_number_mismatch = bool(declared_number and ocr_number and declared_number != ocr_number)
        effective_number = declared_number or ocr_number
        default_code = "DIGITAL" if len(effective_number) == 20 else ("033002600111" if effective_number else "")
        effective_code = declared_code or (extracted.invoice_code if extracted else "") or default_code
        img_payload = {
            "id": f"v-{uuid.uuid4().hex[:12]}",
            "kind": "invoice_image",
            "trust": "L2",
            "invoice_code": effective_code or None,
            "invoice_number": effective_number or None,
            "file_id": stored.id,
            "sha256": stored.sha256,
            "stated_amount": line.amount,
            "ocr_amount": ocr_amount,
            "ocr_amount_mismatch": ocr_amount_mismatch,
            "ocr_number_mismatch": ocr_number_mismatch,
            "ocr_confidence": extracted.confidence if extracted else "none",
            "item_name": (extracted.item_name if extracted else "") or line.item_name.strip() or "未命名项目",
            "seller": (extracted.seller if extracted else "") or line.merchant,
            "issue_date": extracted.issue_date if extracted else "",
            "is_refund_fee": extracted.is_refund_fee if extracted else False,
            "is_red_invoice": extracted.is_red_invoice if extracted else False,
            "extractor": extracted.extractor if extracted else "image_passthrough",
            "filename": stored.filename,
        }
        if extracted is not None and extracted.travel_route:
            img_payload["travel_route"] = extracted.travel_route
        return img_payload

    if declared_number:
        return _manual_or_text_fallback(
            line=line,
            stored=stored,
            declared_number=declared_number,
            declared_code=declared_code,
        )

    return None


__all__ = ["VoucherError", "build_zero_trust_voucher", "detect_media_type", "parse_einvoice_xml"]
