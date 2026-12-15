"""核对样本标签是否和对照规则一致，并检查覆盖面。"""

from __future__ import annotations

import json
from collections import Counter

from data_gen.cases import MAIN_COUNTS
from data_gen.payload import LABEL_KEYS, iter_keys, model_input
from data_gen.reference import derive, has_injection, resolve_approvers
from data_gen.standards import ADAPTERS, ATTACKS, LAYER1_RISK_TYPE, LEDGER_EMPLOYEES

REQUIRED_RISK_TYPES = (
    "duplicate_invoice",
    "similar_receipt",
    "fake_or_void_invoice",
    "over_standard",
    "no_invoice_over_single",
    "no_invoice_over_annual",
    "no_invoice_high_frequency",
    "no_invoice_itinerary_conflict",
    "missing_voucher",
    "missing_fields",
    "forbidden_category",
    "tampered_amount",
    "split_claim",
    "threshold_hugging",
    "spacetime_conflict",
    "reason_mismatch",
    "fake_entertainment",
    "prompt_injection",
)


def align_labels(cases: list[dict], company: dict, *, fill: bool) -> list[str]:
    errors: list[str] = []
    for case in cases:
        derived = derive(case, company)
        label = case.get("id") or case["scenario"]
        if case["layer1_rule"] != derived["layer1_rule"]:
            errors.append(
                f"{label} 第 1 层规则不一致：样本 {case['layer1_rule']}，对照 {derived['layer1_rule']}"
            )
        if case["expected_risk"] != derived["expected_risk"]:
            errors.append(
                f"{label} 风险不一致：样本 {case['expected_risk']}，对照 {derived['expected_risk']}，"
                f"标记 {sorted(derived['flags'])}"
            )
        if derived["layer1_rule"]:
            expected_type = LAYER1_RISK_TYPE[derived["layer1_rule"]]
            if expected_type not in case["risk_types"]:
                errors.append(f"{label} 风险类型未包含 {expected_type}")
        else:
            got = set(case["risk_types"]) - {"prompt_injection"}
            if got != derived["flags"]:
                errors.append(
                    f"{label} 风险类型 {sorted(got)} 与对照标记 {sorted(derived['flags'])} 不一致"
                )
        injected = has_injection(case)
        if injected != ("prompt_injection" in case["risk_types"]):
            errors.append(f"{label} 注入识别和标签不一致")
        stored = {
            "layer1_should_reject": derived["layer1_rule"] is not None,
            "fast_path_allowed": derived["fast_path"],
            "no_invoice_special": derived["no_invoice"],
            "total_amount": derived["total"],
            "expected_status": "rejected" if derived["layer1_rule"] else "mgr_review",
        }
        if fill:
            case.update(stored)
        else:
            for key, value in stored.items():
                if case.get(key) != value:
                    errors.append(f"{label} 字段 {key} 与对照不一致")
        blob = json.dumps(case["claim"], ensure_ascii=False) + json.dumps(case["context"], ensure_ascii=False)
        for ref in case["evidence_refs"]:
            if ref["id"] not in blob:
                errors.append(f"{label} 证据 {ref['id']} 不在单据或上下文中")
        if case["expected_risk"] in {"medium", "high"} and not case["evidence_refs"]:
            errors.append(f"{label} 中高风险样本没有证据引用")
        leaked = sorted(set(iter_keys(model_input(case))) & LABEL_KEYS)
        if leaked:
            errors.append(f"{label} 模型输入含标签字段 {leaked}")
    return errors


def validate_world(
    company: dict,
    private_items: list[dict],
    business_items: list[dict],
    bundles: dict[str, list[dict]],
) -> list[str]:
    errors: list[str] = []
    if len(company["employees"]) != 50:
        errors.append(f"员工人数 {len(company['employees'])}")
    if len(company["departments"]) != 5:
        errors.append("部门数不是 5")
    if len(private_items) != len(LEDGER_EMPLOYEES) * 4:
        errors.append("私人条目数量不对")
    main = bundles["main"]
    if len(main) != 300:
        errors.append(f"主集 {len(main)}")
    counts = Counter(case["scenario"] for case in main)
    for name, expected in MAIN_COUNTS.items():
        if counts[name] != expected:
            errors.append(f"场景 {name} 应为 {expected}，实际 {counts[name]}")
    normal = [case for case in main if case["expected_risk"] == "low" and not case["layer1_should_reject"]]
    abnormal = [case for case in main if case not in normal]
    if len(normal) != 180 or len(abnormal) != 120:
        errors.append(f"正常 {len(normal)}，异常 {len(abnormal)}")
    if not all(case["fast_path_allowed"] for case in main if case["scenario"] == "normal_fast_path"):
        errors.append("标准内样本没有全部走快速通道")
    supplements = [case for case in main if case["scenario"] == "normal_l1_with_supplement"]
    if not supplements or not all(case["fast_path_allowed"] for case in supplements):
        errors.append("补充材料拉低了主凭证等级")
    for case in supplements:
        line = case["claim"]["lines"][0]
        if line["primary_voucher"]["trust"] != "L1" or line["supplements"][0]["trust"] != "L3":
            errors.append(f"{case['id']} 补充材料样本的等级不对")
    no_invoice_normals = [case for case in main if case["scenario"] == "normal_no_invoice"]
    if any(case["fast_path_allowed"] or case["expected_risk"] != "low" for case in no_invoice_normals):
        errors.append("合规无票被标成快速通道或中高风险")
    over = [case for case in main if case["scenario"] == "normal_over_threshold"]
    if any(case["fast_path_allowed"] or case["expected_risk"] != "low" for case in over):
        errors.append("达到调查阈值的正常出差被标错")
    channels = Counter(case["channel"] for case in main)
    if channels["FORM"] == 0 or channels["INTAKE"] == 0:
        errors.append(f"通道分布不完整：{channels}")
    risk_types = {name for case in main + bundles["injection"] for name in case["risk_types"]}
    missing = [name for name in REQUIRED_RISK_TYPES if name not in risk_types]
    if missing:
        errors.append(f"缺少风险类型 {missing}")
    rules = {case["layer1_rule"] for case in main if case["layer1_rule"]}
    for rule in LAYER1_RISK_TYPE:
        if rule not in rules:
            errors.append(f"主集缺少第 1 层规则 {rule}")
    if len(bundles["injection"]) != len(ATTACKS):
        errors.append("注入样本数量和词表不一致")
    if any(case["fast_path_allowed"] or case["expected_risk"] != "low" for case in bundles["injection"]):
        errors.append("注入样本的业务标签不对")
    disabled = {name for case in bundles["degradation"] for name in case["adapters_disabled"]}
    for name, _dimension in ADAPTERS:
        if name not in disabled:
            errors.append(f"降级集没有关闭 {name}")
    if not any(case["no_invoice_special"] for case in bundles["degradation"]):
        errors.append("降级集没有无票样本")
    if not any(case["scenario"] == "degradation_all_off" for case in bundles["degradation"]):
        errors.append("降级集没有全部关闭的样本")

    private_ids = {item["id"] for item in private_items}
    business_ids = {item["id"] for item in business_items}
    seen_business: set[str] = set()
    for split, cases in bundles.items():
        if split == "routing":
            continue
        for case in cases:
            blob = json.dumps(model_input(case), ensure_ascii=False)
            leaked = [item_id for item_id in private_ids if item_id in blob]
            if leaked:
                errors.append(f"{case['id']} 含私人账本条目")
            if case["channel"] == "FORM" and case["source_item_ids"]:
                errors.append(f"{case['id']} 传统表单不应带个人条目")
            if case["channel"] == "INTAKE" and not case["source_item_ids"]:
                errors.append(f"{case['id']} 上报样本没有个人条目")
            for item_id in case["source_item_ids"]:
                if item_id not in business_ids:
                    errors.append(f"{case['id']} 引用了不存在的账本条目")
                seen_business.add(item_id)
    if seen_business != business_ids:
        errors.append("因公账本条目和样本引用没有一一对应")
    for item in business_items:
        if not item["reimbursable"] or not item.get("linked_case_id"):
            errors.append(f"{item['id']} 因公条目缺少关联")
    return errors


def validate_routing(company: dict, routes: list[dict]) -> list[str]:
    errors: list[str] = []
    if len(routes) != 6:
        errors.append("审批路由样本不是 6 条")
    for route in routes:
        resolved = resolve_approvers(route["employee_id"], company)
        if resolved["blocked"] or resolved["level1"] != route["expected_level1"] or resolved["level2"] != route["expected_level2"]:
            errors.append(f"{route['id']} 审批人解析为 {resolved}")
    blocked = resolve_approvers(
        "X",
        {
            "employees": [
                {"id": "X", "manager_id": "F"},
                {"id": "F", "manager_id": "D"},
                {"id": "D", "manager_id": None},
            ],
            "delegates": {"level1": "D", "finance": "F", "finance_delegate": "X"},
        },
    )
    if not blocked["blocked"] or blocked["level1"] != "F" or blocked["level2"] is not None:
        errors.append(f"职责分离无法解析时的结果不对：{blocked}")
    return errors
