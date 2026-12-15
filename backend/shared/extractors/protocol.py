"""电子凭证抽取统一数据结构与可插拔 Protocol。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class VoucherExtractorError(ValueError):
    """凭证文件校验失败或存在安全风险（如 DTD/实体注入、OFD 压缩包炸弹）。"""


@dataclass(frozen=True, slots=True)
class ExtractedVoucher:
    """跨格式凭证抽取的标准化结果（XML / OFD / PDF / 图像）。"""

    format: str
    kind: str
    trust: str
    invoice_number: str = ""
    invoice_code: str = ""
    amount: str = ""
    issue_date: str = ""
    ride_date: str = ""
    seller: str = ""
    seller_tax_id: str = ""
    buyer: str = ""
    item_name: str = ""
    item_names: tuple[str, ...] = ()
    travel_route: str = ""
    is_refund_fee: bool = False
    is_red_invoice: bool = False
    confidence: str = "none"
    extractor: str = ""
    raw_text_excerpt: str = ""

    def to_recognize_fields(self) -> dict[str, str]:
        """转为前端识别回填所需的扁平字段字典；出行类优先回填乘车/出行日期。"""
        return {
            "amount": self.amount,
            "spent_date": self.ride_date or self.issue_date,
            "merchant": self.seller,
            "invoice_code": self.invoice_code,
            "invoice_number": self.invoice_number,
            "item_name": self.item_name,
            "travel_route": self.travel_route,
        }


class VoucherExtractor(Protocol):
    """单格式电子凭证抽取器接口，便于后续扩展 VLM 或专用票据引擎。"""

    media_types: tuple[str, ...]

    def extract(self, raw: bytes, filename: str = "") -> ExtractedVoucher | None:
        """从原始字节中抽取结构化票面信息；无法识别时返回 None。"""
        ...
