"""图像票据本地离线 OCR（RapidOCR）与可选多模态 VLM 兜底抽取器。"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import threading
from datetime import date

import httpx

from backend.shared.extractors.protocol import ExtractedVoucher
from backend.shared.extractors.text_parser import extract_fields_from_text
from backend.shared.money import format_yuan, parse_yuan

logger = logging.getLogger(__name__)

_OCR_LOCK = threading.Lock()
_OCR_ENGINE: object | None = None
_OCR_INIT_FAILED = False


def _get_ocr_engine():
    global _OCR_ENGINE, _OCR_INIT_FAILED
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_INIT_FAILED:
        return None
    with _OCR_LOCK:
        if _OCR_ENGINE is not None:
            return _OCR_ENGINE
        if _OCR_INIT_FAILED:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]

            _OCR_ENGINE = RapidOCR()
        except Exception:
            logger.debug("RapidOCR initialization unavailable", exc_info=True)
            _OCR_INIT_FAILED = True
            return None
        return _OCR_ENGINE


def ocr_image_bytes(raw: bytes) -> tuple[str, str]:
    """对 PNG/JPEG 图像做本地离线 OCR 识字；坏图或无法识别返回空文本。"""
    try:
        from PIL import Image
        import numpy as np  # type: ignore[import-not-found]
    except ImportError:
        return ("", "image_no_deps")

    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            arr = np.asarray(rgb)
    except Exception:
        return ("", "image_invalid")

    engine = _get_ocr_engine()
    if engine is None:
        return ("", "image_no_ocr_engine")

    try:
        result, _ = engine(arr)  # type: ignore[operator]
    except Exception:
        logger.debug("RapidOCR inference failed", exc_info=True)
        return ("", "image_ocr_error")

    if not result:
        return ("", "image_ocr_empty")
    lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
    joined = "\n".join(lines).strip()
    if not joined:
        return ("", "image_ocr_empty")
    return (joined, "image_rapidocr")


def _detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    return "image/jpeg"


def _extract_via_vlm(
    raw: bytes,
    media_type: str,
    *,
    http_post=None,
) -> ExtractedVoucher | None:
    """仅在显式配置 EXPENSE_VLM_API_KEY + EXPENSE_VLM_MODEL 时启用 OpenAI 兼容视觉兜底。"""
    api_key = (os.environ.get("EXPENSE_VLM_API_KEY") or "").strip()
    model = (os.environ.get("EXPENSE_VLM_MODEL") or "").strip()
    if not api_key or not model:
        return None
    base_url = (os.environ.get("EXPENSE_VLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    b64 = base64.b64encode(raw).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是财务票据信息抽取助手。只返回 JSON，包含字段："
                    "invoice_number, invoice_code, amount, issue_date, seller, item_name, travel_route。"
                    "看不清或不存在的字段留空字符串，严禁猜测或编造金额与发票号。"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "请提取这张报销凭证的关键字段。"},
                    {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{b64}"}},
                ],
            },
        ],
    }
    sender = http_post or httpx.post
    try:
        resp = sender(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=25.0,
        )
        if getattr(resp, "status_code", 500) >= 400:
            return None
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content) if isinstance(content, str) else content
    except Exception:
        logger.debug("VLM fallback failed", exc_info=True)
        return None

    amount_norm = ""
    raw_amount = str(parsed.get("amount") or "").replace(",", "").strip()
    if raw_amount:
        try:
            fen = parse_yuan(raw_amount)
            if fen > 0:
                amount_norm = format_yuan(fen)
        except ValueError:
            amount_norm = ""

    issue_date = str(parsed.get("issue_date") or "").strip()[:10]
    try:
        date.fromisoformat(issue_date)
    except ValueError:
        issue_date = ""

    invoice_number = str(parsed.get("invoice_number") or "").strip()
    invoice_code = str(parsed.get("invoice_code") or "").strip()
    seller = str(parsed.get("seller") or "").strip()[:80]
    item_name = str(parsed.get("item_name") or "").strip()[:200]
    travel_route = str(parsed.get("travel_route") or "").strip()[:80]
    if not any((amount_norm, invoice_number, seller, item_name, travel_route)):
        return None
    confidence = "medium" if amount_norm else "low"
    return ExtractedVoucher(
        format="image",
        kind="invoice_image",
        trust="L2",
        invoice_number=invoice_number,
        invoice_code=invoice_code,
        amount=amount_norm,
        issue_date=issue_date,
        seller=seller,
        item_name=item_name,
        item_names=(item_name,) if item_name else (),
        travel_route=travel_route,
        confidence=confidence,
        extractor="image_vlm",
    )


class ImageVoucherExtractor:
    """PNG / JPEG 发票截图抽取器：优先离线 RapidOCR，必要时走可配置 VLM。"""

    media_types: tuple[str, ...] = ("image/png", "image/jpeg")

    def extract(self, raw: bytes, filename: str = "") -> ExtractedVoucher | None:
        del filename
        text, engine = ocr_image_bytes(raw)
        if text:
            fields = extract_fields_from_text(text)
            if fields["confidence"] != "none":
                return ExtractedVoucher(
                    format="image",
                    kind="invoice_image",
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

        if engine != "image_invalid":
            vlm_result = _extract_via_vlm(raw, _detect_image_mime(raw))
            if vlm_result is not None:
                return vlm_result

        return ExtractedVoucher(
            format="image",
            kind="invoice_image",
            trust="L2",
            confidence="none",
            extractor="image_invalid" if engine == "image_invalid" else "image_passthrough",
        )
