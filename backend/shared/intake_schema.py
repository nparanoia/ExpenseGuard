"""个人端与企业端共用的 Standard Intake API 契约模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class IntakeLine(BaseModel):
    amount: str
    spent_date: str
    category: str
    quantity: int = 1
    merchant: str = ""
    description: str = ""
    city: str = "上海"
    no_invoice: bool = False
    explanation: str = ""
    invoice_code: str = ""
    invoice_number: str = ""
    item_name: str = ""
    source_item_id: str = ""
    file_id: str = ""


class IntakeSubmissionRequest(BaseModel):
    external_ref: str
    reason: str = ""
    reason_tags: list[str] = Field(default_factory=list)
    client_name: str = ""
    reason_note: str = ""
    lines: list[IntakeLine] = Field(min_length=1)


class IntakeStatusResponse(BaseModel):
    id: str
    status: str
    version: int
    fast_path: bool
    risk: str | None = None
    evidence_chain: list[str] = Field(default_factory=list)
    reject_reason: str = ""
    summary: str = ""
