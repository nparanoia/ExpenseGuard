"""双端共用的零成本电子凭证抽取引擎。"""

from backend.shared.extractors.protocol import ExtractedVoucher, VoucherExtractor, VoucherExtractorError
from backend.shared.extractors.registry import detect_media_type, extract_voucher
from backend.shared.extractors.text_parser import extract_fields_from_text
from backend.shared.extractors.xml_extractor import parse_einvoice_xml, reject_unsafe_xml

__all__ = [
    "ExtractedVoucher",
    "VoucherExtractor",
    "VoucherExtractorError",
    "detect_media_type",
    "extract_fields_from_text",
    "extract_voucher",
    "parse_einvoice_xml",
    "reject_unsafe_xml",
]
