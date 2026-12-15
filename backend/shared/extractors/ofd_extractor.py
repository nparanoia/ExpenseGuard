"""国标 OFD 电子发票压缩包解析器（内嵌 XML → 版式 TextCode → 矢量路径 OCR 兜底）。"""

from __future__ import annotations

import io
import logging
import posixpath
import xml.etree.ElementTree as ET
import zipfile

from backend.shared.extractors.image_extractor import ocr_image_bytes
from backend.shared.extractors.protocol import ExtractedVoucher, VoucherExtractorError
from backend.shared.extractors.text_parser import extract_fields_from_text
from backend.shared.extractors.xml_extractor import parse_einvoice_xml, reject_unsafe_xml

logger = logging.getLogger(__name__)

MAX_OFD_ENTRIES = 200
MAX_OFD_MEMBER_BYTES = 5 * 1024 * 1024
MAX_OFD_TOTAL_UNCOMPRESSED = 20 * 1024 * 1024


def validate_ofd_archive(raw: bytes, *, require_signature_files: bool = True) -> list[zipfile.ZipInfo]:
    """校验 OFD ZIP 容器完整性与反压缩炸弹上限，通过后返回成员列表。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise VoucherExtractorError("OFD 文件损坏或不是有效的 ZIP 容器") from exc

    if len(infos) > MAX_OFD_ENTRIES:
        raise VoucherExtractorError("OFD 压缩包条目数超出安全上限")

    total_uncompressed = 0
    names_lower: set[str] = set()
    for info in infos:
        normalized = posixpath.normpath(info.filename.replace("\\", "/"))
        if info.filename.startswith("/") or normalized == ".." or normalized.startswith("../"):
            raise VoucherExtractorError("OFD 压缩包包含非法路径")
        if info.file_size > MAX_OFD_MEMBER_BYTES:
            raise VoucherExtractorError("OFD 单文件解压体积超出安全上限")
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > MAX_OFD_TOTAL_UNCOMPRESSED:
            raise VoucherExtractorError("OFD 解压总体积超出安全上限")
        names_lower.add(normalized.lower())

    if require_signature_files and "ofd.xml" not in names_lower:
        if not any(name.startswith("doc_") and name.endswith(".xml") for name in names_lower):
            raise VoucherExtractorError("压缩包缺少 OFD.xml 结构文件")
    return infos


def _read_zip_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    raw = archive.read(info.filename)
    if len(raw) > MAX_OFD_MEMBER_BYTES:
        raise VoucherExtractorError("OFD 成员实际解压体积超出安全上限")
    return raw


def _priority_sort_key(filename: str) -> tuple[int, str]:
    lower = filename.lower()
    if "attach" in lower or "einvoice" in lower or "invoice" in lower or "fapiao" in lower:
        return (0, lower)
    if "page" in lower and "content" in lower:
        return (2, lower)
    return (1, lower)


def _extract_ofd_page_text(xml_bytes: bytes) -> list[str]:
    reject_unsafe_xml(xml_bytes)
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    lines: list[str] = []
    for elem in root.iter():
        local = elem.tag.split("}")[-1].lower()
        if local in {"textcode", "text", "t"}:
            text = (elem.text or "").strip()
            if text:
                lines.append(text)
    return lines


def _parse_rgb(val: str | None) -> str | None:
    parts = [int(float(x)) for x in (val or "").split()[:3]]
    if len(parts) == 3:
        return f"rgb({parts[0]},{parts[1]},{parts[2]})"
    return None


def _parse_draw_params(res_xml_bytes_list: list[bytes]) -> dict[str, tuple[str | None, str | None]]:
    raw_params: dict[str, tuple[str | None, str | None, str | None]] = {}
    for res_bytes in res_xml_bytes_list:
        reject_unsafe_xml(res_bytes)
        try:
            root = ET.fromstring(res_bytes)
        except ET.ParseError:
            continue
        for dp in root.iter():
            if dp.tag.split("}")[-1] != "DrawParam":
                continue
            dp_id = dp.attrib.get("ID", "")
            if not dp_id:
                continue
            fill_col = None
            stroke_col = None
            for child in dp:
                ctag = child.tag.split("}")[-1]
                if ctag == "FillColor":
                    fill_col = _parse_rgb(child.attrib.get("Value"))
                elif ctag == "StrokeColor":
                    stroke_col = _parse_rgb(child.attrib.get("Value"))
            raw_params[dp_id] = (fill_col, stroke_col, dp.attrib.get("Relative"))

    resolved: dict[str, tuple[str | None, str | None]] = {}
    for dp_id, (fc, sc, rel) in raw_params.items():
        if rel and rel in raw_params and (fc is None or sc is None):
            p_fc, p_sc, _ = raw_params[rel]
            fc = fc or p_fc
            sc = sc or p_sc
        resolved[dp_id] = (fc, sc)
    return resolved


def _ofd_abbr_to_svg(abbr: str) -> str:
    return " ".join("C" if tok == "B" else ("Z" if tok == "C" else tok) for tok in abbr.split())


def _extract_ofd_vector_via_ocr(page_xml_list: list[bytes], draw_params: dict[str, tuple[str | None, str | None]]) -> str:
    """对转曲版 OFD（无 TextCode、纯 PathObject）渲染矢量图后走本地 RapidOCR。"""
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError:
        return ""

    chunks: list[str] = []
    for page_bytes in page_xml_list[:2]:
        try:
            root = ET.fromstring(page_bytes)
        except ET.ParseError:
            continue
        box_el = next((el for el in root.iter() if el.tag.split("}")[-1] == "PhysicalBox"), None)
        if box_el is None or not box_el.text:
            continue
        try:
            box = [float(x) for x in box_el.text.split()[:4]]
            w, h = box[2], box[3]
        except Exception:
            continue
        if w <= 0 or h <= 0:
            continue

        paths: list[str] = []
        for po in root.iter():
            if po.tag.split("}")[-1] != "PathObject":
                continue
            ab = next((c for c in po if c.tag.split("}")[-1] == "AbbreviatedData"), None)
            if ab is None or not ab.text:
                continue
            try:
                b = [float(x) for x in (po.attrib.get("Boundary") or "0 0 0 0").split()[:2]]
            except Exception:
                b = [0.0, 0.0]
            dp_fill, dp_stroke = draw_params.get(po.attrib.get("DrawParam", ""), (None, None))
            fc_el = next((c for c in po if c.tag.split("}")[-1] == "FillColor"), None)
            sc_el = next((c for c in po if c.tag.split("}")[-1] == "StrokeColor"), None)
            fill_col = (_parse_rgb(fc_el.attrib.get("Value")) if fc_el is not None else dp_fill) or "#000"
            stroke_col = (_parse_rgb(sc_el.attrib.get("Value")) if sc_el is not None else dp_stroke) or "#000"
            # GB/T 33190 规范默认：Fill 默认 false，Stroke 默认 true，避免未写 Fill 的矩形框把表格涂黑
            is_fill = po.attrib.get("Fill", "false").lower() == "true"
            is_stroke = po.attrib.get("Stroke", "true").lower() == "true"
            fill = fill_col if is_fill else "none"
            stroke = stroke_col if is_stroke else "none"
            ctm = po.attrib.get("CTM")
            tf = f"translate({b[0]},{b[1]})" + (f" matrix({' '.join(ctm.split()[:6])})" if ctm else "")
            sw = po.attrib.get("LineWidth", "0.2")
            paths.append(
                f'<path d="{_ofd_abbr_to_svg(ab.text)}" transform="{tf}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
            )

        if not paths:
            continue
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" '
            f'viewBox="0 0 {w} {h}"><rect width="100%" height="100%" fill="#fff"/>'
            + "".join(paths)
            + "</svg>"
        )
        try:
            doc = pymupdf.open(stream=svg.encode("utf-8"), filetype="svg")
            png = doc[0].get_pixmap(dpi=200).tobytes("png")
            doc.close()
        except Exception:
            logger.debug("Failed to rasterize OFD SVG paths", exc_info=True)
            continue
        ocr_text, _ = ocr_image_bytes(png)
        if ocr_text.strip():
            chunks.append(ocr_text.strip())
    return "\n".join(chunks).strip()


class OfdVoucherExtractor:
    """国标 OFD 电子发票抽取器：内嵌 XML → 版式文字 → 转曲矢量路径 OCR 兜底。"""

    media_types: tuple[str, ...] = ("application/ofd",)

    def extract(self, raw: bytes, filename: str = "") -> ExtractedVoucher | None:
        del filename
        infos = validate_ofd_archive(raw, require_signature_files=True)
        xml_infos = sorted(
            (info for info in infos if not info.is_dir() and info.filename.lower().endswith(".xml")),
            key=lambda info: _priority_sort_key(info.filename),
        )

        page_lines: list[str] = []
        page_xml_bytes: list[bytes] = []
        res_xml_bytes: list[bytes] = []
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for info in xml_infos:
                member_bytes = _read_zip_member(archive, info)
                lower_name = info.filename.lower()
                if lower_name.endswith("ofd.xml"):
                    reject_unsafe_xml(member_bytes)
                    continue
                if "documentres" in lower_name or lower_name.endswith("res.xml"):
                    res_xml_bytes.append(member_bytes)
                    continue
                parsed = parse_einvoice_xml(member_bytes)
                if parsed is not None:
                    invoice_number = str(parsed["invoice_number"])
                    default_code = "DIGITAL" if len(invoice_number) == 20 else ""
                    return ExtractedVoucher(
                        format="ofd",
                        kind="einvoice_ofd",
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
                        extractor="ofd_embedded_xml",
                    )
                if "page" in lower_name and "content" in lower_name:
                    page_xml_bytes.append(member_bytes)
                    page_lines.extend(_extract_ofd_page_text(member_bytes))

        combined_text = "\n".join(page_lines).strip()
        extractor_used = "ofd_page_text"
        if not combined_text and page_xml_bytes:
            draw_params = _parse_draw_params(res_xml_bytes)
            combined_text = _extract_ofd_vector_via_ocr(page_xml_bytes, draw_params)
            if combined_text:
                extractor_used = "ofd_vector_ocr"

        if combined_text:
            fields = extract_fields_from_text(combined_text)
            return ExtractedVoucher(
                format="ofd",
                kind="einvoice_ofd",
                trust="L1",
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
                extractor=extractor_used,
                raw_text_excerpt=combined_text[:500],
            )

        return ExtractedVoucher(
            format="ofd",
            kind="einvoice_ofd",
            trust="L1",
            confidence="none",
            extractor="ofd_archive",
        )
