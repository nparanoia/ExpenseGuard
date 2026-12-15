"""PDF 电子发票与出行行程单文本层抽取器（零视觉 API）。"""

from __future__ import annotations

import io
import logging

from backend.shared.extractors.image_extractor import ocr_image_bytes
from backend.shared.extractors.protocol import ExtractedVoucher
from backend.shared.extractors.text_parser import extract_fields_from_text

logger = logging.getLogger(__name__)


def _extract_pdf_text_pypdf(raw: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception:
        logger.debug("pypdf failed to open PDF", exc_info=True)
        return ""
    chunks: list[str] = []
    for page in reader.pages[:10]:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            chunks.append(text)
    return "\n".join(chunks).strip()


def _extract_pdf_text_fitz(raw: bytes) -> str:
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError:
        return ""
    try:
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            chunks = [doc[idx].get_text("text") for idx in range(min(len(doc), 10))]
    except Exception:
        logger.debug("pymupdf failed to extract PDF text", exc_info=True)
        return ""
    return "\n".join(part for part in chunks if part.strip()).strip()


def _extract_scanned_pdf_via_ocr(raw: bytes) -> str:
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError:
        return ""
    try:
        chunks: list[str] = []
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            for idx in range(min(len(doc), 2)):
                pix = doc[idx].get_pixmap(matrix=pymupdf.Matrix(2, 2))
                page_text, _ = ocr_image_bytes(pix.tobytes("png"))
                if page_text.strip():
                    chunks.append(page_text)
        return "\n".join(chunks).strip()
    except Exception:
        logger.debug("scanned PDF OCR fallback failed", exc_info=True)
        return ""


def extract_pdf_text(raw: bytes) -> tuple[str, str]:
    """优先使用 pypdf 抽取 PDF 文本层；空白时依次回退 PyMuPDF 与扫描件本地 OCR。"""
    text = _extract_pdf_text_pypdf(raw)
    if text:
        return (text, "pdf_pypdf")
    fallback = _extract_pdf_text_fitz(raw)
    if fallback:
        return (fallback, "pdf_pymupdf")
    scanned = _extract_scanned_pdf_via_ocr(raw)
    if scanned:
        return (scanned, "pdf_scanned_ocr")
    return ("", "pdf_unreadable")


class PdfTextVoucherExtractor:
    """PDF 文本层凭证抽取器（扫描件无文本层时保留 L2 并返回空字段供人工核对）。"""

    media_types: tuple[str, ...] = ("application/pdf",)

    def extract(self, raw: bytes, filename: str = "") -> ExtractedVoucher | None:
        del filename
        text, engine = extract_pdf_text(raw)
        if not text:
            return ExtractedVoucher(
                format="pdf_text",
                kind="invoice_pdf",
                trust="L2",
                confidence="none",
                extractor=engine,
            )
        fields = extract_fields_from_text(text)
        return ExtractedVoucher(
            format="pdf_text",
            kind="invoice_pdf",
            trust="L2",
            invoice_number=fields["invoice_number"],
            invoice_code=fields["invoice_code"],
            amount=fields["amount"],
            issue_date=fields["issue_date"],
            ride_date=fields["ride_date"],
            seller=fields["seller"],
            seller_tax_id=fields["seller_tax_id"],
            buyer=fields["buyer"],
            item_name=fields["item_name"],
            item_names=fields["item_names"],
            travel_route=fields["travel_route"],
            is_refund_fee=fields["is_refund_fee"],
            is_red_invoice=fields["is_red_invoice"],
            confidence=fields["confidence"],
            extractor=engine,
            raw_text_excerpt=text[:500],
        )
