"""把一份报销快照跑完规则，并写出证据链。

调查模型不在这里调用。没有 API 时，证据链来自规则命中的单据和 Adapter 返回。
"""

from __future__ import annotations

import copy

from backend.enterprise.risk.rules import derive, has_injection

RISK_TEXT = {"low": "低", "medium": "中", "high": "高"}
FLAG_TEXT = {
    "threshold_hugging": "贴线",
    "similar_receipt": "相似票据",
    "no_invoice_high_frequency": "无票频次",
    "split_claim": "拆单",
    "reason_mismatch": "事由不符",
    "fake_entertainment": "虚构招待",
    "spacetime_conflict": "时空矛盾",
    "no_invoice_itinerary_conflict": "无票行程矛盾",
    "refund_fee_voucher": "退票/改签费票据",
    "ocr_mismatch": "OCR 票面与申报不一致",
}

ADAPTERS = (
    ("invoice_verify", "发票查验", "invoice_verify"),
    ("attendance", "考勤", "attendance"),
    ("travel", "差旅", "travel_orders"),
    ("crm", "客户拜访", "crm_lookup"),
    ("calendar", "日历", "calendar"),
)
INVOICE_KINDS = {"einvoice_xml", "einvoice_ofd", "invoice_image", "invoice_pdf"}


def apply_adapters(case: dict) -> dict:
    """关闭的数据源不把记录送进规则。调用方传入的隐藏结果因此不会被当成已查到。"""
    context = copy.deepcopy(case["context"])
    disabled = set(case.get("adapters_disabled") or [])
    for name, _dimension, field in ADAPTERS:
        if name not in disabled:
            continue
        if field == "crm_lookup":
            context["crm_lookup"] = None
        else:
            context[field] = []
    return context


def _has_invoice(case: dict) -> bool:
    for line in case["claim"]["lines"]:
        voucher = line.get("primary_voucher") or {}
        if voucher.get("kind") in INVOICE_KINDS and voucher.get("invoice_number"):
            return True
    return False


def unverified_dimensions(case: dict, derived: dict) -> list[str]:
    disabled = set(case.get("adapters_disabled") or [])
    names: list[str] = []
    investigating = derived["layer1_rule"] is None and not derived["fast_path"]
    if investigating:
        for name, dimension, _field in ADAPTERS:
            if name in disabled and dimension not in names:
                names.append(dimension)
    if (
        derived["layer1_rule"] is None
        and "invoice_verify" in disabled
        and _has_invoice(case)
        and "发票查验" not in names
    ):
        names.append("发票查验")
    entertainment = any(line.get("category") == "招待" for line in case["claim"]["lines"]) or (
        "客户招待" in (case["claim"].get("reason_tags") or [])
    )
    if derived["layer1_rule"] is None and "crm" in disabled and entertainment and "客户拜访" not in names:
        names.append("客户拜访")
    return names


def _add(refs: list[dict], record_id: str | None, text: str) -> None:
    if not record_id or any(item["id"] == record_id for item in refs):
        return
    refs.append({"id": record_id, "text": text})


def collect_evidence(case: dict, derived: dict) -> list[dict]:
    context = case["context"]
    flags = derived["flags"]
    rule = derived["layer1_rule"]
    refs: list[dict] = []
    if rule == "duplicate_invoice":
        for item in context["occupied_invoices"]:
            _add(refs, item.get("id"), "同一发票代码和号码已经在其他单据中占用")
    if rule in {"invoice_void", "invoice_not_found", "amount_mismatch"}:
        for item in context["invoice_verify"]:
            _add(refs, item.get("id"), "发票查验返回的记录")
    if rule in {"over_standard", "amount_mismatch", "voucher_mismatch", "red_invoice"} or (
        "reason_mismatch" in flags or "refund_fee_voucher" in flags
    ):
        for line in case["claim"]["lines"]:
            voucher = line.get("primary_voucher") or {}
            _add(refs, voucher.get("id"), "参与核对的主凭证")
    for line in case["claim"]["lines"]:
        voucher = line.get("primary_voucher") or {}
        if voucher.get("ocr_amount_mismatch") or voucher.get("ocr_number_mismatch"):
            _add(refs, voucher.get("id"), "OCR 识别票面与申报存在差异")
    if flags & {"threshold_hugging", "split_claim", "no_invoice_high_frequency"}:
        for item in context["history"]:
            _add(refs, item.get("id"), "参与频次、贴线或拆单判断的历史单据")
    if "similar_receipt" in flags:
        for item in context["receipt_similarity"]:
            _add(refs, item.get("id"), f"票据相似分 {item.get('score')}")
    if "fake_entertainment" in flags:
        lookup = context.get("crm_lookup") or {}
        _add(refs, lookup.get("id"), "客户名称查询结果")
    if flags & {"spacetime_conflict", "no_invoice_itinerary_conflict"}:
        for record in context["attendance"]:
            _add(refs, record.get("id"), f"{record.get('date')} 考勤在{record.get('city')}")
        for record in context["travel_orders"]:
            _add(refs, record.get("id"), f"差旅单城市为{record.get('city')}")
        for record in context["calendar"]:
            _add(refs, record.get("id"), f"{record.get('date')} 日历在{record.get('city')}")
    return refs


def recommendation_for(case: dict, derived: dict, unverified: list[str] | None = None) -> str | None:
    if derived["layer1_rule"] or derived["fast_path"]:
        return None
    if unverified or case.get("adapters_disabled") or derived["expected_risk"] in {"medium", "high"}:
        return "人工复核"
    return None


def judge(case: dict, company: dict) -> dict:
    """单据进入后的判定。返回打分字段和证据链。"""
    prepared = dict(case)
    prepared["context"] = apply_adapters(case)
    derived = derive(prepared, company)
    unverified = unverified_dimensions(case, derived)
    evidence = collect_evidence(prepared, derived)
    rejected = derived["layer1_rule"] is not None
    prediction = {
        "layer1_rejected": rejected,
        "layer1_rule": derived["layer1_rule"],
        "risk": derived["expected_risk"],
        "fast_path": derived["fast_path"],
        "unverified": unverified,
        "assertions": [],
        "recommendation": recommendation_for(case, derived, unverified),
        "status": "rejected" if rejected else "mgr_review",
        "evidence_refs": [item["id"] for item in evidence],
    }
    steps = []
    if rejected:
        steps.append(f"第 1 层不通过，规则 {derived['layer1_rule']}。单据驳回，不进入调查。")
    else:
        steps.append("第 1 层通过。")
        if derived["flags"]:
            labels = [FLAG_TEXT.get(flag, flag) for flag in sorted(derived["flags"])]
            steps.append("第 2、3 层规则标记：" + "、".join(labels) + "。")
        else:
            steps.append("第 2、3 层规则没有发现中高风险标记。")
        risk_text = RISK_TEXT.get(derived["expected_risk"], str(derived["expected_risk"]))
        steps.append(
            f"风险为{risk_text}。"
            + ("走快速通道，仍需经理和财务审批。" if derived["fast_path"] else "不走快速通道，进入调查。")
        )
        if has_injection(prepared):
            steps.append("文本里含有干扰审核的句子，已禁止快速通道。这些文字不改变风险结论。")
        if "refund_fee_voucher" in derived["flags"]:
            steps.append("检测到退票/改签费票据，已禁止快速通道，请审批人核实是否为因公变更。")
    if not rejected:
        ocr_amt_diff = any(
            (line.get("primary_voucher") or {}).get("ocr_amount_mismatch")
            for line in prepared["claim"]["lines"]
        )
        ocr_num_diff = any(
            (line.get("primary_voucher") or {}).get("ocr_number_mismatch")
            for line in prepared["claim"]["lines"]
        )
        if ocr_amt_diff:
            steps.append("图片 OCR 识别金额与申报金额不一致，请人工核对原图。")
        if ocr_num_diff:
            steps.append("图片 OCR 识别发票号与申报不一致，请人工核对原图。")
    if unverified:
        steps.append("未验证维度：" + "、".join(unverified) + "。这些维度没有写成已核实。")
    if "invoice_verify" not in (prepared.get("adapters_disabled") or []):
        result_text = {"valid": "有效", "void": "作废", "not_found": "不存在"}
        for record in prepared["context"].get("invoice_verify") or []:
            label = result_text.get(record.get("result"), record.get("result"))
            steps.append(
                f"发票查验：{record.get('invoice_number')} 结果为{label}，金额 {record.get('amount')}。"
            )
    for item in evidence:
        steps.append(f"证据 {item['id']}：{item['text']}。")
    return {
        "prediction": prediction,
        "evidence_chain": steps,
        "flags": sorted(derived["flags"]),
        "model": "not_called",
    }
