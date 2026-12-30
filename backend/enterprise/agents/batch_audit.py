"""T+1 离线批量审计 Multi-Agent（确定性预聚合 + 并行切片子 Agent + 汇总校验护栏）。"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
import uuid
from typing import Callable, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.enterprise.agents.model import build_chat_model, model_api_key, model_name
from backend.enterprise.models import AuditLog, AuditReport, Claim, utcnow
from backend.enterprise.policy import public_policy
from backend.enterprise.service import ServiceError, _claim_spend_dates, _claim_trust, _validate_month
from backend.shared.circuit_breaker import CircuitBreaker, CircuitOpenError, llm_circuit_breaker
from backend.shared.metrics import METRICS
from backend.shared.money import format_yuan
from backend.shared.redact import redact_text

_SEVERITY_ORDER = {"high": 2, "medium": 1, "low": 0}
_STATUS_ZH: dict[str, str] = {
    "draft": "草稿",
    "checking": "风控检查中",
    "need_info": "待补充",
    "mgr_review": "待经理审批",
    "fin_review": "待财务审核",
    "approved": "已通过",
    "rejected": "已驳回",
    "archived": "已归档",
}
_RISK_ZH: dict[str, str] = {
    "low": "低风险",
    "medium": "中风险",
    "high": "高风险",
}


class AuditFindingItem(BaseModel):
    title: str
    severity: Literal["high", "medium", "low"] = "medium"
    category: str = "异常线索"
    department: str = ""
    description: str
    claim_ids: list[str] = Field(default_factory=list)


class SliceFindingsOutput(BaseModel):
    findings: list[AuditFindingItem] = Field(default_factory=list)


class SynthesisOutput(BaseModel):
    summary: str
    findings: list[AuditFindingItem] = Field(default_factory=list)


def _compact_claim_record(claim: Claim, people: dict, spend_dates: list[str]) -> dict:
    person = people.get(claim.employee_id) or {}
    snap = json.loads(claim.snapshot_json or "{}")
    merchants = sorted(
        {
            str(line.get("merchant") or "").strip()
            for line in (snap.get("lines") or [])
            if str(line.get("merchant") or "").strip()
        }
    )
    categories = sorted(
        {
            str(line.get("category") or "").strip()
            for line in (snap.get("lines") or [])
            if str(line.get("category") or "").strip()
        }
    )
    return {
        "id": claim.id,
        "employee_id": claim.employee_id,
        "employee_name": str(person.get("name") or claim.employee_id),
        "department_id": str(person.get("department_id") or "UNASSIGNED"),
        "department_name": str(person.get("department_name") or "未分配"),
        "status": claim.status,
        "status_label": _STATUS_ZH.get(str(claim.status), str(claim.status)),
        "risk": claim.risk or "low",
        "risk_label": _RISK_ZH.get(str(claim.risk or "low"), "未分级"),
        "trust": _claim_trust(claim),
        "no_invoice": bool(claim.no_invoice),
        "total_fen": int(claim.total_fen or 0),
        "total": format_yuan(int(claim.total_fen or 0)),
        "reason": redact_text(claim.reason or ""),
        "merchants": merchants,
        "categories": categories,
        "spent_dates": spend_dates,
    }


def build_audit_slices(db: Session, people: dict, company: dict, *, month: str = "") -> dict:
    """用确定性聚合从全量历史单据抽取各部门异常候选集与跨人同商户簇。"""
    del company
    clean_month = _validate_month(month)
    rows = db.scalars(
        select(Claim)
        .where(Claim.status != "draft")
        .order_by(Claim.created_at.desc(), Claim.id.desc())
    ).all()

    claims_by_id: dict[str, dict] = {}
    dept_claims: dict[str, list[dict]] = {}
    merchant_clusters: dict[str, dict[str, object]] = {}

    for claim in rows:
        snap = json.loads(claim.snapshot_json or "{}")
        spend_dates = _claim_spend_dates(claim, snap)
        if clean_month and not any(d.startswith(clean_month) for d in spend_dates):
            continue
        rec = _compact_claim_record(claim, people, spend_dates)
        claims_by_id[claim.id] = rec
        dept_claims.setdefault(rec["department_id"], []).append(rec)

        for merchant in rec["merchants"]:
            bucket = merchant_clusters.setdefault(
                merchant,
                {"employees": set(), "claims": {}},
            )
            bucket["employees"].add(rec["employee_id"])  # type: ignore[attr-defined]
            bucket["claims"][claim.id] = rec  # type: ignore[index]

    slices: list[dict] = []
    for dept_id, records in sorted(dept_claims.items()):
        dept_name = str(records[0]["department_name"])
        total_fen = sum(int(r["total_fen"]) for r in records)
        high_risk = [r for r in records if r["risk"] == "high"]
        suspicious = [
            r
            for r in records
            if r["risk"] in {"high", "medium"}
            or r["no_invoice"]
            or r["trust"] == "L3"
            or r["status"] == "rejected"
            or int(r["total_fen"]) >= 50000
        ]
        selected = (suspicious or records)[:25]
        slices.append(
            {
                "slice_id": f"dept:{dept_id}",
                "slice_type": "department",
                "department_id": dept_id,
                "department_name": dept_name,
                "label": f"{dept_name} 部门专项审计",
                "claim_count": len(records),
                "total": format_yuan(total_fen),
                "high_risk_count": len(high_risk),
                "no_invoice_count": sum(1 for r in records if r["no_invoice"]),
                "claims": selected,
            }
        )

    cross_claims: dict[str, dict] = {}
    hot_merchants: list[dict] = []
    for merchant, info in sorted(merchant_clusters.items()):
        emps: set[str] = info["employees"]  # type: ignore[assignment]
        c_map: dict[str, dict] = info["claims"]  # type: ignore[assignment]
        if len(emps) >= 2 or len(c_map) >= 3:
            hot_merchants.append(
                {
                    "merchant": merchant,
                    "employee_count": len(emps),
                    "claim_count": len(c_map),
                    "total": format_yuan(sum(int(c["total_fen"]) for c in c_map.values())),
                    "claim_ids": list(c_map.keys())[:10],
                }
            )
            for cid, rec in c_map.items():
                cross_claims[cid] = rec
    if cross_claims:
        slices.append(
            {
                "slice_id": "cross:shared_merchants",
                "slice_type": "cross_merchant",
                "department_id": "CROSS",
                "department_name": "跨部门同商户聚类",
                "label": "跨员工/跨部门集中商户线索",
                "claim_count": len(cross_claims),
                "total": format_yuan(sum(int(c["total_fen"]) for c in cross_claims.values())),
                "high_risk_count": sum(1 for c in cross_claims.values() if c["risk"] == "high"),
                "no_invoice_count": sum(1 for c in cross_claims.values() if c["no_invoice"]),
                "hot_merchants": hot_merchants[:10],
                "claims": list(cross_claims.values())[:30],
            }
        )

    return {
        "month": clean_month,
        "claims_by_id": claims_by_id,
        "departments_scanned": len(dept_claims),
        "claims_scanned": len(claims_by_id),
        "slices": slices,
    }


def _heuristic_slice_findings(slice_obj: dict) -> list[dict]:
    findings: list[dict] = []
    claims: list[dict] = slice_obj.get("claims") or []
    dept_name = str(slice_obj.get("department_name") or "")

    if slice_obj.get("slice_type") == "cross_merchant":
        for cluster in slice_obj.get("hot_merchants") or []:
            cids = list(cluster.get("claim_ids") or [])
            if cids:
                findings.append(
                    {
                        "title": f"高频同商户跨人聚合：{cluster['merchant']}",
                        "severity": "high" if int(cluster.get("employee_count") or 0) >= 2 else "medium",
                        "category": "跨人集中商户",
                        "department": dept_name,
                        "description": (
                            f"商户「{cluster['merchant']}」关联 {cluster['employee_count']} 名员工、"
                            f"{cluster['claim_count']} 笔报销，建议抽查是否存在集中拆分或虚开发票。"
                        ),
                        "claim_ids": cids,
                    }
                )
        return findings

    high_claims = [c for c in claims if c["risk"] == "high"]
    if high_claims:
        findings.append(
            {
                "title": f"{dept_name} 高风险异常单据聚类",
                "severity": "high",
                "category": "部门高风险聚簇",
                "department": dept_name,
                "description": f"{dept_name}发现 {len(high_claims)} 笔高风险单据（含时空冲突或语义不符线索）。",
                "claim_ids": [str(c["id"]) for c in high_claims[:10]],
            }
        )

    no_inv_or_l3 = [c for c in claims if c["no_invoice"] or c["trust"] == "L3"]
    if len(no_inv_or_l3) >= 2:
        findings.append(
            {
                "title": f"{dept_name} 无票或低可信凭证集中",
                "severity": "medium",
                "category": "弱凭证集中",
                "department": dept_name,
                "description": f"检测到 {len(no_inv_or_l3)} 笔无票或 L3 人工手填凭证单据，建议补充电子原件核对。",
                "claim_ids": [str(c["id"]) for c in no_inv_or_l3[:10]],
            }
        )
    return findings


def verify_batch_findings(raw_findings: list[dict], claims_by_id: dict[str, dict]) -> list[dict]:
    """代码级防幻觉校验：丢弃不存在的单号并按库内真实 total_fen 重算涉案金额。"""
    verified: list[dict] = []
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()

    for item in raw_findings:
        valid_cids: list[str] = []
        for raw_cid in item.get("claim_ids") or []:
            cid = str(raw_cid).strip()
            if cid in claims_by_id and cid not in valid_cids:
                valid_cids.append(cid)
        if not valid_cids:
            continue

        title = redact_text(str(item.get("title") or "").strip())
        if not title:
            continue
        key = (title, tuple(sorted(valid_cids)))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        involved_fen = sum(int(claims_by_id[cid]["total_fen"]) for cid in valid_cids)
        sev = str(item.get("severity") or "medium").lower()
        if sev not in _SEVERITY_ORDER:
            sev = "medium"
        verified.append(
            {
                "title": title,
                "severity": sev,
                "category": redact_text(str(item.get("category") or "异常线索")),
                "department": redact_text(str(item.get("department") or "")),
                "description": redact_text(str(item.get("description") or "")),
                "claim_ids": valid_cids,
                "claim_count": len(valid_cids),
                "involved_fen": involved_fen,
                "involved_amount": format_yuan(involved_fen),
            }
        )

    verified.sort(key=lambda row: (_SEVERITY_ORDER.get(row["severity"], 0), row["involved_fen"]), reverse=True)
    for row in verified:
        row.pop("involved_fen", None)
    return verified


async def _run_slice_agent(slice_obj: dict, company: dict) -> SliceFindingsOutput:
    from agentscope.agent import Agent, ReActConfig
    from agentscope.message import UserMsg
    from agentscope.permission import PermissionBehavior, PermissionDecision
    from agentscope.tool import FunctionTool, Toolkit

    def inspect_slice_claims() -> str:
        """查看当前分配审计切片内的脱敏报销摘要与热点商户（只读）。"""
        payload = {
            "slice_id": slice_obj["slice_id"],
            "department_name": slice_obj["department_name"],
            "hot_merchants": slice_obj.get("hot_merchants") or [],
            "claims": slice_obj.get("claims") or [],
        }
        return redact_text(json.dumps(payload, ensure_ascii=False))

    def lookup_policy() -> str:
        """查看公司差旅、餐饮、无票限额制度标准（只读）。"""
        return json.dumps(public_policy(company), ensure_ascii=False)

    perm = PermissionDecision(behavior=PermissionBehavior.ALLOW, message="离线切片只读工具已允许")
    tools = [
        FunctionTool(inspect_slice_claims, is_read_only=True, permission=perm),
        FunctionTool(lookup_policy, is_read_only=True, permission=perm),
    ]
    model = build_chat_model()
    model.parameters.thinking_enable = False
    model.parameters.temperature = 0.1
    model.parameters.max_tokens = 1200
    agent = Agent(
        name=f"slice_{slice_obj['slice_id'].replace(':', '_')}",
        system_prompt=(
            "你是企业离线内审专项子 Agent。请先调用 inspect_slice_claims 分析你负责切片里的异常模式"
            "（同商户多人聚簇、高风险/无票集中、可疑大额或跨城矛盾），只输出有实证的线索；"
            "description 中必须使用自然中文状态与风险表述（优先使用 status_label / risk_label，"
            "严禁输出 need_info、mgr_review、fin_review、risk=low 等内部英文枚举），"
            "正文中不要堆砌 36 位完整 UUID（可用员工/金额/事由或 #前8位指代），"
            "claim_ids 字段必须严格填入返回切片中真实存在的完整 id。"
        ),
        model=model,
        toolkit=Toolkit(tools=tools),
        react_config=ReActConfig(max_iters=4),
    )
    reply = await agent.reply(
        UserMsg(name="audit_coordinator", content=f"请审计切片：{slice_obj['label']}"),
        structured_schema=SliceFindingsOutput,
    )
    if not reply.structured_output:
        raise RuntimeError("切片子 Agent 未返回结构化输出")
    return SliceFindingsOutput.model_validate(reply.structured_output)


async def _run_synthesis_agent(findings: list[dict], meta: dict) -> SynthesisOutput:
    from agentscope.agent import Agent, ReActConfig
    from agentscope.message import UserMsg

    model = build_chat_model()
    model.parameters.thinking_enable = False
    model.parameters.temperature = 0.1
    model.parameters.max_tokens = 1200
    agent = Agent(
        name="audit_synthesizer",
        system_prompt=(
            "你是月度内审汇总 Agent。请合并各分片子 Agent 上报的审计线索并去重，"
            "撰写一段简明扼要的《离线批量审计总览》summary；"
            "summary 和 description 中必须使用自然中文状态与风险表述，"
            "严禁输出 need_info、mgr_review、fin_review、risk=low 等内部英文枚举或 36 位完整 UUID，"
            "claim_ids 字段则必须保留完整真实单号且不得编造。"
        ),
        model=model,
        react_config=ReActConfig(max_iters=2),
    )
    payload = {"meta": meta, "candidate_findings": findings[:30]}
    reply = await agent.reply(
        UserMsg(name="audit_coordinator", content=redact_text(json.dumps(payload, ensure_ascii=False))),
        structured_schema=SynthesisOutput,
    )
    if not reply.structured_output:
        raise RuntimeError("汇总 Agent 未返回结构化输出")
    return SynthesisOutput.model_validate(reply.structured_output)


def _format_report_row(row: AuditReport) -> dict:
    return {
        "id": row.id,
        "triggered_by": row.triggered_by,
        "month": row.month,
        "status": row.status,
        "departments_scanned": row.departments_scanned,
        "claims_scanned": row.claims_scanned,
        "findings_count": row.findings_count,
        "summary": row.summary,
        "findings": json.loads(row.findings_json or "[]"),
        "slices": json.loads(row.slices_json or "[]"),
        "created_at": row.created_at,
    }


def run_batch_audit(
    db: Session,
    company: dict,
    people: dict,
    *,
    triggered_by: str,
    month: str = "",
    slice_runner: Callable[[dict], dict | list] | None = None,
    synthesis_runner: Callable[[list[dict], dict], dict] | None = None,
    breaker: CircuitBreaker | None = None,
) -> dict:
    """执行 T+1 并行多 Agent 离线批量审计，校验结果真实性后落库。"""
    built = build_audit_slices(db, people, company, month=month)
    slices: list[dict] = built["slices"]
    claims_by_id: dict[str, dict] = built["claims_by_id"]

    llm_enabled = os.environ.get("EXPENSE_MODEL_ENABLED", "1") != "0" and bool(model_api_key())
    active_breaker = breaker or llm_circuit_breaker()

    async def _map_reduce() -> tuple[list[dict], list[dict], str]:
        sem = asyncio.Semaphore(3)
        raw_findings: list[dict] = []
        slice_statuses: list[dict] = []

        async def _exec_slice(slice_obj: dict) -> tuple[dict, list[dict]]:
            t0 = time.monotonic()
            status = "completed"
            error_msg = ""
            out_findings: list[dict] = []

            async with sem:
                try:
                    if slice_runner is not None:
                        if inspect.iscoroutinefunction(slice_runner):
                            raw = await asyncio.wait_for(slice_runner(slice_obj), timeout=35)
                        else:
                            raw = await asyncio.wait_for(asyncio.to_thread(slice_runner, slice_obj), timeout=35)
                        parsed = (
                            SliceFindingsOutput.model_validate({"findings": raw})
                            if isinstance(raw, list)
                            else SliceFindingsOutput.model_validate(raw)
                        )
                        out_findings = [item.model_dump() for item in parsed.findings]
                    elif llm_enabled:
                        try:
                            active_breaker.allow_request()
                        except CircuitOpenError:
                            status = "circuit_open"
                            error_msg = "熔断保护生效，已切换规则聚合兜底"
                            out_findings = _heuristic_slice_findings(slice_obj)
                            METRICS.inc_counter(
                                "agent_calls_total",
                                labels={"agent": "batch_slice", "outcome": "circuit_open"},
                                help_text="Total agent executions by agent and outcome",
                            )
                        else:
                            try:
                                parsed = await asyncio.wait_for(_run_slice_agent(slice_obj, company), timeout=35)
                                active_breaker.record_success()
                                out_findings = [item.model_dump() for item in parsed.findings]
                                METRICS.inc_counter(
                                    "agent_calls_total",
                                    labels={"agent": "batch_slice", "outcome": "ok"},
                                    help_text="Total agent executions by agent and outcome",
                                )
                            except Exception as exc:
                                active_breaker.record_failure()
                                status = "degraded"
                                error_msg = f"{type(exc).__name__}: {exc}"[:200]
                                out_findings = _heuristic_slice_findings(slice_obj)
                                METRICS.inc_counter(
                                    "agent_calls_total",
                                    labels={"agent": "batch_slice", "outcome": "failed"},
                                    help_text="Total agent executions by agent and outcome",
                                )
                    else:
                        out_findings = _heuristic_slice_findings(slice_obj)
                        status = "fallback"
                except Exception as exc:
                    status = "degraded"
                    error_msg = f"{type(exc).__name__}: {exc}"[:200]
                    out_findings = _heuristic_slice_findings(slice_obj)

            summary_meta = {
                "slice_id": slice_obj["slice_id"],
                "label": slice_obj["label"],
                "department_name": slice_obj["department_name"],
                "claim_count": slice_obj["claim_count"],
                "total": slice_obj["total"],
                "high_risk_count": slice_obj["high_risk_count"],
                "status": status,
                "findings_count": len(out_findings),
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": error_msg,
            }
            return summary_meta, out_findings

        results = await asyncio.gather(*(_exec_slice(s) for s in slices)) if slices else []
        for meta, items in results:
            slice_statuses.append(meta)
            raw_findings.extend(items)

        summary_text = ""
        merged_input = raw_findings
        meta_ctx = {
            "month": built["month"] or "全部月份",
            "departments_scanned": built["departments_scanned"],
            "claims_scanned": built["claims_scanned"],
            "slices_count": len(slice_statuses),
        }
        if raw_findings and synthesis_runner is not None:
            try:
                syn = SynthesisOutput.model_validate(synthesis_runner(raw_findings, meta_ctx))
                summary_text = syn.summary
                merged_input = [item.model_dump() for item in syn.findings]
            except Exception:
                summary_text = ""
        elif raw_findings and llm_enabled and slice_runner is None:
            try:
                active_breaker.allow_request()
                syn = await asyncio.wait_for(_run_synthesis_agent(raw_findings, meta_ctx), timeout=30)
                active_breaker.record_success()
                summary_text = syn.summary
                merged_input = [item.model_dump() for item in syn.findings]
            except CircuitOpenError:
                summary_text = ""
            except Exception:
                active_breaker.record_failure()
                summary_text = ""

        return slice_statuses, merged_input, summary_text

    slice_statuses, merged_candidates, synth_summary = asyncio.run(_map_reduce())
    verified_findings = verify_batch_findings(merged_candidates, claims_by_id)
    any_degraded = any(s["status"] in {"degraded", "circuit_open"} for s in slice_statuses)
    overall_status = "partial" if any_degraded else "completed"

    if not synth_summary:
        period_text = built["month"] or "全周期"
        mode_note = "（部分切片超时降级为规则兜底）" if any_degraded else ""
        if verified_findings:
            synth_summary = (
                f"已完成 {period_text} 离线多 Agent 并行审计{mode_note}：扫描 {built['departments_scanned']} 个部门 "
                f"{built['claims_scanned']} 笔单据，核实 {len(verified_findings)} 条重点审计线索。"
            )
        else:
            synth_summary = (
                f"已完成 {period_text} 离线多 Agent 并行审计{mode_note}：扫描 {built['departments_scanned']} 个部门 "
                f"{built['claims_scanned']} 笔单据，暂未发现高风险聚类线索。"
            )

    row = AuditReport(
        id=str(uuid.uuid4()),
        triggered_by=triggered_by,
        month=built["month"],
        status=overall_status,
        departments_scanned=built["departments_scanned"],
        claims_scanned=built["claims_scanned"],
        findings_count=len(verified_findings),
        summary=redact_text(synth_summary),
        findings_json=json.dumps(verified_findings, ensure_ascii=False),
        slices_json=json.dumps(slice_statuses, ensure_ascii=False),
        created_at=utcnow().isoformat(),
    )
    db.add(row)
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=triggered_by,
            action="batch_audit",
            object_id=row.id,
            before="",
            after=f"status={overall_status},findings={len(verified_findings)}",
            channel=f"BATCH:{model_name() if llm_enabled else 'fallback'}",
        )
    )
    db.commit()
    db.refresh(row)
    return _format_report_row(row)


def list_batch_audit_reports(db: Session, *, limit: int = 20) -> list[dict]:
    clamped = max(1, min(int(limit), 100))
    rows = db.scalars(
        select(AuditReport).order_by(AuditReport.created_at.desc(), AuditReport.id.desc()).limit(clamped)
    ).all()
    return [_format_report_row(row) for row in rows]


def get_batch_audit_report(db: Session, report_id: str) -> dict:
    row = db.get(AuditReport, report_id)
    if row is None:
        raise ServiceError(404, "找不到该次离线审计报告")
    return _format_report_row(row)
