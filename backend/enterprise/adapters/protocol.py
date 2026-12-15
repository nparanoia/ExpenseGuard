"""企业数据源 Adapter 统一协议。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

ADAPTER_NAMES = ("invoice_verify", "attendance", "travel", "crm", "calendar")
ADAPTER_DIMENSIONS = {
    "invoice_verify": "发票查验",
    "attendance": "考勤",
    "travel": "差旅",
    "crm": "客户拜访",
    "calendar": "日历",
}


@dataclass
class SourceResult:
    available: bool
    dimension: str
    records: list[dict] = field(default_factory=list)
    lookup: dict | None = None


class EnterpriseSources(Protocol):
    def invoice_verify(self, lines: list[dict]) -> SourceResult: ...

    def attendance(self, employee_id: str, dates: list[str] | None = None) -> SourceResult: ...

    def travel(self, employee_id: str, dates: list[str] | None = None) -> SourceResult: ...

    def calendar(self, employee_id: str, dates: list[str] | None = None) -> SourceResult: ...

    def crm_lookup(self, employee_id: str, client_name: str = "") -> SourceResult: ...

    def receipt_similarity(self, sha256s: list[str]) -> SourceResult: ...
