"""基于魔数的电子凭证媒体类型识别与抽取器调度注册表。"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from backend.shared.extractors.image_extractor import ImageVoucherExtractor
from backend.shared.extractors.ofd_extractor import OfdVoucherExtractor, validate_ofd_archive
from backend.shared.extractors.pdf_extractor import PdfTextVoucherExtractor
from backend.shared.extractors.protocol import ExtractedVoucher, VoucherExtractor, VoucherExtractorError
from backend.shared.extractors.xml_extractor import XmlVoucherExtractor, reject_unsafe_xml


def _looks_like_text(raw: bytes) -> bool:
    sample = raw[:400]
    if not sample or b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def detect_media_type(filename: str, raw: bytes) -> str | None:
    """完全根据文件魔数与结构识别媒体类型，不信任扩展名，也不信任伪造 ZIP。"""
    if raw.startswith(b"%PDF"):
        return "application/pdf"
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if raw.startswith(b"PK\x03\x04"):
        infos = validate_ofd_archive(raw, require_signature_files=False)
        names = {info.filename.replace("\\", "/").lstrip("./").lower() for info in infos}
        is_ofd = "ofd.xml" in names or (
            filename.lower().endswith(".ofd")
            and any(name.startswith("doc_") and name.endswith(".xml") for name in names)
        )
        if is_ofd:
            validate_ofd_archive(raw, require_signature_files=True)
            return "application/ofd"
        return None

    reject_unsafe_xml(raw)
    stripped = raw.lstrip()
    if stripped.startswith(b"<"):
        try:
            ET.fromstring(raw)
            return "application/xml"
        except ET.ParseError:
            pass
    if _looks_like_text(raw):
        return "text/plain"
    return None


_EXTRACTORS: dict[str, VoucherExtractor] = {
    "application/xml": XmlVoucherExtractor(),
    "text/xml": XmlVoucherExtractor(),
    "application/ofd": OfdVoucherExtractor(),
    "application/pdf": PdfTextVoucherExtractor(),
    "image/png": ImageVoucherExtractor(),
    "image/jpeg": ImageVoucherExtractor(),
}


def extract_voucher(
    raw: bytes,
    media_type: str | None = None,
    filename: str = "",
) -> ExtractedVoucher | None:
    """根据魔数或已知媒体类型调用对应抽取器并返回标准结构化结果。"""
    resolved = media_type or detect_media_type(filename, raw)
    if resolved is None:
        return None
    extractor = _EXTRACTORS.get(resolved)
    if extractor is not None:
        return extractor.extract(raw, filename=filename)
    if resolved == "text/plain":
        return ExtractedVoucher(
            format="text",
            kind="text_attachment",
            trust="L3",
            confidence="none",
            extractor="text_passthrough",
        )
    return None


__all__ = ["VoucherExtractorError", "detect_media_type", "extract_voucher"]
