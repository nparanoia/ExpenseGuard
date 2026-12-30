"""受控财务/团队经营分析单 Agent（仅挂载只读聚合与检索工具，禁止裸 SQL）。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Callable

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.enterprise.agents.model import build_chat_model, model_api_key, model_name
from backend.enterprise.observability import utcnow_iso
from backend.enterprise.policy import public_policy
from backend.enterprise.service import ServiceError, search_claims, spend_summary
from backend.enterprise.models import User
from backend.shared.cache import CacheClient
from backend.shared.circuit_breaker import CircuitBreaker, CircuitOpenError, llm_circuit_breaker
from backend.shared.metrics import METRICS
from backend.shared.redact import redact_obj, redact_text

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


class AnalyticsReport(BaseModel):
    answer: str = Field(description="基于工具返回数据的财务/团队分析结论，必须使用中文")
    highlights: list[str] = Field(default_factory=list, description="3条以内的关键指标或异常发现")
    cited_claim_ids: list[str] = Field(default_factory=list, description="必须来自工具返回中真实存在的单号 ID")


def _fallback_answer(summary: dict, claims: list[dict], *, question: str, month: str, dept: str) -> AnalyticsReport:
    scope = dept or "全公司"
    period = month or "全周期"
    dept_top = (summary.get("department") or [])[:3]
    cat_top = (summary.get("category") or [])[:3]
    risk_rows = summary.get("risk") or []
    high_risk = [c for c in claims if c.get("risk") == "high"]

    parts = [f"针对「{redact_text(question)}」（统计范围：{scope}，周期：{period}）："]
    if cat_top:
        cat_desc = "、".join(f"{r['name']} ¥{r['amount']}" for r in cat_top)
        parts.append(f"主要费用类别集中在 {cat_desc}。")
    else:
        parts.append("当前筛选范围内暂无有效支出记录。")
    if dept_top and not dept:
        dept_desc = "、".join(f"{r['name']} ¥{r['amount']}" for r in dept_top)
        parts.append(f"部门支出前三为：{dept_desc}。")
    if high_risk:
        parts.append(
            f"检索到 {len(high_risk)} 笔高风险单据需重点复核（如 #{str(high_risk[0]['id'])[:8]} · ¥{high_risk[0]['total']}）。"
        )

    highlights: list[str] = []
    if cat_top:
        highlights.append(f"最高开销类别：{cat_top[0]['name']}（¥{cat_top[0]['amount']}）")
    for item in risk_rows:
        if item.get("name") == "高" and float(item.get("amount") or 0) > 0:
            highlights.append(f"高风险累计金额：¥{item['amount']}")
    if claims:
        highlights.append(f"可钻取复核单据数：{len(claims)} 笔")

    return AnalyticsReport(
        answer=" ".join(parts),
        highlights=highlights[:3],
        cited_claim_ids=[str(c["id"]) for c in (high_risk or claims)[:5]],
    )


_YUAN_RE = re.compile(r"¥\s*\d+(?:\.\d{1,2})?")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_MONTH_TAG_RE = re.compile(r"\b20\d{2}-(?:0[1-9]|1[0-2])\b")


def estimate_tokens(text: str) -> int:
    """估算中英混排文本 Token 数：汉字/全角字符按 1 token，其余按 4 字符 1 token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return cjk + max(1 if other else 0, (other + 3) // 4)


def compact_conversation_history(
    history: list[dict] | None,
    *,
    keep_recent_messages: int = 6,
    max_tokens: int = 900,
) -> dict:
    """对多轮财务分析对话做有界上下文压缩，防止长会话撑爆模型上下文。"""
    cleaned: list[dict[str, str]] = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role not in {"user", "assistant"}:
            continue
        content = redact_text(str(item.get("content") or "").strip())
        if not content:
            continue
        cleaned.append({"role": role, "content": content})

    if not cleaned:
        return {
            "compacted": False,
            "summary": "",
            "recent": [],
            "estimated_tokens": 0,
            "dropped_messages": 0,
        }

    total_tokens = sum(estimate_tokens(m["content"]) + 8 for m in cleaned)
    if len(cleaned) <= keep_recent_messages and total_tokens <= max_tokens:
        return {
            "compacted": False,
            "summary": "",
            "recent": cleaned,
            "estimated_tokens": total_tokens,
            "dropped_messages": 0,
        }

    keep_n = max(2, int(keep_recent_messages))
    if len(cleaned) > keep_n:
        older = cleaned[:-keep_n]
        recent = [dict(m) for m in cleaned[-keep_n:]]
    else:
        older = cleaned[:-2]
        recent = [dict(m) for m in cleaned[-2:]]

    if sum(estimate_tokens(m["content"]) + 8 for m in recent) > max_tokens and len(recent) > 4:
        older.extend(recent[:-4])
        recent = recent[-4:]

    per_msg_char_cap = 320
    for msg in recent:
        if len(msg["content"]) > per_msg_char_cap:
            msg["content"] = msg["content"][: per_msg_char_cap - 1] + "…"

    topics = [
        m["content"][:36].replace("\n", " ")
        for m in older
        if m["role"] == "user"
    ][:5]
    older_blob = "\n".join(m["content"] for m in older)
    amounts = list(dict.fromkeys(_YUAN_RE.findall(older_blob)))[:6]
    months = list(dict.fromkeys(_MONTH_TAG_RE.findall(older_blob)))[:4]
    claim_ids = list(dict.fromkeys(_UUID_RE.findall(older_blob)))[:6]

    summary_parts = [f"前序已压缩 {len(older)} 条对话："]
    if topics:
        summary_parts.append("关注问题：" + "；".join(topics) + "。")
    if months:
        summary_parts.append("涉及月份：" + "、".join(months) + "。")
    if amounts:
        summary_parts.append("提及金额：" + "、".join(amounts) + "。")
    if claim_ids:
        summary_parts.append("关联单号：" + "、".join(claim_ids) + "。")
    summary = "".join(summary_parts)[:600]

    new_tokens = estimate_tokens(summary) + sum(estimate_tokens(m["content"]) + 8 for m in recent)
    return {
        "compacted": True,
        "summary": summary,
        "recent": recent,
        "estimated_tokens": new_tokens,
        "dropped_messages": len(older),
    }


def ask_finance_analytics(
    db: Session,
    company: dict,
    people: dict,
    *,
    actor: User,
    question: str,
    department_id: str = "",
    month: str = "",
    history: list[dict] | None = None,
    runner: Callable[[dict], dict] | None = None,
    cache: CacheClient | None = None,
    breaker: CircuitBreaker | None = None,
) -> dict:
    """运行受控只读财务经营分析助手，并校验所有引用单号均来自工具返回值。"""
    clean_q = (question or "").strip()
    if not clean_q:
        raise ServiceError(400, "请输入要分析的问题")
    compacted_ctx = compact_conversation_history(history)

    roles = {item.strip() for item in (actor.roles or "").split(",") if item.strip()}
    if "finance" in roles:
        scoped_dept = ""
        effective_dept = (department_id or "").strip()
    elif "manager" in roles and actor.employee_id:
        person = people.get(actor.employee_id) or {}
        scoped_dept = str(person.get("department_id") or "")
        if not scoped_dept:
            raise ServiceError(404, "未找到所属部门")
        effective_dept = scoped_dept
    else:
        raise ServiceError(403, "只有财务负责人或团队领导可以使用经营分析助手")

    tool_trace: list[dict] = []
    valid_claim_ids: set[str] = set()

    def _trace(name: str, tool_input: dict, fn: Callable[[], object]) -> str:
        t0 = time.monotonic()
        started = utcnow_iso()
        data = fn()
        raw = json.dumps(data, ensure_ascii=False)
        safe = redact_text(raw)
        tool_trace.append(
            {
                "tool": name,
                "input": redact_obj(tool_input),
                "output": safe[:500],
                "start_time": started,
                "end_time": utcnow_iso(),
                "latency_ms": int((time.monotonic() - t0) * 1000),
            }
        )
        return safe

    def get_spend_summary(target_department_id: str = "", target_month: str = "") -> str:
        """按部门、月份、费用类别与风险等级聚合开销指标（只读）。"""
        chosen_dept = scoped_dept or (target_department_id or effective_dept).strip()
        chosen_month = (target_month or month).strip()
        return _trace(
            "get_spend_summary",
            {"department_id": chosen_dept, "month": chosen_month},
            lambda: spend_summary(db, people, department_id=chosen_dept, month=chosen_month, cache=cache),
        )

    def search_company_claims(
        target_department_id: str = "",
        target_month: str = "",
        risk: str = "",
        status: str = "",
        keyword: str = "",
    ) -> str:
        """按条件检索当前权限范围内的报销单据摘要（最多返回25条，只读）。"""
        chosen_dept = scoped_dept or (target_department_id or effective_dept).strip()
        chosen_month = (target_month or month).strip()

        def _query() -> list[dict]:
            rows = search_claims(
                db,
                actor,
                people,
                department_id=chosen_dept,
                month=chosen_month,
                risk=risk,
                status=status,
                q=keyword,
            )[:25]
            compact: list[dict] = []
            for row in rows:
                cid = str(row["id"])
                valid_claim_ids.add(cid)
                compact.append(
                    {
                        "id": cid,
                        "employee_id": row["employee_id"],
                        "employee_name": row.get("employee_name", ""),
                        "department_name": row.get("department_name", ""),
                        "total": row["total"],
                        "status": row["status"],
                        "status_label": _STATUS_ZH.get(str(row["status"]), str(row["status"])),
                        "risk": row.get("risk"),
                        "risk_label": _RISK_ZH.get(str(row.get("risk") or ""), "未分级"),
                        "reason": row.get("reason", ""),
                        "created_at": str(row.get("created_at") or "")[:10],
                    }
                )
            return compact

        return _trace(
            "search_company_claims",
            {
                "department_id": chosen_dept,
                "month": chosen_month,
                "risk": risk,
                "status": status,
                "keyword": keyword,
            },
            _query,
        )

    def get_policy_standards() -> str:
        """查询公司当前生效的差旅、餐饮、招待等职级报销标准（只读）。"""
        return _trace("get_policy_standards", {}, lambda: public_policy(company))

    async def _run_llm() -> AnalyticsReport:
        from agentscope.agent import Agent, ReActConfig
        from agentscope.message import UserMsg
        from agentscope.permission import PermissionBehavior, PermissionDecision
        from agentscope.tool import FunctionTool, Toolkit

        perm = PermissionDecision(behavior=PermissionBehavior.ALLOW, message="分析只读工具已允许")
        tools = [
            FunctionTool(func, is_read_only=True, permission=perm)
            for func in (get_spend_summary, search_company_claims, get_policy_standards)
        ]
        model = build_chat_model()
        model.parameters.thinking_enable = False
        model.parameters.temperature = 0.2
        model.parameters.max_tokens = 1200
        agent = Agent(
            name="finance_analytics",
            system_prompt=(
                "你是企业财务经营分析助手。支持基于 conversation_summary 与 recent_history 理解多轮追问"
                "（如‘那个部门/这几张单子/原因是什么’），但所有金额、单据状态与占比必须重新调用只读工具获取准确数据后再回答，"
                "严禁沿用旧猜测或编造数字；answer 中必须使用自然中文状态与风险表述（优先使用 status_label / risk_label，"
                "严禁输出 fin_review、mgr_review、need_info、risk=low 等内部英文枚举）；"
                "正文中不要堆砌 36 位完整 UUID（可按员工/金额/事由或短号如 #前8位指代），"
                "cited_claim_ids 字段则必须填入 search_company_claims 真实返回过的完整单号 id。"
            ),
            model=model,
            toolkit=Toolkit(tools=tools),
            react_config=ReActConfig(max_iters=5),
        )
        msg: dict = {
            "question": redact_text(clean_q),
            "default_department_id": effective_dept or "ALL",
            "default_month": month or "ALL",
            "role_scope": scoped_dept or "ALL_COMPANY",
        }
        if compacted_ctx["summary"]:
            msg["conversation_summary"] = compacted_ctx["summary"]
        if compacted_ctx["recent"]:
            msg["recent_history"] = compacted_ctx["recent"]
        reply = await agent.reply(
            UserMsg(name="finance_user", content=json.dumps(msg, ensure_ascii=False)),
            structured_schema=AnalyticsReport,
        )
        if not reply.structured_output:
            raise RuntimeError("经营分析助手未返回结构化输出")
        return AnalyticsReport.model_validate(reply.structured_output)

    report: AnalyticsReport
    model_label: str
    if runner is not None:
        summary_data = spend_summary(db, people, department_id=effective_dept, month=month, cache=cache)
        claim_rows = search_claims(db, actor, people, department_id=effective_dept, month=month, limit=25)
        for row in claim_rows:
            valid_claim_ids.add(str(row["id"]))
        raw_out = runner(
            {
                "question": clean_q,
                "department_id": effective_dept,
                "month": month,
                "summary": summary_data,
                "claims": claim_rows,
                "conversation_summary": compacted_ctx["summary"],
                "recent_history": compacted_ctx["recent"],
            }
        )
        report = AnalyticsReport.model_validate(raw_out)
        tool_trace.append(
            {
                "tool": "get_spend_summary",
                "input": {"department_id": effective_dept, "month": month},
                "output": f"records_teams={len(summary_data.get('teams') or [])}",
                "start_time": utcnow_iso(),
                "end_time": utcnow_iso(),
                "latency_ms": 1,
            }
        )
        model_label = f"mock:{model_name()}"
    elif os.environ.get("EXPENSE_MODEL_ENABLED", "1") == "0" or not model_api_key():
        summary_data = spend_summary(db, people, department_id=effective_dept, month=month, cache=cache)
        claim_rows = search_claims(db, actor, people, department_id=effective_dept, month=month, limit=25)
        for row in claim_rows:
            valid_claim_ids.add(str(row["id"]))
        tool_trace.append(
            {
                "tool": "get_spend_summary",
                "input": {"department_id": effective_dept, "month": month},
                "output": f"categories={len(summary_data.get('category') or [])}",
                "start_time": utcnow_iso(),
                "end_time": utcnow_iso(),
                "latency_ms": 1,
            }
        )
        tool_trace.append(
            {
                "tool": "search_company_claims",
                "input": {"department_id": effective_dept, "month": month},
                "output": f"matched={len(claim_rows)}",
                "start_time": utcnow_iso(),
                "end_time": utcnow_iso(),
                "latency_ms": 1,
            }
        )
        report = _fallback_answer(summary_data, claim_rows, question=clean_q, month=month, dept=effective_dept)
        model_label = "fallback"
    else:
        active_breaker = breaker or llm_circuit_breaker()
        try:
            active_breaker.allow_request()
        except CircuitOpenError:
            summary_data = spend_summary(db, people, department_id=effective_dept, month=month, cache=cache)
            claim_rows = search_claims(db, actor, people, department_id=effective_dept, month=month, limit=25)
            for row in claim_rows:
                valid_claim_ids.add(str(row["id"]))
            report = _fallback_answer(summary_data, claim_rows, question=clean_q, month=month, dept=effective_dept)
            model_label = "circuit_open"
            METRICS.inc_counter(
                "agent_calls_total",
                labels={"agent": "analytics", "outcome": "circuit_open"},
                help_text="Total agent executions by agent and outcome",
            )
        else:
            t0_llm = time.monotonic()
            try:
                report = asyncio.run(asyncio.wait_for(_run_llm(), timeout=40))
                active_breaker.record_success()
                model_label = model_name()
                METRICS.inc_counter(
                    "agent_calls_total",
                    labels={"agent": "analytics", "outcome": "ok"},
                    help_text="Total agent executions by agent and outcome",
                )
                METRICS.observe_histogram(
                    "agent_duration_seconds",
                    max(0.0, time.monotonic() - t0_llm),
                    labels={"agent": "analytics"},
                    help_text="Agent execution duration in seconds",
                )
            except Exception:
                active_breaker.record_failure()
                METRICS.inc_counter(
                    "agent_calls_total",
                    labels={"agent": "analytics", "outcome": "failed"},
                    help_text="Total agent executions by agent and outcome",
                )
                summary_data = spend_summary(db, people, department_id=effective_dept, month=month, cache=cache)
                claim_rows = search_claims(db, actor, people, department_id=effective_dept, month=month, limit=25)
                for row in claim_rows:
                    valid_claim_ids.add(str(row["id"]))
                report = _fallback_answer(summary_data, claim_rows, question=clean_q, month=month, dept=effective_dept)
                model_label = "fallback"

    grounded_ids = [str(cid) for cid in report.cited_claim_ids if str(cid) in valid_claim_ids]
    return {
        "answer": redact_text(report.answer),
        "highlights": [redact_text(item) for item in report.highlights[:5]],
        "cited_claim_ids": list(dict.fromkeys(grounded_ids)),
        "tool_trace": tool_trace,
        "scope_department": effective_dept or "ALL",
        "model": model_label,
        "compacted": compacted_ctx["compacted"],
        "conversation_summary": compacted_ctx["summary"],
        "history_turns_used": len(compacted_ctx["recent"]),
        "estimated_tokens": compacted_ctx["estimated_tokens"],
    }
