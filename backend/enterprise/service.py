"""提交、上下文组装和审批。判定调用已有的规则引擎。"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import date
from pathlib import Path
from dataclasses import dataclass

from sqlalchemy import and_, case, delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.enterprise.adapters.protocol import ADAPTER_NAMES
from backend.enterprise.adapters.registry import AdapterRegistry
from backend.enterprise.agents.investigate import MAX_INVESTIGATION_ROUNDS
from backend.enterprise.memory import record_episodic_memory, retrieve_similar_memories
from backend.enterprise.mocks.sources import MockEnterpriseSources, default_enabled
from backend.enterprise.observability import publish_human_feedback
from backend.enterprise.models import (
    AdapterSetting,
    Approval,
    AuditLog,
    BindingCode,
    Claim,
    ClaimLine,
    ClaimVersion,
    Employee,
    Idempotency,
    InvoiceUse,
    LoginGuard,
    RiskJob,
    StoredFile,
    User,
    utcnow,
)
from backend.enterprise.risk.evaluate import judge
from backend.enterprise.risk.rules import resolve_approvers
from backend.enterprise.security import hash_binding
from backend.enterprise.vouchers import VoucherError, build_zero_trust_voucher, detect_media_type
from backend.shared.cache import CacheClient
from backend.shared.categories import CATEGORIES, REASON_TAGS
from backend.shared.extractors import extract_voucher
from backend.shared.metrics import METRICS, get_trace_id
from backend.shared.money import format_yuan, parse_yuan
from backend.shared.redact import redact_text
from backend.shared.storage import StorageBackend

OCCUPYING = {"checking", "need_info", "mgr_review", "fin_review", "approved", "archived"}


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


@dataclass
class LineInput:
    amount: str
    spent_date: str
    category: str
    quantity: int
    merchant: str
    description: str
    city: str
    no_invoice: bool
    explanation: str
    invoice_code: str
    invoice_number: str
    item_name: str
    source_item_id: str = ""
    file_id: str = ""


def _compose_reason(
    reason: str,
    reason_tags: list[str] | None,
    client_name: str,
    reason_note: str,
) -> tuple[str, list[str], str, str]:
    clean_tags = [str(tag).strip() for tag in (reason_tags or []) if str(tag).strip()]
    unknown = [tag for tag in clean_tags if tag not in REASON_TAGS]
    if unknown:
        raise ServiceError(400, f"不支持的事由标签：{', '.join(unknown)}")
    clean_reason = (reason or "").strip()
    clean_client = (client_name or "").strip()
    clean_note = (reason_note or "").strip()
    if not clean_reason and not clean_tags:
        raise ServiceError(400, "请填写事由或选择事由标签")
    if not clean_reason:
        parts = ["、".join(clean_tags)]
        if clean_client:
            parts.append(f"客户：{clean_client}")
        if clean_note:
            parts.append(clean_note)
        clean_reason = "；".join(parts)
    return clean_reason, clean_tags, clean_client, clean_note


def normalize_lines(
    raw_lines: list[LineInput],
    db: Session | None = None,
    employee_id: str | None = None,
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
) -> tuple[list[dict], int]:
    if not raw_lines:
        raise ServiceError(400, "至少要有一条明细")
    lines: list[dict] = []
    total = 0
    folder = uploads_dir or UPLOADS
    for line in raw_lines:
        if line.category not in CATEGORIES:
            raise ServiceError(400, "类别不在公司报销范围内")
        if line.quantity < 1:
            raise ServiceError(400, "数量至少为 1")
        spent_date_text = (line.spent_date or "").strip()
        if len(spent_date_text) != 10:
            raise ServiceError(400, "消费日期格式应为 YYYY-MM-DD")
        try:
            date.fromisoformat(spent_date_text)
        except ValueError as exc:
            raise ServiceError(400, "消费日期格式应为 YYYY-MM-DD") from exc
        try:
            fen = parse_yuan(line.amount)
        except ValueError as exc:
            raise ServiceError(400, str(exc)) from exc
        amount = format_yuan(fen)
        normalized = LineInput(**{**line.__dict__, "amount": amount, "spent_date": spent_date_text})
        stored = None
        if normalized.file_id:
            if db is None or not employee_id:
                raise ServiceError(400, "附件不存在")
            stored = db.get(StoredFile, normalized.file_id)
            if stored is None or stored.employee_id != employee_id:
                raise ServiceError(400, "附件不存在")
        try:
            voucher = build_zero_trust_voucher(normalized, stored, folder, storage=storage)
        except VoucherError as exc:
            raise ServiceError(400, str(exc)) from exc
        lines.append(
            {
                "amount": amount,
                "spent_date": normalized.spent_date,
                "spent_at": None,
                "category": normalized.category,
                "quantity": normalized.quantity,
                "merchant": normalized.merchant,
                "description": normalized.description,
                "city": normalized.city or "上海",
                "no_invoice": normalized.no_invoice,
                "explanation": normalized.explanation,
                "primary_voucher": voucher,
                "supplements": [],
                "source_item_id": normalized.source_item_id,
            }
        )
        total += fen
    return lines, total


def _resolve_department_id(
    employee_id: str,
    *,
    company: dict | None = None,
    people: dict | None = None,
    db: Session | None = None,
) -> str:
    if people and employee_id in people:
        return str((people[employee_id] or {}).get("department_id") or "UNASSIGNED")
    if company:
        person = next((p for p in company.get("employees") or [] if p.get("id") == employee_id), None)
        if person is not None:
            return str(person.get("department_id") or "UNASSIGNED")
    if db is not None:
        emp = db.get(Employee, employee_id)
        if emp is not None:
            return str(emp.department_id or "UNASSIGNED")
    return "UNASSIGNED"


def _build_search_text(claim_id: str, reason: str, snapshot: dict) -> str:
    parts = [
        claim_id.lower(),
        (reason or "").lower(),
        str(snapshot.get("client_name") or "").lower(),
        str(snapshot.get("reason_note") or "").lower(),
        " ".join(str(t).lower() for t in (snapshot.get("reason_tags") or [])),
    ]
    for line in snapshot.get("lines") or []:
        pv = line.get("primary_voucher") or {}
        parts.extend(
            [
                str(line.get("merchant") or "").lower(),
                str(line.get("category") or "").lower(),
                str(line.get("description") or "").lower(),
                str(pv.get("item_name") or "").lower(),
            ]
        )
    return "\n".join(parts)


def _sync_claim_index_columns(claim: Claim, snapshot: dict, *, department_id: str) -> None:
    spend_dates = _claim_spend_dates(claim, snapshot)
    claim.department_id = department_id or "UNASSIGNED"
    claim.spend_month = min(d[:7] for d in spend_dates) if spend_dates else str(claim.created_at or "")[:7]
    claim.min_spent_date = min(spend_dates) if spend_dates else ""
    claim.max_spent_date = max(spend_dates) if spend_dates else ""
    claim.search_text = _build_search_text(claim.id, claim.reason, snapshot)


def _replace_claim_lines(db: Session, claim: Claim, lines: list[dict]) -> None:
    db.execute(delete(ClaimLine).where(ClaimLine.claim_id == claim.id))
    for idx, line in enumerate(lines):
        spent_date = str(line.get("spent_date") or "")[:10]
        db.add(
            ClaimLine(
                id=str(uuid.uuid4()),
                claim_id=claim.id,
                line_index=idx,
                employee_id=claim.employee_id,
                department_id=claim.department_id or "UNASSIGNED",
                claim_status=claim.status,
                amount_fen=parse_yuan(str(line.get("amount") or "0.00")),
                spent_date=spent_date,
                spend_month=spent_date[:7] if len(spent_date) >= 7 else "",
                claim_month=claim.spend_month or (spent_date[:7] if len(spent_date) >= 7 else ""),
                category=str(line.get("category") or "其他"),
                merchant=str(line.get("merchant") or "")[:200],
                no_invoice=bool(line.get("no_invoice")),
            )
        )


def sync_claim_line_status(db: Session, claim_id: str, new_status: str) -> None:
    """状态变更时同步更新规范化明细表 claim_lines 的状态。"""
    db.execute(update(ClaimLine).where(ClaimLine.claim_id == claim_id).values(claim_status=new_status))


def backfill_claim_indexes(db: Session, people: dict) -> int:
    """启动时回填历史存量单据的冗余索引列与 claim_lines，已有索引的单据 O(1) 跳过。"""
    missing_line_exists = ~exists(select(1).where(ClaimLine.claim_id == Claim.id))
    rows = db.scalars(
        select(Claim).where(
            or_(
                Claim.spend_month == "",
                Claim.search_text == "",
                Claim.department_id == "",
                missing_line_exists,
            )
        )
    ).all()
    if not rows:
        return 0
    claims_with_lines = set(
        db.scalars(select(ClaimLine.claim_id).where(ClaimLine.claim_id.in_([r.id for r in rows]))).all()
    )
    for claim in rows:
        snap = json.loads(claim.snapshot_json or "{}")
        dept_id = _resolve_department_id(claim.employee_id, people=people, db=db)
        _sync_claim_index_columns(claim, snap, department_id=dept_id)
        if claim.id not in claims_with_lines:
            _replace_claim_lines(db, claim, snap.get("lines") or [])
    db.commit()
    return len(rows)


def _history(db: Session, employee_id: str, skip_claim_id: str | None) -> list[dict]:
    stmt = select(Claim).where(
        Claim.employee_id == employee_id,
        Claim.status.in_(OCCUPYING),
    )
    if skip_claim_id and skip_claim_id != "preview":
        stmt = stmt.where(Claim.id != skip_claim_id)
    rows = db.scalars(stmt).all()
    history = []
    for claim in rows:
        snapshot = json.loads(claim.snapshot_json)
        for index, line in enumerate(snapshot["lines"]):
            history.append(
                {
                    "id": f"hist-{claim.id}-{index}",
                    "status": "approved" if claim.status in {"approved", "archived"} else claim.status,
                    "no_invoice": line["no_invoice"],
                    "amount": line["amount"],
                    "category": line["category"],
                    "quantity": line["quantity"],
                    "spent_date": line["spent_date"],
                    "spent_at": line.get("spent_at"),
                    "merchant": line["merchant"],
                }
            )
    return history


def adapter_flags(db: Session) -> dict[str, bool]:
    flags = default_enabled()
    for row in db.scalars(select(AdapterSetting)).all():
        if row.name in flags:
            flags[row.name] = row.enabled
    return flags


def set_adapter(db: Session, name: str, enabled: bool, actor: str = "admin") -> dict[str, bool]:
    if name not in ADAPTER_NAMES:
        raise ServiceError(404, "没有这个数据源")
    flags_before = adapter_flags(db)
    before_state = "on" if flags_before.get(name, True) else "off"
    after_state = "on" if enabled else "off"
    row = db.get(AdapterSetting, name)
    if row is None:
        row = AdapterSetting(name=name, enabled=enabled)
        db.add(row)
    else:
        row.enabled = enabled
    _audit(db, actor, "adapter_toggle", name, before_state, after_state, "ADMIN")
    db.commit()
    return adapter_flags(db)


def _occupied(
    db: Session,
    *,
    skip_claim_id: str | None = None,
    lines: list[dict] | None = None,
) -> list[dict]:
    stmt = select(InvoiceUse).where(InvoiceUse.status.in_(OCCUPYING))
    if skip_claim_id:
        stmt = stmt.where(InvoiceUse.claim_id != skip_claim_id)
    if lines is not None:
        nums = {
            str((line.get("primary_voucher") or {}).get("invoice_number") or "").strip()
            for line in lines
            if str((line.get("primary_voucher") or {}).get("invoice_number") or "").strip()
        }
        if not nums:
            return []
        stmt = stmt.where(InvoiceUse.invoice_number.in_(nums))
    rows = db.scalars(stmt).all()
    return [
        {
            "id": row.id,
            "invoice_code": row.invoice_code,
            "invoice_number": row.invoice_number,
            "claim_id": row.claim_id,
            "status": row.status,
        }
        for row in rows
    ]


def _replace_invoices(db: Session, claim: Claim, lines: list[dict]) -> None:
    current = db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all()
    for row in current:
        db.delete(row)
    if claim.status not in OCCUPYING:
        return
    for line in lines:
        voucher = line.get("primary_voucher") or {}
        number = voucher.get("invoice_number")
        code = voucher.get("invoice_code")
        if not number or not code:
            continue
        db.add(
            InvoiceUse(
                id=str(uuid.uuid4()),
                invoice_code=code,
                invoice_number=number,
                claim_id=claim.id,
                status=claim.status,
            )
        )


def can_read_claim(user: User, claim: Claim, people: dict) -> bool:
    roles = set(user.roles.split(","))
    if "admin" in roles:
        return False
    if user.employee_id == claim.employee_id:
        return True
    person = people.get(claim.employee_id)
    actor = people.get(user.employee_id or "")
    if person and actor and "manager" in roles and person["department_id"] == actor["department_id"]:
        return claim.status != "draft"
    if "finance" in roles and claim.status in {"fin_review", "approved", "archived"}:
        return True
    if "audit" in roles:
        return True
    return False


def claim_body(claim: Claim) -> dict:
    snapshot = json.loads(claim.snapshot_json or "{}")
    return {
        "id": claim.id,
        "employee_id": claim.employee_id,
        "channel": claim.channel,
        "status": claim.status,
        "version": claim.version,
        "investigation_rounds": claim.investigation_rounds,
        "reason": redact_text(claim.reason),
        "reason_tags": snapshot.get("reason_tags") or [],
        "client_name": redact_text(snapshot.get("client_name") or ""),
        "reason_note": redact_text(snapshot.get("reason_note") or ""),
        "total": format_yuan(claim.total_fen),
        "risk": claim.risk,
        "fast_path": claim.fast_path,
        "no_invoice": claim.no_invoice,
        "external_ref": claim.external_ref,
        "evidence_chain": [redact_text(line) for line in json.loads(claim.evidence_json or "[]")],
        "tool_trace": json.loads(claim.tool_trace_json or "[]"),
        "lines": [_redact_line(line) for line in snapshot.get("lines", [])],
        "reject_reason": redact_text(claim.reject_reason or ""),
        "trace_id": claim.trace_id,
        "summary": _summary(claim),
        "created_at": claim.created_at,
    }


def _summary(claim: Claim) -> str:
    risk_text = {"low": "低", "medium": "中", "high": "高"}.get(claim.risk or "", "")
    parts = [f"{format_yuan(claim.total_fen)} 元", redact_text(claim.reason)]
    if claim.no_invoice:
        parts.append("需确认业务知情")
    if claim.fast_path:
        parts.append("未进入调查")
    elif risk_text:
        parts.append(f"风险{risk_text}")
    if claim.reject_reason:
        parts.append("驳回：" + redact_text(claim.reject_reason))
    return " · ".join(part for part in parts if part)


def _redact_line(line: dict) -> dict:
    hidden = dict(line)
    for key in ("description", "explanation", "merchant"):
        if isinstance(hidden.get(key), str):
            hidden[key] = redact_text(hidden[key])
    return hidden


def submit_claim(
    db: Session,
    company: dict,
    *,
    employee_id: str,
    channel: str,
    reason: str = "",
    raw_lines: list[LineInput],
    reason_tags: list[str] | None = None,
    client_name: str = "",
    reason_note: str = "",
    external_ref: str | None = None,
    idempotency_key: str | None = None,
    code_hash: str | None = None,
    claim_id: str | None = None,
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
    cache: CacheClient | None = None,
) -> tuple[dict, int]:
    composed_reason, clean_tags, clean_client, clean_note = _compose_reason(
        reason, reason_tags, client_name, reason_note
    )
    if idempotency_key and code_hash and not claim_id:
        prior = db.scalars(
            select(Idempotency).where(Idempotency.key == idempotency_key, Idempotency.code_hash == code_hash)
        ).first()
        if prior:
            return json.loads(prior.response_json), 200

    lines, total = normalize_lines(raw_lines, db, employee_id, uploads_dir=uploads_dir, storage=storage)
    claim = None
    if claim_id:
        claim = db.get(Claim, claim_id)
        if claim is None or claim.employee_id != employee_id:
            raise ServiceError(404, "找不到这张报销单")
        if claim.status not in {"rejected", "draft"}:
            raise ServiceError(409, "这张报销单正在处理或已经通过，不能再次提交")
    elif external_ref:
        claim = db.scalars(select(Claim).where(Claim.external_ref == external_ref)).first()
        if claim:
            if claim.employee_id != employee_id:
                raise ServiceError(409, "外部单号已被其他员工占用")
            if claim.status not in {"rejected", "draft"}:
                raise ServiceError(409, "这张报销单正在处理或已经通过，不能再次提交")
    if claim is None:
        claim = Claim(
            id=str(uuid.uuid4()),
            employee_id=employee_id,
            channel=channel,
            status="draft",
            version=1,
            investigation_rounds=0,
            reason=composed_reason,
            total_fen=total,
            external_ref=external_ref,
            snapshot_json="{}",
            prediction_json="{}",
            evidence_json="[]",
            created_at=utcnow().isoformat(),
        )
        db.add(claim)
    else:
        claim.version += 1
        claim.reason = composed_reason
        claim.total_fen = total
        claim.channel = channel

    snapshot = {
        "reason": claim.reason,
        "reason_tags": clean_tags,
        "client_name": clean_client,
        "reason_note": clean_note,
        "lines": lines,
    }
    context, disabled = AdapterRegistry(MockEnterpriseSources(), adapter_flags(db)).build_context(
        employee_id,
        _history(db, employee_id, claim.id),
        _occupied(db, skip_claim_id=claim.id, lines=lines),
        lines,
        client_name=clean_client,
    )
    case = {
        "employee_id": employee_id,
        "claim_id": claim.id,
        "adapters_disabled": disabled,
        "claim": snapshot,
        "context": context,
        "investigation_round": 1,
        "prior_questions": [],
        "request_trace_id": get_trace_id(),
    }
    result = judge(case, company)
    prediction = result["prediction"]
    prediction["flags"] = list(result.get("flags") or [])
    needs_investigation = not prediction["layer1_rejected"] and not prediction["fast_path"]
    dept_id = _resolve_department_id(employee_id, company=company, db=db)
    if needs_investigation:
        primary_cat = str((lines[0] if lines else {}).get("category") or "")
        q_text = " ".join(
            [
                composed_reason,
                clean_note,
                " ".join(str(line.get("merchant") or "") for line in lines),
                " ".join(str((line.get("primary_voucher") or {}).get("item_name") or "") for line in lines),
            ]
        )
        context["similar_cases"] = retrieve_similar_memories(
            db,
            query_text=q_text,
            department_id=dept_id,
            category=primary_cat,
            rule_flags=list(result.get("flags") or []),
            top_k=5,
        )
    before = claim.status
    if needs_investigation:
        result["evidence_chain"].append("调查已在后台进行，页面会自动更新。")
        claim.status = "checking"
        claim.investigation_rounds = 1
        outcome_label = "checking"
    else:
        claim.status = prediction["status"]
        claim.investigation_rounds = 0
        outcome_label = "layer1_rejected" if prediction["layer1_rejected"] else "fast_path"
    METRICS.inc_counter(
        "risk_decisions_total",
        labels={"outcome": outcome_label},
        help_text="Total rule engine routing decisions",
    )
    claim.risk = prediction["risk"]
    claim.fast_path = prediction["fast_path"]
    claim.no_invoice = any(line["no_invoice"] for line in lines)
    claim.snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    claim.prediction_json = json.dumps(prediction, ensure_ascii=False)
    claim.evidence_json = json.dumps(result["evidence_chain"], ensure_ascii=False)
    claim.tool_trace_json = "[]"
    claim.reject_reason = ""
    _sync_claim_index_columns(claim, snapshot, department_id=dept_id)
    _replace_claim_lines(db, claim, lines)

    approver_snapshot = resolve_approvers(employee_id, company)
    db.add(
        ClaimVersion(
            id=str(uuid.uuid4()),
            claim_id=claim.id,
            version=claim.version,
            reason=claim.reason,
            reason_tags_json=json.dumps(clean_tags, ensure_ascii=False),
            client_name=clean_client,
            reason_note=clean_note,
            total_fen=total,
            risk=claim.risk,
            fast_path=claim.fast_path,
            no_invoice=claim.no_invoice,
            status_at_submit=claim.status,
            snapshot_json=claim.snapshot_json,
            approver_snapshot_json=json.dumps(approver_snapshot, ensure_ascii=False),
            prediction_json=claim.prediction_json,
            evidence_json=claim.evidence_json,
            tool_trace_json=claim.tool_trace_json,
            created_at=utcnow().isoformat(),
        )
    )
    for raw_line in raw_lines:
        if raw_line.file_id:
            stored = db.get(StoredFile, raw_line.file_id)
            if stored is not None and stored.employee_id == employee_id:
                stored.claim_id = claim.id

    if needs_investigation:
        db.add(
            RiskJob(
                id=str(uuid.uuid4()),
                claim_id=claim.id,
                version=claim.version,
                status="pending",
                max_attempts=3,
                case_json=json.dumps(case, ensure_ascii=False),
                judged_json=json.dumps(
                    {"prediction": prediction, "evidence_chain": result["evidence_chain"], "flags": result["flags"], "model": "not_called"},
                    ensure_ascii=False,
                ),
            )
        )
    _replace_invoices(db, claim, lines)
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=employee_id,
            action="submit",
            object_id=claim.id,
            before=before,
            after=claim.status,
            channel=channel,
        )
    )
    body = claim_body(claim)
    if idempotency_key and code_hash:
        db.add(
            Idempotency(
                id=str(uuid.uuid4()),
                code_hash=code_hash,
                key=idempotency_key,
                claim_id=claim.id,
                response_json=json.dumps(body, ensure_ascii=False),
            )
        )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ServiceError(409, "发票号码或单据号存在并发冲突，请重试") from exc
    if cache is not None:
        cache.delete_prefix("summary:")
    db.refresh(claim)
    return claim_body(claim), 201


def decide_claim(
    db: Session,
    company: dict,
    *,
    claim_id: str,
    actor: User,
    decision: str,
    reason: str,
    version: int,
    confirm: bool,
    cache: CacheClient | None = None,
) -> dict:
    if not confirm:
        raise ServiceError(400, "请确认这次审批")
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise ServiceError(404, "找不到报销单")
    if claim.version != version:
        raise ServiceError(409, "审批的不是当前版本")
    if not actor.employee_id:
        raise ServiceError(403, "这个账号不能审批")
    if actor.employee_id == claim.employee_id:
        raise ServiceError(403, "不能审批自己的报销单")
    resolved = resolve_approvers(claim.employee_id, company)
    if resolved["blocked"]:
        raise ServiceError(409, "审批人没有配置完整")
    before = claim.status
    if claim.status == "mgr_review":
        if actor.employee_id != resolved["level1"]:
            raise ServiceError(403, "当前不是你的审批环节")
        if decision == "approve":
            after_status = "fin_review"
            reject_reason_text = ""
        elif decision == "reject":
            if not reason.strip():
                raise ServiceError(400, "驳回需要填写原因")
            after_status = "rejected"
            reject_reason_text = reason.strip()
        else:
            raise ServiceError(400, "决定只能是通过或驳回")
    elif claim.status == "fin_review":
        if actor.employee_id != resolved["level2"] or actor.employee_id == resolved["level1"]:
            raise ServiceError(403, "当前不是你的审核环节")
        if decision == "approve":
            after_status = "approved"
            reject_reason_text = ""
        elif decision == "reject":
            if not reason.strip():
                raise ServiceError(400, "驳回需要填写原因")
            after_status = "rejected"
            reject_reason_text = reason.strip()
        else:
            raise ServiceError(400, "决定只能是通过或驳回")
    else:
        raise ServiceError(409, "这张单现在不能审批")

    res = db.execute(
        update(Claim)
        .where(
            Claim.id == claim_id,
            Claim.status == before,
            Claim.version == version,
        )
        .values(status=after_status, reject_reason=reject_reason_text)
    )
    if res.rowcount != 1:
        db.rollback()
        raise ServiceError(409, "单据状态已变更或存在并发审批冲突，请刷新后重试")
    claim.status = after_status
    claim.reject_reason = reject_reason_text
    if claim.status == "rejected":
        _replace_invoices(db, claim, [])
    else:
        for row in db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all():
            row.status = claim.status
    sync_claim_line_status(db, claim.id, claim.status)
    stage = "level1" if before == "mgr_review" else "level2"
    db.add(
        Approval(
            id=str(uuid.uuid4()),
            claim_id=claim.id,
            version=claim.version,
            stage=stage,
            actor_employee_id=actor.employee_id,
            decision=decision,
            reason=reason.strip() if decision == "reject" else "",
        )
    )
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=actor.employee_id,
            action=decision,
            object_id=claim.id,
            before=before,
            after=claim.status,
            channel=claim.channel,
        )
    )
    pred_for_mem = json.loads(claim.prediction_json or "{}")
    record_episodic_memory(
        db,
        claim,
        decision=decision,
        stage=stage,
        reason=reason,
        model_recommendation=str(pred_for_mem.get("recommendation") or ""),
        rule_flags=list(pred_for_mem.get("flags") or []),
    )
    db.commit()
    if cache is not None:
        cache.delete_prefix("summary:")
    db.refresh(claim)
    if claim.trace_id:
        publish_human_feedback(
            trace_id=claim.trace_id,
            claim_id=claim.id,
            decision=decision,
            stage=stage,
            actor=actor.employee_id,
            risk=claim.risk,
            model_recommendation=str(pred_for_mem.get("recommendation") or ""),
            reason=reason,
        )
    return claim_body(claim)


def claim_versions(db: Session, claim_id: str) -> list[dict]:
    versions = db.scalars(
        select(ClaimVersion).where(ClaimVersion.claim_id == claim_id).order_by(ClaimVersion.version.asc())
    ).all()
    approvals = db.scalars(
        select(Approval).where(Approval.claim_id == claim_id).order_by(Approval.created_at.asc())
    ).all()
    by_ver: dict[int, list[dict]] = {}
    for row in approvals:
        by_ver.setdefault(row.version, []).append(
            {
                "id": row.id,
                "stage": row.stage,
                "actor_employee_id": row.actor_employee_id,
                "decision": row.decision,
                "reason": redact_text(row.reason or ""),
                "created_at": row.created_at,
            }
        )
    out = []
    for ver in versions:
        snap = json.loads(ver.snapshot_json or "{}")
        out.append(
            {
                "version": ver.version,
                "reason": redact_text(ver.reason),
                "reason_tags": json.loads(ver.reason_tags_json or "[]"),
                "client_name": redact_text(ver.client_name or ""),
                "reason_note": redact_text(ver.reason_note or ""),
                "total": format_yuan(ver.total_fen),
                "risk": ver.risk,
                "fast_path": ver.fast_path,
                "no_invoice": ver.no_invoice,
                "status_at_submit": ver.status_at_submit,
                "lines": [_redact_line(line) for line in snap.get("lines", [])],
                "approver_snapshot": json.loads(ver.approver_snapshot_json or "{}"),
                "evidence_chain": [redact_text(item) for item in json.loads(ver.evidence_json or "[]")],
                "tool_trace": json.loads(ver.tool_trace_json or "[]"),
                "approvals": by_ver.get(ver.version, []),
                "created_at": ver.created_at,
            }
        )
    return out


_AUDIT_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$")


def list_audit_logs(
    db: Session,
    *,
    object_id: str = "",
    actor: str = "",
    since: str = "",
    until: str = "",
) -> list[dict]:
    lower = _audit_time(since, end=False)
    upper = _audit_time(until, end=True)
    query = select(AuditLog)
    if object_id.strip():
        query = query.where(AuditLog.object_id == object_id.strip())
    if actor.strip():
        query = query.where(AuditLog.actor == actor.strip())
    if lower:
        query = query.where(AuditLog.created_at >= lower)
    if upper:
        query = query.where(AuditLog.created_at <= upper)
    rows = db.scalars(query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())).all()
    return [
        {
            "id": row.id,
            "actor": row.actor,
            "action": row.action,
            "object_id": row.object_id,
            "before": row.before,
            "after": row.after,
            "channel": row.channel,
            "created_at": row.created_at,
        }
        for row in rows
    ]


def _audit_time(value: str, *, end: bool) -> str:
    text = value.strip()
    if not text:
        return ""
    if _AUDIT_TIME.fullmatch(text) is None:
        raise ServiceError(400, "时间请写成 2026-03-20 或 2026-03-20T00:00:00")
    if end and len(text) == 10:
        return text + "T23:59:59.999999"
    return text


def withdraw_claim(
    db: Session,
    claim_id: str,
    actor: User,
    confirm: bool,
    *,
    cache: CacheClient | None = None,
) -> dict:
    if not confirm:
        raise ServiceError(400, "请确认撤回")
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise ServiceError(404, "找不到报销单")
    if not actor.employee_id or actor.employee_id != claim.employee_id:
        raise ServiceError(403, "只有提交人可以撤回")
    if claim.status not in {"need_info", "mgr_review"}:
        raise ServiceError(409, "这张单现在不能撤回")
    before = claim.status
    claim.status = "draft"
    _replace_invoices(db, claim, [])
    sync_claim_line_status(db, claim.id, "draft")
    _audit(db, actor.employee_id, "withdraw", claim.id, before, claim.status, claim.channel)
    db.commit()
    if cache is not None:
        cache.delete_prefix("summary:")
    db.refresh(claim)
    return claim_body(claim)


def reply_claim(
    db: Session,
    claim_id: str,
    actor: User,
    text: str,
    confirm: bool,
    *,
    company: dict | None = None,
    cache: CacheClient | None = None,
) -> dict:
    if not confirm:
        raise ServiceError(400, "请确认这次回复")
    if not text.strip():
        raise ServiceError(400, "请填写补充说明")
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise ServiceError(404, "找不到报销单")
    if not actor.employee_id or actor.employee_id != claim.employee_id:
        raise ServiceError(403, "只有提交人可以回复")
    if claim.status != "need_info":
        raise ServiceError(409, "这张单现在不用补充")
    clean_reply = redact_text(text.strip())
    snapshot = json.loads(claim.snapshot_json or "{}")
    replies = list(snapshot.get("employee_replies") or [])
    replies.append(clean_reply)
    snapshot["employee_replies"] = replies
    claim.snapshot_json = json.dumps(snapshot, ensure_ascii=False)

    chain = json.loads(claim.evidence_json or "[]")
    prior_questions = [
        line.removeprefix("待员工补充：")
        for line in chain
        if isinstance(line, str) and line.startswith("待员工补充：")
    ]
    chain.append("员工补充：" + clean_reply)

    before = claim.status
    if claim.investigation_rounds < MAX_INVESTIGATION_ROUNDS:
        claim.investigation_rounds += 1
        claim.status = "checking"
        chain.append("已收到补充，正在进行第 " + str(claim.investigation_rounds) + " 轮调查。")
        lines = snapshot.get("lines") or []
        context, disabled = AdapterRegistry(MockEnterpriseSources(), adapter_flags(db)).build_context(
            claim.employee_id,
            _history(db, claim.employee_id, claim.id),
            _occupied(db, skip_claim_id=claim.id, lines=lines),
            lines,
            client_name=snapshot.get("client_name") or "",
        )
        case = {
            "employee_id": claim.employee_id,
            "claim_id": claim.id,
            "adapters_disabled": disabled,
            "claim": snapshot,
            "context": context,
            "investigation_round": claim.investigation_rounds,
            "prior_questions": prior_questions,
            "request_trace_id": get_trace_id(),
        }
        if company is not None:
            judged_result = judge(case, company)
            prediction = judged_result["prediction"]
            flags = judged_result["flags"]
            prediction["flags"] = list(flags)
        else:
            prediction = json.loads(claim.prediction_json or "{}")
            prediction["status"] = "mgr_review"
            prediction["fast_path"] = False
            flags = list(prediction.get("flags") or [])
        primary_cat = str((lines[0] if lines else {}).get("category") or "")
        q_text = " ".join(
            [
                claim.reason or "",
                clean_reply,
                " ".join(str(line.get("merchant") or "") for line in lines),
            ]
        )
        context["similar_cases"] = retrieve_similar_memories(
            db,
            query_text=q_text,
            department_id=claim.department_id or "",
            category=primary_cat,
            rule_flags=flags,
            top_k=5,
        )
        db.add(
            RiskJob(
                id=str(uuid.uuid4()),
                claim_id=claim.id,
                version=claim.version,
                status="pending",
                max_attempts=3,
                case_json=json.dumps(case, ensure_ascii=False),
                judged_json=json.dumps(
                    {
                        "prediction": prediction,
                        "evidence_chain": chain,
                        "flags": flags,
                        "model": "not_called",
                    },
                    ensure_ascii=False,
                ),
            )
        )
    else:
        claim.status = "mgr_review"
        chain.append("已达最大追问轮次，转经理人工复核。")

    claim.evidence_json = json.dumps(chain, ensure_ascii=False)
    for row in db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all():
        row.status = claim.status
    sync_claim_line_status(db, claim.id, claim.status)
    ver = db.scalars(
        select(ClaimVersion).where(
            ClaimVersion.claim_id == claim.id,
            ClaimVersion.version == claim.version,
        )
    ).first()
    if ver is not None:
        ver.evidence_json = claim.evidence_json
    _audit(db, actor.employee_id, "reply", claim.id, before, claim.status, claim.channel)
    db.commit()
    if cache is not None:
        cache.delete_prefix("summary:")
    db.refresh(claim)
    return claim_body(claim)


def preview_claim(
    db: Session,
    company: dict,
    *,
    employee_id: str,
    reason: str = "",
    raw_lines: list[LineInput],
    reason_tags: list[str] | None = None,
    client_name: str = "",
    reason_note: str = "",
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
) -> dict:
    composed_reason, clean_tags, clean_client, clean_note = _compose_reason(
        reason, reason_tags, client_name, reason_note
    )
    lines, _total = normalize_lines(raw_lines, db, employee_id, uploads_dir=uploads_dir, storage=storage)
    context, disabled = AdapterRegistry(MockEnterpriseSources(), adapter_flags(db)).build_context(
        employee_id,
        _history(db, employee_id, "preview"),
        _occupied(db, lines=lines),
        lines,
        client_name=clean_client,
    )
    result = judge(
        {
            "employee_id": employee_id,
            "claim_id": "preview",
            "adapters_disabled": disabled,
            "claim": {
                "reason": composed_reason,
                "reason_tags": clean_tags,
                "client_name": clean_client,
                "reason_note": clean_note,
                "lines": lines,
            },
            "context": context,
        },
        company,
    )
    prediction = result["prediction"]
    return {
        "status": prediction["status"],
        "risk": prediction["risk"],
        "fast_path": prediction["fast_path"],
        "evidence_chain": result["evidence_chain"],
        "saved": False,
    }


def export_approved(
    db: Session,
    actor: User,
    people: dict,
    confirm: bool,
    *,
    cache: CacheClient | None = None,
) -> dict:
    if not confirm:
        raise ServiceError(400, "请确认导出")
    roles = set(actor.roles.split(","))
    if "finance" not in roles or "admin" in roles:
        raise ServiceError(403, "只有财务可以导出付款清单")
    rows = db.scalars(select(Claim).where(Claim.status == "approved").order_by(Claim.created_at)).all()
    items = []
    for claim in rows:
        person = people.get(claim.employee_id) or {}
        approved_at = _approved_at(db, claim.id)
        items.append(
            {
                "id": claim.id,
                "version": claim.version,
                "employee_id": claim.employee_id,
                "department": person.get("department_name") or "",
                "amount": format_yuan(claim.total_fen),
                "currency": "CNY",
                "reason": redact_text(claim.reason)[:40],
                "approved_at": approved_at,
            }
        )
        before = claim.status
        claim.status = "archived"
        for invoice in db.scalars(select(InvoiceUse).where(InvoiceUse.claim_id == claim.id)).all():
            invoice.status = "archived"
        sync_claim_line_status(db, claim.id, "archived")
        _audit(db, actor.employee_id or actor.email, "archive", claim.id, before, claim.status, claim.channel)
    db.commit()
    if cache is not None:
        cache.delete_prefix("summary:")
    return {"count": len(items), "items": items}


def issue_binding(
    db: Session,
    company: dict,
    pepper: str,
    employee_id: str,
    confirm: bool,
    actor: str = "admin",
) -> dict:
    if not confirm:
        raise ServiceError(400, "请确认发放绑定码")
    if employee_id not in {person["id"] for person in company["employees"]}:
        raise ServiceError(404, "没有这个员工")
    import secrets

    from backend.enterprise.security import hash_binding

    code = "bind-" + secrets.token_hex(4)
    row = BindingCode(
        id=str(uuid.uuid4()),
        employee_id=employee_id,
        code_hash=hash_binding(code, pepper),
        revoked=False,
    )
    db.add(row)
    _audit(db, actor, "issue_binding", row.id, "", employee_id, "ADMIN")
    db.commit()
    return {"id": row.id, "employee_id": employee_id, "code": code}


def revoke_binding(db: Session, binding_id: str, confirm: bool, actor: str = "admin") -> dict:
    if not confirm:
        raise ServiceError(400, "请确认作废绑定码")
    row = db.get(BindingCode, binding_id)
    if row is None:
        raise ServiceError(404, "找不到绑定码")
    row.revoked = True
    _audit(db, actor, "revoke_binding", row.id, "active", "revoked", "ADMIN")
    db.commit()
    return {"id": row.id, "revoked": True}


def _approved_at(db: Session, claim_id: str) -> str:
    rows = db.scalars(select(AuditLog).where(AuditLog.object_id == claim_id, AuditLog.action == "approve")).all()
    times = [row.created_at for row in rows if row.after == "approved"]
    return times[-1] if times else ""


def _audit(db: Session, actor: str, action: str, object_id: str, before: str, after: str, channel: str) -> None:
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=actor,
            action=action,
            object_id=object_id,
            before=before,
            after=after,
            channel=channel,
        )
    )


def save_draft(
    db: Session,
    *,
    employee_id: str,
    reason: str = "",
    raw_lines: list[LineInput],
    claim_id: str | None = None,
    reason_tags: list[str] | None = None,
    client_name: str = "",
    reason_note: str = "",
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
    cache: CacheClient | None = None,
) -> dict:
    composed_reason, clean_tags, clean_client, clean_note = _compose_reason(
        reason, reason_tags, client_name, reason_note
    )
    lines, total = normalize_lines(raw_lines, db, employee_id, uploads_dir=uploads_dir, storage=storage)
    claim = db.get(Claim, claim_id) if claim_id else None
    if claim_id and (claim is None or claim.employee_id != employee_id):
        raise ServiceError(404, "找不到这张报销单")
    if claim is not None and claim.status not in {"draft", "rejected"}:
        raise ServiceError(409, "这张报销单正在处理或已经通过，不能再改")
    if claim is None:
        claim = Claim(
            id=str(uuid.uuid4()),
            employee_id=employee_id,
            channel="FORM",
            status="draft",
            version=1,
            investigation_rounds=0,
            reason=composed_reason,
            total_fen=total,
            external_ref=None,
            snapshot_json="{}",
            prediction_json="{}",
            evidence_json="[]",
            reject_reason="",
            created_at=utcnow().isoformat(),
        )
        db.add(claim)
    claim.reason = composed_reason
    claim.total_fen = total
    claim.status = "draft"
    claim.reject_reason = ""
    snapshot_obj = {
        "reason": claim.reason,
        "reason_tags": clean_tags,
        "client_name": clean_client,
        "reason_note": clean_note,
        "lines": lines,
    }
    claim.snapshot_json = json.dumps(snapshot_obj, ensure_ascii=False)
    claim.no_invoice = any(line["no_invoice"] for line in lines)
    dept_id = _resolve_department_id(employee_id, db=db)
    _sync_claim_index_columns(claim, snapshot_obj, department_id=dept_id)
    _replace_claim_lines(db, claim, lines)
    _replace_invoices(db, claim, [])
    _audit(db, employee_id, "draft", claim.id, "draft", "draft", "FORM")
    db.commit()
    if cache is not None:
        cache.delete_prefix("summary:")
    db.refresh(claim)
    return claim_body(claim)


def no_invoice_quota(db: Session, company: dict, employee_id: str, year: str | None = None) -> dict:
    person = next(item for item in company["employees"] if item["id"] == employee_id)
    limits = company["no_invoice"][person["rank"]]
    target_year = (year or "").strip() or str(date.today().year)
    used_fen = db.scalar(
        select(func.coalesce(func.sum(ClaimLine.amount_fen), 0)).where(
            ClaimLine.employee_id == employee_id,
            ClaimLine.no_invoice.is_(True),
            ClaimLine.claim_status.in_(OCCUPYING),
            ClaimLine.spent_date.like(f"{target_year}%"),
        )
    )
    used = int(used_fen or 0)
    annual = parse_yuan(limits["annual"])
    return {
        "rank": person["rank"],
        "year": target_year,
        "single": limits["single"],
        "annual": limits["annual"],
        "used": format_yuan(used),
        "remaining": format_yuan(max(annual - used, 0)),
    }


def finance_queue(db: Session, actor: User, company: dict) -> list[dict]:
    """仅返回分配给当前财务审核人且非本人提交的待终审单据（SoD 隔离）。"""
    rows = db.scalars(select(Claim).where(Claim.status == "fin_review")).all()
    risk_order = {"high": 0, "medium": 1, "low": 2}
    trust_order = {"L3": 0, "L2": 1, "L1": 2}

    visible: list[Claim] = []
    for claim in rows:
        if actor.employee_id and claim.employee_id == actor.employee_id:
            continue
        resolved = resolve_approvers(claim.employee_id, company)
        if resolved.get("blocked") or resolved.get("level2") != actor.employee_id:
            continue
        visible.append(claim)

    def sort_key(claim: Claim) -> tuple:
        return (
            0 if claim.no_invoice else 1,
            risk_order.get(claim.risk or "", 3),
            trust_order.get(_claim_trust(claim), 3),
            claim.created_at,
        )

    return [claim_body(claim) for claim in sorted(visible, key=sort_key)]


_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _validate_month(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if _MONTH_RE.fullmatch(text) is None:
        raise ServiceError(400, "月份格式应为 YYYY-MM")
    return text


def _validate_iso_day(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) != 10:
        raise ServiceError(400, "日期格式应为 YYYY-MM-DD")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ServiceError(400, "日期格式应为 YYYY-MM-DD") from exc
    return text


def _claim_spend_dates(claim: Claim, snapshot: dict) -> list[str]:
    dates = [
        str(line.get("spent_date") or "")[:10]
        for line in (snapshot.get("lines") or [])
        if len(str(line.get("spent_date") or "")) >= 10
    ]
    if dates:
        return dates
    created = str(claim.created_at or "")[:10]
    return [created] if len(created) == 10 else []


def _build_search_conditions(
    actor: User,
    people: dict,
    *,
    department_id: str = "",
    employee: str = "",
    status: str = "",
    risk: str = "",
    channel: str = "",
    month: str = "",
    since: str = "",
    until: str = "",
    q: str = "",
    min_amount: str = "",
    max_amount: str = "",
) -> list | None:
    roles = set(actor.roles.split(","))
    if "admin" in roles:
        raise ServiceError(403, "管理员不能查看业务报销单")

    clean_month = _validate_month(month)
    clean_since = _validate_iso_day(since)
    clean_until = _validate_iso_day(until)
    clean_dept = (department_id or "").strip()
    clean_emp = (employee or "").strip().lower()
    clean_status = (status or "").strip()
    clean_risk = (risk or "").strip()
    clean_channel = (channel or "").strip().upper()
    clean_q = (q or "").strip().lower()

    min_fen: int | None = None
    max_fen: int | None = None
    if (min_amount or "").strip():
        try:
            min_fen = parse_yuan(min_amount.strip())
        except ValueError as exc:
            raise ServiceError(400, str(exc)) from exc
    if (max_amount or "").strip():
        try:
            max_fen = parse_yuan(max_amount.strip())
        except ValueError as exc:
            raise ServiceError(400, str(exc)) from exc

    conditions: list = []
    if "audit" not in roles:
        rbac_clauses: list = []
        if actor.employee_id:
            rbac_clauses.append(Claim.employee_id == actor.employee_id)
        actor_person = people.get(actor.employee_id or "")
        if "manager" in roles and actor_person and actor_person.get("department_id"):
            rbac_clauses.append(
                and_(
                    Claim.department_id == str(actor_person["department_id"]),
                    Claim.status != "draft",
                )
            )
        if "finance" in roles:
            rbac_clauses.append(Claim.status.in_(("fin_review", "approved", "archived")))
        if not rbac_clauses:
            return None
        conditions.append(rbac_clauses[0] if len(rbac_clauses) == 1 else or_(*rbac_clauses))

    if clean_dept:
        matched_depts = {
            str(p.get("department_id") or "")
            for p in people.values()
            if clean_dept in {str(p.get("department_id") or ""), str(p.get("department_name") or "未分配")}
            and str(p.get("department_id") or "")
        }
        if clean_dept in {"UNASSIGNED", "未分配"}:
            matched_depts.add("UNASSIGNED")
        target_depts = matched_depts or {clean_dept}
        conditions.append(Claim.department_id.in_(target_depts))

    if clean_emp:
        matched_emps = [
            eid
            for eid, person in people.items()
            if clean_emp
            in " ".join(
                [
                    eid.lower(),
                    str((person or {}).get("name") or "").lower(),
                    str((person or {}).get("email") or "").lower(),
                ]
            )
        ]
        if matched_emps:
            conditions.append(Claim.employee_id.in_(matched_emps))
        else:
            conditions.append(func.lower(Claim.employee_id).contains(clean_emp))

    if clean_status:
        conditions.append(Claim.status == clean_status)
    if clean_risk:
        conditions.append(Claim.risk == clean_risk)
    if clean_channel:
        conditions.append(Claim.channel == clean_channel)
    if min_fen is not None:
        conditions.append(Claim.total_fen >= min_fen)
    if max_fen is not None:
        conditions.append(Claim.total_fen <= max_fen)
    if clean_month:
        conditions.append(
            or_(
                Claim.spend_month == clean_month,
                exists(
                    select(1).where(
                        ClaimLine.claim_id == Claim.id,
                        ClaimLine.spend_month == clean_month,
                    )
                ),
            )
        )
    if clean_since:
        conditions.append(Claim.max_spent_date >= clean_since)
    if clean_until:
        conditions.append(and_(Claim.min_spent_date != "", Claim.min_spent_date <= clean_until))
    if clean_q:
        conditions.append(Claim.search_text.contains(clean_q, autoescape=True))
    return conditions


def _format_search_rows(rows: list[Claim], people: dict) -> list[dict]:
    out: list[dict] = []
    for claim in rows:
        person = people.get(claim.employee_id) or {}
        dept_id = str(person.get("department_id") or "")
        dept_name = str(person.get("department_name") or "未分配")
        body = claim_body(claim)
        body["employee_name"] = str(person.get("name") or "")
        body["department_id"] = dept_id
        body["department_name"] = dept_name
        out.append(body)
    return out


def search_claims_page(
    db: Session,
    actor: User,
    people: dict,
    *,
    department_id: str = "",
    employee: str = "",
    status: str = "",
    risk: str = "",
    channel: str = "",
    month: str = "",
    since: str = "",
    until: str = "",
    q: str = "",
    min_amount: str = "",
    max_amount: str = "",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """SQL 下推检索与分页，避免全表扫描与 Python 内存过滤。"""
    conditions = _build_search_conditions(
        actor,
        people,
        department_id=department_id,
        employee=employee,
        status=status,
        risk=risk,
        channel=channel,
        month=month,
        since=since,
        until=until,
        q=q,
        min_amount=min_amount,
        max_amount=max_amount,
    )
    if conditions is None:
        return [], 0
    clamped_limit = max(1, min(int(limit), 500))
    clamped_offset = max(0, int(offset))
    total = int(db.scalar(select(func.count()).select_from(Claim).where(*conditions)) or 0)
    if total == 0 or clamped_offset >= total:
        return [], total
    rows = db.scalars(
        select(Claim)
        .where(*conditions)
        .order_by(Claim.created_at.desc(), Claim.id.desc())
        .offset(clamped_offset)
        .limit(clamped_limit)
    ).all()
    return _format_search_rows(list(rows), people), total


def search_claims(
    db: Session,
    actor: User,
    people: dict,
    *,
    department_id: str = "",
    employee: str = "",
    status: str = "",
    risk: str = "",
    channel: str = "",
    month: str = "",
    since: str = "",
    until: str = "",
    q: str = "",
    min_amount: str = "",
    max_amount: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> list[dict]:
    conditions = _build_search_conditions(
        actor,
        people,
        department_id=department_id,
        employee=employee,
        status=status,
        risk=risk,
        channel=channel,
        month=month,
        since=since,
        until=until,
        q=q,
        min_amount=min_amount,
        max_amount=max_amount,
    )
    if conditions is None:
        return []
    stmt = select(Claim).where(*conditions).order_by(Claim.created_at.desc(), Claim.id.desc())
    if limit is not None:
        stmt = stmt.offset(max(0, int(offset))).limit(max(1, min(int(limit), 500)))
    rows = db.scalars(stmt).all()
    return _format_search_rows(list(rows), people)


def spend_summary(
    db: Session,
    people: dict,
    *,
    department_id: str = "",
    month: str = "",
    cache: CacheClient | None = None,
) -> dict:
    clean_dept = (department_id or "").strip()
    clean_month = _validate_month(month)

    def _compute() -> dict:
        dept_options_map: dict[str, str] = {}
        dept_name_map: dict[str, str] = {"UNASSIGNED": "未分配", "": "未分配"}
        for person in people.values():
            did = str(person.get("department_id") or "")
            dname = str(person.get("department_name") or "未分配")
            if did:
                dept_name_map[did] = dname
                if did not in dept_options_map:
                    dept_options_map[did] = dname
        departments = [{"id": did, "name": dname} for did, dname in sorted(dept_options_map.items())]

        target_dept_ids: set[str] | None = None
        if clean_dept:
            matched_ids = {
                str(p.get("department_id") or "UNASSIGNED")
                for p in people.values()
                if clean_dept in {str(p.get("department_id") or ""), str(p.get("department_name") or "未分配")}
            }
            if clean_dept in {"UNASSIGNED", "未分配"}:
                matched_ids.add("UNASSIGNED")
            target_dept_ids = matched_ids or {clean_dept}

        base_conds: list = [Claim.status.notin_(("draft", "rejected"))]
        if target_dept_ids is not None:
            base_conds.append(Claim.department_id.in_(target_dept_ids))

        monthly_rows = db.execute(
            select(
                Claim.spend_month,
                func.coalesce(func.sum(Claim.total_fen), 0),
                func.count(Claim.id),
                func.coalesce(func.sum(case((Claim.risk == "high", Claim.total_fen), else_=0)), 0),
            )
            .where(*base_conds, func.length(Claim.spend_month) == 7)
            .group_by(Claim.spend_month)
            .order_by(Claim.spend_month.asc())
        ).all()

        available_months = [str(m) for m, _amt, _cnt, _hr in monthly_rows]
        monthly = [
            {
                "month": str(m),
                "amount": format_yuan(int(amt or 0)),
                "count": int(cnt or 0),
                "high_risk_amount": format_yuan(int(hr or 0)),
            }
            for m, amt, cnt, hr in monthly_rows
        ]

        filtered_conds = list(base_conds)
        if clean_month:
            filtered_conds.append(Claim.spend_month == clean_month)

        dept_risk_rows = db.execute(
            select(
                Claim.department_id,
                Claim.risk,
                func.coalesce(func.sum(Claim.total_fen), 0),
            )
            .where(*filtered_conds)
            .group_by(Claim.department_id, Claim.risk)
        ).all()

        department: dict[str, int] = {}
        risk: dict[str, int] = {}
        for did_raw, risk_val, amt in dept_risk_rows:
            amt_fen = int(amt or 0)
            dept_name = dept_name_map.get(str(did_raw or "UNASSIGNED"), "未分配")
            department[dept_name] = department.get(dept_name, 0) + amt_fen
            label = {"low": "低", "medium": "中", "high": "高"}.get(risk_val or "", "未分级")
            risk[label] = risk.get(label, 0) + amt_fen

        line_conds: list = [ClaimLine.claim_status.notin_(("draft", "rejected"))]
        if target_dept_ids is not None:
            line_conds.append(ClaimLine.department_id.in_(target_dept_ids))
        if clean_month:
            line_conds.append(ClaimLine.claim_month == clean_month)
        cat_rows = db.execute(
            select(ClaimLine.category, func.coalesce(func.sum(ClaimLine.amount_fen), 0))
            .where(*line_conds)
            .group_by(ClaimLine.category)
        ).all()
        category: dict[str, int] = {}
        for cat_name, amt in cat_rows:
            key_name = str(cat_name or "其他")
            category[key_name] = category.get(key_name, 0) + int(amt or 0)

        member_rows = db.execute(
            select(
                Claim.department_id,
                Claim.employee_id,
                func.coalesce(func.sum(Claim.total_fen), 0),
                func.count(Claim.id),
                func.coalesce(
                    func.sum(
                        case((Claim.status.in_(("checking", "need_info", "mgr_review", "fin_review")), 1), else_=0)
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(case((Claim.status.in_(("approved", "archived")), 1), else_=0)),
                    0,
                ),
                func.coalesce(func.sum(case((Claim.risk == "high", 1), else_=0)), 0),
                func.coalesce(func.sum(case((Claim.no_invoice.is_(True), 1), else_=0)), 0),
            )
            .where(*filtered_conds)
            .group_by(Claim.department_id, Claim.employee_id)
        ).all()

        teams_map: dict[str, dict] = {}
        for did_raw, emp_id, amt, cnt, pending_cnt, approved_cnt, hr_cnt, ni_cnt in member_rows:
            person = people.get(emp_id) or {}
            dept_id = str(did_raw or person.get("department_id") or "UNASSIGNED")
            dept_name = dept_name_map.get(dept_id, str(person.get("department_name") or "未分配"))
            team = teams_map.setdefault(
                dept_id,
                {
                    "department_id": dept_id,
                    "department_name": dept_name,
                    "total_fen": 0,
                    "claim_count": 0,
                    "high_risk_count": 0,
                    "no_invoice_count": 0,
                    "members": {},
                },
            )
            amt_fen = int(amt or 0)
            c_cnt = int(cnt or 0)
            p_cnt = int(pending_cnt or 0)
            a_cnt = int(approved_cnt or 0)
            h_cnt = int(hr_cnt or 0)
            n_cnt = int(ni_cnt or 0)
            team["total_fen"] += amt_fen
            team["claim_count"] += c_cnt
            team["high_risk_count"] += h_cnt
            team["no_invoice_count"] += n_cnt
            member = team["members"].setdefault(
                emp_id,
                {
                    "employee_id": emp_id,
                    "employee_name": str(person.get("name") or emp_id),
                    "rank": str(person.get("rank") or ""),
                    "total_fen": 0,
                    "claim_count": 0,
                    "pending_count": 0,
                    "approved_count": 0,
                    "high_risk_count": 0,
                    "no_invoice_count": 0,
                },
            )
            member["total_fen"] += amt_fen
            member["claim_count"] += c_cnt
            member["pending_count"] += p_cnt
            member["approved_count"] += a_cnt
            member["high_risk_count"] += h_cnt
            member["no_invoice_count"] += n_cnt

        teams: list[dict] = []
        for team in sorted(teams_map.values(), key=lambda t: t["total_fen"], reverse=True):
            members_list = [
                {
                    "employee_id": m["employee_id"],
                    "employee_name": m["employee_name"],
                    "rank": m["rank"],
                    "total": format_yuan(m["total_fen"]),
                    "claim_count": m["claim_count"],
                    "pending_count": m["pending_count"],
                    "approved_count": m["approved_count"],
                    "high_risk_count": m["high_risk_count"],
                    "no_invoice_count": m["no_invoice_count"],
                }
                for m in sorted(team["members"].values(), key=lambda m: m["total_fen"], reverse=True)
            ]
            teams.append(
                {
                    "department_id": team["department_id"],
                    "department_name": team["department_name"],
                    "total": format_yuan(team["total_fen"]),
                    "claim_count": team["claim_count"],
                    "high_risk_count": team["high_risk_count"],
                    "no_invoice_count": team["no_invoice_count"],
                    "members": members_list,
                }
            )

        return {
            "department": _money_map(department),
            "category": _money_map(category),
            "risk": _money_map(risk),
            "monthly": monthly,
            "teams": teams,
            "available_months": available_months,
            "departments": departments,
        }

    if cache is not None:
        cache_key = f"summary:{clean_dept or '*'}:{clean_month or '*'}"
        return cache.get_or_load(cache_key, 60, _compute, clone=True)
    return _compute()


UPLOADS = Path(__file__).resolve().parents[2] / "data" / "uploads"


def save_upload(
    db: Session,
    employee_id: str,
    filename: str,
    content_base64: str,
    *,
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
) -> dict:
    try:
        raw = base64.b64decode(content_base64, validate=True)
    except Exception as exc:
        raise ServiceError(400, "文件内容无法读取") from exc
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise ServiceError(400, "文件不能为空，且不超过 10MB")
    try:
        media = detect_media_type(filename, raw)
    except VoucherError as exc:
        raise ServiceError(400, str(exc)) from exc
    if media is None:
        raise ServiceError(400, "只接受文本、图片、PDF、OFD 或 XML")
    try:
        extracted = extract_voucher(raw, media_type=media, filename=filename)
    except VoucherError as exc:
        raise ServiceError(400, str(exc)) from exc
    file_id = str(uuid.uuid4())
    if storage is not None:
        storage.put_bytes(file_id, raw)
    else:
        folder = uploads_dir or UPLOADS
        folder.mkdir(parents=True, exist_ok=True)
        (folder / file_id).write_bytes(raw)
    row = StoredFile(
        id=file_id,
        employee_id=employee_id,
        filename=Path(filename).name[:180] or "附件",
        media_type=media,
        sha256=hashlib.sha256(raw).hexdigest(),
        size=len(raw),
        created_at=utcnow().isoformat(),
    )
    db.add(row)
    db.commit()
    return {
        "id": row.id,
        "filename": row.filename,
        "sha256": row.sha256,
        "media_type": row.media_type,
        "size": row.size,
        "recognized": extracted.to_recognize_fields() if extracted is not None else {},
    }


def read_upload_bytes(
    db: Session,
    file_id: str,
    actor: User,
    people: dict,
    *,
    uploads_dir: Path | None = None,
    storage: StorageBackend | None = None,
) -> tuple[StoredFile, bytes]:
    roles = set(actor.roles.split(","))
    if "admin" in roles:
        raise ServiceError(403, "管理员不能查看附件")
    stored = db.get(StoredFile, file_id)
    if stored is None:
        raise ServiceError(404, "找不到附件")
    if stored.claim_id:
        claim = db.get(Claim, stored.claim_id)
        if claim is None or not can_read_claim(actor, claim, people):
            raise ServiceError(403, "不能查看这个附件")
    else:
        if actor.employee_id != stored.employee_id and "audit" not in roles:
            raise ServiceError(403, "不能查看这个附件")
    raw: bytes
    if storage is not None:
        loaded = storage.get_bytes(stored.id)
        if loaded is None:
            raise ServiceError(404, "附件文件不存在")
        raw = loaded
    else:
        folder = uploads_dir or UPLOADS
        path = folder / stored.id
        if not path.is_file():
            raise ServiceError(404, "附件文件不存在")
        raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != stored.sha256:
        raise ServiceError(409, "附件哈希校验失败，文件可能已被篡改")
    return stored, raw


def list_users(db: Session) -> list[dict]:
    rows = db.scalars(select(User).order_by(User.email)).all()
    return [_public_user(row) for row in rows]


def create_user(
    db: Session,
    company: dict,
    *,
    email: str,
    name: str,
    password: str,
    employee_id: str,
    roles: list[str],
    actor: str = "admin",
) -> dict:
    from backend.enterprise.security import hash_password

    address = email.strip().lower()
    if "@" not in address:
        raise ServiceError(400, "请填写邮箱")
    if len(password) < 8:
        raise ServiceError(400, "密码至少 8 位")
    if db.scalars(select(User).where(User.email == address)).first():
        raise ServiceError(409, "这个邮箱已经有账号")
    allowed = {"employee", "manager", "finance", "audit", "admin"}
    chosen = {role for role in roles if role in allowed}
    if not chosen:
        raise ServiceError(400, "请至少选择一个角色")
    known = {person["id"] for person in company["employees"]}
    linked = employee_id.strip()
    if "admin" in chosen:
        linked = ""
    elif linked and linked not in known:
        raise ServiceError(404, "没有这个员工")
    person = next((item for item in company["employees"] if item["id"] == linked), None)
    user = User(
        id=str(uuid.uuid4()),
        email=address,
        password_hash=hash_password(password),
        employee_id=linked or None,
        roles=",".join(sorted(chosen)),
        name=name.strip() or (person["name"] if person else address),
    )
    db.add(user)
    _audit(db, actor, "create_user", user.id, "", user.roles, "ADMIN")
    db.commit()
    return _public_user(user)


def clear_lockout(db: Session, email: str, actor: str = "admin") -> dict:
    address = email.strip().lower()
    guard = db.get(LoginGuard, address)
    if guard is not None:
        guard.failed_count = 0
        guard.locked_until = None
        _audit(db, actor, "unlock_user", address, "locked", "unlocked", "ADMIN")
        db.commit()
    return {"email": address, "locked": False}


def _public_user(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "employee_id": user.employee_id,
        "roles": [role for role in user.roles.split(",") if role],
    }


def list_binding_codes(db: Session) -> list[dict]:
    rows = db.scalars(select(BindingCode).order_by(BindingCode.employee_id)).all()
    return [{"id": row.id, "employee_id": row.employee_id, "revoked": row.revoked} for row in rows]


def _claim_trust(claim: Claim) -> str:
    order = {"L3": 0, "L2": 1, "L1": 2}
    levels = []
    for line in json.loads(claim.snapshot_json or "{}").get("lines", []):
        if line.get("no_invoice"):
            levels.append("L3")
        else:
            levels.append((line.get("primary_voucher") or {}).get("trust") or "L3")
    if not levels:
        return "L3"
    return min(levels, key=lambda item: order.get(item, 9))


def _money_map(values: dict[str, int]) -> list[dict]:
    return [
        {"name": name, "amount": format_yuan(amount)}
        for name, amount in sorted(values.items(), key=lambda item: item[1], reverse=True)
    ]


def find_binding(db: Session, code: str, pepper: str) -> BindingCode | None:
    row = db.scalars(select(BindingCode).where(BindingCode.code_hash == hash_binding(code, pepper))).first()
    if row is None or row.revoked:
        return None
    return row
