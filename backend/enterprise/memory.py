"""Human-in-the-Loop 情景记忆库（Episodic Memory）。

沉淀人工终审/纠偏（human_override）结论与基础审计判例，在调查前通过 Hybrid RAG + 元数据加权召回，
让调查 Agent 能够参照组织历史判例而不是每次零起点推理。
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.enterprise.models import Claim, EpisodicMemory, utcnow
from backend.shared.rag import DocumentChunk, HybridRetriever
from backend.shared.redact import redact_text

SEED_PRECEDENTS: tuple[dict, ...] = (
    {
        "id": "mem-seed-disambig-01",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-RD",
        "category": "住宿",
        "merchant": "异地酒店",
        "rule_flags": ["spacetime_conflict"],
        "model_recommendation": "通过建议",
        "human_decision": "approve",
        "is_override": False,
        "actor_stage": "level1",
        "lesson": "判例：员工上午工作地打卡后下午乘高铁/航班赴异地，只要存在匹配城市与日期的差旅订单或日程记录，属于正常差旅出发日，可消歧放行。",
        "case_text": "跨城住宿 时空矛盾 上午本地考勤打卡 下午高铁航班异地出差 差旅订单 日历会议 消歧通过",
    },
    {
        "id": "mem-seed-office-fraud-02",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-RD",
        "category": "办公",
        "merchant": "酒水养生/母婴商超",
        "rule_flags": ["reason_mismatch"],
        "model_recommendation": "驳回建议",
        "human_decision": "reject",
        "is_override": False,
        "actor_stage": "level2",
        "lesson": "判例：即使表单填写‘办公配件/项目耗材’，只要发票开票品名出现酒水礼盒、养生储值卡或母婴食品等私人消费特征，一律判高风险并建议驳回。",
        "case_text": "办公用品采购 假事由 真票假事由 烟酒 白酒 足浴 SPA 储值卡 奶粉 礼品卡 高风险驳回",
    },
    {
        "id": "mem-seed-rail-refund-03",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-SALES",
        "category": "差旅大交通",
        "merchant": "铁路12306",
        "rule_flags": ["refund_fee_voucher"],
        "model_recommendation": "人工复核",
        "human_decision": "approve",
        "is_override": True,
        "actor_stage": "level2",
        "lesson": "人工纠偏判例：12306 退票/改签手续费凭证不可走快速通道；若员工补充因客户改期取消行程并有日历或差旅变更记录佐证，财务可予通过。",
        "case_text": "差旅大交通 12306 铁路 高铁退票费 改签手续费 客户改期 人工复核 凭证",
    },
    {
        "id": "mem-seed-noinv-overtime-04",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-RD",
        "category": "餐饮",
        "merchant": "园区便利店/夜间快餐",
        "rule_flags": ["no_invoice_high_frequency"],
        "model_recommendation": "补充材料",
        "human_decision": "approve",
        "is_override": True,
        "actor_stage": "level1",
        "lesson": "人工纠偏判例：周末或深夜无票加班餐若考勤显示 21:00 后签退且有对应值班/发布日程佐证，且未超无票额度，允许业务知情确认后通过。",
        "case_text": "无票特批 周末深夜加班餐 考勤晚退 21:00 日程值班 发布任务 补充材料",
    },
    {
        "id": "mem-seed-split-cluster-05",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-OPS",
        "category": "交通",
        "merchant": "同商户连续小额票据",
        "rule_flags": ["split_claim", "threshold_hugging"],
        "model_recommendation": "驳回建议",
        "human_decision": "reject",
        "is_override": False,
        "actor_stage": "level2",
        "lesson": "判例：短时间内同商户连续多张贴线或拆分金额报销（接近每日/单次标准上限），属于典型拆单规避审批阈值模式，应从严核查或驳回。",
        "case_text": "拆单 贴线 连续同商户 规避标准 上限 短期多次报销 高风险",
    },
    {
        "id": "mem-seed-crm-ent-06",
        "claim_id": "",
        "source": "curated_precedent",
        "department_id": "D-SALES",
        "category": "招待",
        "merchant": "商务咖啡/餐饮",
        "rule_flags": ["fake_entertainment"],
        "model_recommendation": "人工复核",
        "human_decision": "reject",
        "is_override": False,
        "actor_stage": "level2",
        "lesson": "判例：客户招待类消费在 CRM 中查无该客户或近 3 日无拜访记录，且员工无法补充会面纪要/邀约截图时，应维持虚构招待疑点并驳回。",
        "case_text": "客户招待 商务宴请 喝咖啡 CRM 无客户记录 无拜访记录 虚构招待",
    },
)


def _row_to_dict(row: EpisodicMemory) -> dict:
    try:
        flags = json.loads(row.rule_flags_json or "[]")
    except json.JSONDecodeError:
        flags = []
    return {
        "id": row.id,
        "claim_id": row.claim_id,
        "source": row.source,
        "department_id": row.department_id,
        "category": row.category,
        "merchant": row.merchant,
        "rule_flags": [str(f) for f in flags if str(f)],
        "model_recommendation": row.model_recommendation,
        "human_decision": row.human_decision,
        "is_override": bool(row.is_override),
        "actor_stage": row.actor_stage,
        "lesson": row.lesson,
        "case_text": row.case_text,
        "created_at": row.created_at,
    }


def seed_episodic_memories(db: Session) -> int:
    """幂等写入内置 baseline 审计判例，避免冷启动时记忆库为空。"""
    existing = db.scalars(
        select(EpisodicMemory.id).where(EpisodicMemory.source == "curated_precedent").limit(1)
    ).first()
    if existing is not None:
        return 0
    now_iso = utcnow().isoformat()
    for item in SEED_PRECEDENTS:
        db.add(
            EpisodicMemory(
                id=str(item["id"]),
                claim_id=str(item.get("claim_id") or ""),
                source=str(item["source"]),
                department_id=str(item["department_id"]),
                category=str(item["category"]),
                merchant=str(item["merchant"]),
                rule_flags_json=json.dumps(item["rule_flags"], ensure_ascii=False),
                model_recommendation=str(item["model_recommendation"]),
                human_decision=str(item["human_decision"]),
                is_override=bool(item["is_override"]),
                actor_stage=str(item["actor_stage"]),
                lesson=str(item["lesson"]),
                case_text=str(item["case_text"]),
                created_at=now_iso,
            )
        )
    db.commit()
    return len(SEED_PRECEDENTS)


def record_episodic_memory(
    db: Session,
    claim: Claim,
    *,
    decision: str,
    stage: str,
    reason: str,
    model_recommendation: str,
    rule_flags: list[str] | None = None,
) -> EpisodicMemory | None:
    """将人工审批/推翻（human_override）沉淀为可检索的结构化情景记忆。"""
    is_override = (decision == "approve" and model_recommendation == "驳回建议") or (
        decision == "reject" and model_recommendation == "通过建议"
    )
    if not (is_override or decision == "reject" or claim.risk in {"medium", "high"} or claim.trace_id):
        return None

    snap = json.loads(claim.snapshot_json or "{}")
    lines = snap.get("lines") or []
    categories = sorted({str(line.get("category") or "") for line in lines if line.get("category")})
    merchants = sorted({str(line.get("merchant") or "") for line in lines if line.get("merchant")})
    item_names = sorted(
        {
            str((line.get("primary_voucher") or {}).get("item_name") or "")
            for line in lines
            if (line.get("primary_voucher") or {}).get("item_name")
        }
    )
    primary_cat = categories[0] if categories else ""
    primary_merchant = merchants[0][:120] if merchants else ""
    flags = [str(f) for f in (rule_flags or []) if str(f)]

    if is_override:
        source = "human_override"
    elif decision == "reject":
        source = "human_rejection"
    else:
        source = "human_approval"

    action_text = "批准通过" if decision == "approve" else "驳回"
    stage_text = "部门经理" if stage == "level1" else "财务终审"
    note = redact_text((reason or "").strip())
    reason_text = redact_text((claim.reason or "").strip())
    rec_part = f"（原模型建议：{model_recommendation}）" if model_recommendation else ""
    flag_part = f" [规则标记：{','.join(flags)}]" if flags else ""
    note_part = f"；审批说明：{note}" if note else ""
    lesson = redact_text(
        f"{stage_text}{'纠偏' if is_override else '判定'}{action_text}{rec_part}："
        f"部门 {claim.department_id or 'UNASSIGNED'} · 类别 {'/'.join(categories) or '综合'} · "
        f"商户 {'/'.join(merchants) or '-'} · 事由「{reason_text}」{flag_part}{note_part}"
    )
    case_text = redact_text(
        " ".join(
            [
                claim.department_id or "",
                " ".join(categories),
                " ".join(merchants),
                " ".join(item_names),
                reason_text,
                " ".join(flags),
                note,
            ]
        )
    )

    row = EpisodicMemory(
        id=str(uuid.uuid4()),
        claim_id=claim.id,
        source=source,
        department_id=claim.department_id or "",
        category=primary_cat,
        merchant=primary_merchant,
        rule_flags_json=json.dumps(flags, ensure_ascii=False),
        model_recommendation=model_recommendation[:40],
        human_decision=decision,
        is_override=is_override,
        actor_stage=stage,
        lesson=lesson,
        case_text=case_text,
        created_at=utcnow().isoformat(),
    )
    db.add(row)
    return row


def retrieve_from_memory_list(
    memories: list[dict],
    *,
    query_text: str,
    department_id: str = "",
    category: str = "",
    rule_flags: list[str] | None = None,
    top_k: int = 3,
) -> list[dict]:
    """在内存判例列表上执行 Hybrid RAG + 元数据加权召回（Agent 工具与离线消融共用）。"""
    if not memories:
        return []
    chunks: list[DocumentChunk] = []
    by_id: dict[str, dict] = {}
    for idx, item in enumerate(memories):
        mid = str(item.get("id") or f"mem-{idx}")
        by_id[mid] = item
        title = " ".join(
            str(x)
            for x in (
                item.get("department_id") or "",
                item.get("category") or "",
                item.get("merchant") or "",
                " ".join(item.get("rule_flags") or []),
            )
            if str(x).strip()
        )
        content = f"{item.get('case_text') or ''}\n{item.get('lesson') or ''}"
        chunks.append(
            DocumentChunk(
                id=mid,
                title=title,
                content=content,
                source=str(item.get("source") or "episodic_memory"),
            )
        )

    retriever = HybridRetriever(chunks)
    hits = retriever.search(query_text, top_k=max(top_k * 2, 6), mode="hybrid", min_dense_score=0.08)

    wanted_flags = {str(f) for f in (rule_flags or []) if str(f)}
    ranked: list[tuple[float, dict]] = []
    seen: set[str] = set()
    for hit in hits:
        mem = by_id.get(hit.id)
        if mem is None or hit.id in seen:
            continue
        seen.add(hit.id)
        score = hit.rrf_score
        if mem.get("is_override"):
            score += 0.006
        if department_id and mem.get("department_id") == department_id:
            score += 0.004
        if category and mem.get("category") == category:
            score += 0.004
        overlap = len(wanted_flags & {str(f) for f in (mem.get("rule_flags") or [])})
        score += 0.003 * overlap
        ranked.append((score, mem))

    # 若 Hybrid 分数过低且存在严格匹配的规则标记/类别判例，补足候选（不丢失强信号）
    if len(ranked) < top_k and (wanted_flags or category):
        for item in memories:
            mid = str(item.get("id") or "")
            if not mid or mid in seen:
                continue
            overlap = len(wanted_flags & {str(f) for f in (item.get("rule_flags") or [])})
            same_cat = bool(category and item.get("category") == category)
            if overlap > 0 or (same_cat and item.get("is_override")):
                bonus = (0.006 if item.get("is_override") else 0.0) + 0.003 * overlap + (0.003 if same_cat else 0.0)
                seen.add(mid)
                ranked.append((bonus, item))

    ranked.sort(key=lambda pair: pair[0], reverse=True)
    out: list[dict] = []
    for score, mem in ranked[:top_k]:
        out.append(
            {
                "id": mem.get("id"),
                "source": mem.get("source"),
                "is_override": bool(mem.get("is_override")),
                "human_decision": mem.get("human_decision"),
                "department_id": mem.get("department_id"),
                "category": mem.get("category"),
                "rule_flags": mem.get("rule_flags") or [],
                "lesson": redact_text(str(mem.get("lesson") or "")),
                "score": round(float(score), 5),
            }
        )
    return out


def retrieve_similar_memories(
    db: Session,
    *,
    query_text: str,
    department_id: str = "",
    category: str = "",
    rule_flags: list[str] | None = None,
    top_k: int = 3,
) -> list[dict]:
    """从数据库情景记忆库检索最相关的历史人工判例（prefer human_override）。"""
    rows = db.scalars(
        select(EpisodicMemory)
        .order_by(EpisodicMemory.is_override.desc(), EpisodicMemory.created_at.desc())
        .limit(300)
    ).all()
    if not rows:
        memories = list(SEED_PRECEDENTS)
    else:
        memories = [_row_to_dict(r) for r in rows]
    return retrieve_from_memory_list(
        memories,
        query_text=query_text,
        department_id=department_id,
        category=category,
        rule_flags=rule_flags,
        top_k=top_k,
    )


def list_episodic_memories(
    db: Session,
    *,
    department_id: str = "",
    limit: int = 50,
) -> list[dict]:
    clamped = max(1, min(int(limit), 200))
    stmt = select(EpisodicMemory)
    if (department_id or "").strip():
        stmt = stmt.where(EpisodicMemory.department_id == department_id.strip())
    rows = db.scalars(
        stmt.order_by(EpisodicMemory.is_override.desc(), EpisodicMemory.created_at.desc()).limit(clamped)
    ).all()
    return [
        {
            "id": row.id,
            "claim_id": row.claim_id,
            "source": row.source,
            "department_id": row.department_id,
            "category": row.category,
            "merchant": row.merchant,
            "rule_flags": json.loads(row.rule_flags_json or "[]"),
            "model_recommendation": row.model_recommendation,
            "human_decision": row.human_decision,
            "is_override": bool(row.is_override),
            "actor_stage": row.actor_stage,
            "lesson": row.lesson,
            "created_at": row.created_at,
        }
        for row in rows
    ]
