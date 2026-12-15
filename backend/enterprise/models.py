"""企业库表。金额用分。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(200), unique=True)
    department_id: Mapped[str] = mapped_column(String(20), index=True)
    department_name: Mapped[str] = mapped_column(String(100))
    rank: Mapped[str] = mapped_column(String(40))
    city: Mapped[str] = mapped_column(String(40), default="上海")
    manager_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class LoginGuard(Base):
    __tablename__ = "login_guards"

    email: Mapped[str] = mapped_column(String(200), primary_key=True)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[str | None] = mapped_column(String(40), nullable=True)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    employee_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    roles: Mapped[str] = mapped_column(String(200), default="employee")
    name: Mapped[str] = mapped_column(String(100), default="")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[str] = mapped_column(String(40))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class AdapterSetting(Base):
    __tablename__ = "adapter_settings"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class PolicySetting(Base):
    __tablename__ = "policy_settings"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class BindingCode(Base):
    __tablename__ = "binding_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(20), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Claim(Base):
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint("external_ref"),
        Index("ix_claims_emp_status_created", "employee_id", "status", "created_at"),
        Index("ix_claims_dept_month_status", "department_id", "spend_month", "status"),
        Index("ix_claims_status_risk_created", "status", "risk", "created_at"),
        Index("ix_claims_created_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(20), index=True)
    department_id: Mapped[str] = mapped_column(String(20), default="", index=True)
    channel: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    investigation_rounds: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text, default="")
    total_fen: Mapped[int] = mapped_column(Integer)
    risk: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fast_path: Mapped[bool] = mapped_column(Boolean, default=False)
    no_invoice: Mapped[bool] = mapped_column(Boolean, default=False)
    spend_month: Mapped[str] = mapped_column(String(7), default="", index=True)
    min_spent_date: Mapped[str] = mapped_column(String(10), default="")
    max_spent_date: Mapped[str] = mapped_column(String(10), default="")
    search_text: Mapped[str] = mapped_column(Text, default="")
    external_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    snapshot_json: Mapped[str] = mapped_column(Text)
    prediction_json: Mapped[str] = mapped_column(Text)
    evidence_json: Mapped[str] = mapped_column(Text)
    reject_reason: Mapped[str] = mapped_column(Text, default="")
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_trace_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class ClaimLine(Base):
    """规范化报销明细表：支撑 SQL 级类别聚合、月份下推与年度无票额度 SUM 查询。"""

    __tablename__ = "claim_lines"
    __table_args__ = (
        Index("ix_claim_lines_dept_cmonth_status_cat", "department_id", "claim_month", "claim_status", "category"),
        Index("ix_claim_lines_emp_noinv_date_status", "employee_id", "no_invoice", "spent_date", "claim_status"),
        Index("ix_claim_lines_claim_smonth", "claim_id", "spend_month"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(36), index=True)
    line_index: Mapped[int] = mapped_column(Integer, default=0)
    employee_id: Mapped[str] = mapped_column(String(20), index=True)
    department_id: Mapped[str] = mapped_column(String(20), default="", index=True)
    claim_status: Mapped[str] = mapped_column(String(30), index=True)
    amount_fen: Mapped[int] = mapped_column(Integer)
    spent_date: Mapped[str] = mapped_column(String(10), default="", index=True)
    spend_month: Mapped[str] = mapped_column(String(7), default="", index=True)
    claim_month: Mapped[str] = mapped_column(String(7), default="", index=True)
    category: Mapped[str] = mapped_column(String(40), default="", index=True)
    merchant: Mapped[str] = mapped_column(String(200), default="")
    no_invoice: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class ClaimVersion(Base):
    __tablename__ = "claim_versions"
    __table_args__ = (UniqueConstraint("claim_id", "version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    reason_tags_json: Mapped[str] = mapped_column(Text, default="[]")
    client_name: Mapped[str] = mapped_column(String(120), default="")
    reason_note: Mapped[str] = mapped_column(Text, default="")
    total_fen: Mapped[int] = mapped_column(Integer)
    risk: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fast_path: Mapped[bool] = mapped_column(Boolean, default=False)
    no_invoice: Mapped[bool] = mapped_column(Boolean, default=False)
    status_at_submit: Mapped[str] = mapped_column(String(30))
    snapshot_json: Mapped[str] = mapped_column(Text)
    approver_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    prediction_json: Mapped[str] = mapped_column(Text, default="{}")
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_trace_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(20))
    actor_employee_id: Mapped[str] = mapped_column(String(20))
    decision: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class InvoiceUse(Base):
    __tablename__ = "invoice_uses"
    __table_args__ = (UniqueConstraint("invoice_code", "invoice_number"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    invoice_code: Mapped[str] = mapped_column(String(40))
    invoice_number: Mapped[str] = mapped_column(String(40))
    claim_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(30))


class Idempotency(Base):
    __tablename__ = "idempotency"
    __table_args__ = (UniqueConstraint("code_hash", "key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(80))
    claim_id: Mapped[str] = mapped_column(String(36))
    response_json: Mapped[str] = mapped_column(Text)


class RiskJob(Base):
    __tablename__ = "risk_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), index=True, default="pending")
    locked_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    locked_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    last_error: Mapped[str] = mapped_column(Text, default="")
    case_json: Mapped[str] = mapped_column(Text)
    judged_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())
    updated_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class Acknowledgement(Base):
    __tablename__ = "acknowledgements"

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    accepted_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class DelegateSetting(Base):
    __tablename__ = "delegate_settings"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    level1: Mapped[str] = mapped_column(String(20))
    finance: Mapped[str] = mapped_column(String(20))
    finance_delegate: Mapped[str] = mapped_column(String(20))


class StoredFile(Base):
    __tablename__ = "stored_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    employee_id: Mapped[str] = mapped_column(String(20), index=True)
    claim_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    filename: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(80))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(40))
    object_id: Mapped[str] = mapped_column(String(36))
    before: Mapped[str] = mapped_column(Text, default="")
    after: Mapped[str] = mapped_column(Text, default="")
    channel: Mapped[str] = mapped_column(String(20), default="")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class AuditReport(Base):
    __tablename__ = "audit_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    triggered_by: Mapped[str] = mapped_column(String(80))
    month: Mapped[str] = mapped_column(String(16), default="")
    status: Mapped[str] = mapped_column(String(24), default="completed")
    departments_scanned: Mapped[int] = mapped_column(Integer, default=0)
    claims_scanned: Mapped[int] = mapped_column(Integer, default=0)
    findings_count: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")
    findings_json: Mapped[str] = mapped_column(Text, default="[]")
    slices_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())


class EpisodicMemory(Base):
    """Human-in-the-Loop 情景记忆库：沉淀人工复核/推翻结论与典型审计判例，供后续 Agent 检索复用。"""

    __tablename__ = "episodic_memories"
    __table_args__ = (
        Index("ix_episodic_dept_cat_created", "department_id", "category", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    source: Mapped[str] = mapped_column(String(30), default="human_decision")
    department_id: Mapped[str] = mapped_column(String(20), default="", index=True)
    category: Mapped[str] = mapped_column(String(40), default="", index=True)
    merchant: Mapped[str] = mapped_column(String(120), default="")
    rule_flags_json: Mapped[str] = mapped_column(Text, default="[]")
    model_recommendation: Mapped[str] = mapped_column(String(40), default="")
    human_decision: Mapped[str] = mapped_column(String(20), default="")
    is_override: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    actor_stage: Mapped[str] = mapped_column(String(20), default="")
    lesson: Mapped[str] = mapped_column(Text, default="")
    case_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(40), default=lambda: utcnow().isoformat())
